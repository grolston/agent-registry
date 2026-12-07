#!/usr/bin/env python3
"""Build the Agent Registry static site.

Reads registry.json, agents/<id>/ and shared/, validates every agent, and
writes:

  dist/site/  the GitHub Pages site (HTML, assets, downloadable files)
  dist/s3/    CloudFormation templates and workflow files for the S3 bucket

Standard library only; runs on Python 3.9+.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
SITE = DIST / "site"
S3 = DIST / "s3"

ACCESS = {
    "account-read": ("AWS account, read-only", "Reads the target AWS account through its own OIDC role."),
    "bedrock-only": ("Bedrock only", "No AWS account access. Its OIDC role can only invoke Claude on Bedrock."),
    "none": ("No AWS role", "Does not need an AWS role or OIDC."),
}
REQUIRED = [
    "id", "name", "category", "access", "summary", "description", "access_summary",
    "action", "trigger", "when_to_run", "checks", "does_not", "prompt_notes",
    "model", "model_reason",
]
REQUIRED_WITH_ROLE = ["secret", "stack_name", "deploy_where"]

e = html.escape


def die(msg: str) -> None:
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


# --------------------------------------------------------------------------
# Loading and validation
# --------------------------------------------------------------------------

def parse_role(text: str) -> dict:
    """Pull parameter names and policy statements out of a role template.

    A line-based reader for the shape used by the templates in this
    repository, so the site lists exactly what the template grants.
    """
    params, statements = [], []
    section = policy = None
    cur = None
    in_actions = False
    for line in text.splitlines():
        if re.match(r"^[A-Za-z]", line):
            section = line.split(":")[0]
            continue
        if section == "Parameters":
            m = re.match(r"^  ([A-Za-z0-9]+):\s*$", line)
            if m:
                params.append(m.group(1))
        if section != "Resources":
            continue
        m = re.match(r"^\s*- PolicyName:\s*(\S+)", line)
        if m:
            policy = m.group(1)
            continue
        if policy is None:
            continue
        m = re.match(r"^\s*- Sid:\s*(\S+)", line)
        if m:
            cur = {"policy": policy, "sid": m.group(1), "effect": "", "actions": [], "not_resource": False}
            statements.append(cur)
            in_actions = False
            continue
        if cur is None:
            continue
        s = line.strip()
        if s.startswith("Effect:"):
            cur["effect"] = s.split(":", 1)[1].strip()
            in_actions = False
        elif s == "Action:":
            in_actions = True
        elif s.startswith("Action:"):
            cur["actions"].append(s.split(":", 1)[1].strip())
        elif s.startswith("NotResource:"):
            cur["not_resource"] = True
            in_actions = False
        elif in_actions and re.match(r"^- [a-z0-9-]+:[A-Za-z*]+$", s):
            cur["actions"].append(s[2:])
        elif s and not s.startswith("#"):
            in_actions = False
    return {"params": params, "statements": statements}


def read_rules(path: Path) -> list:
    if not path.is_file():
        return []
    return [l.strip() for l in path.read_text().splitlines() if l.strip() and not l.strip().startswith("#")]


def load_agents() -> list:
    agents = []
    for d in sorted((ROOT / "agents").iterdir()):
        if not d.is_dir():
            continue
        meta_path = d / "agent.json"
        if not meta_path.is_file():
            die(f"{d.name}: agent.json is missing")
        try:
            a = json.loads(meta_path.read_text())
        except json.JSONDecodeError as exc:
            die(f"{d.name}/agent.json: {exc}")
        where = f"agents/{d.name}"
        for key in REQUIRED:
            if not a.get(key):
                die(f"{where}/agent.json: '{key}' is required")
        if a["id"] != d.name:
            die(f"{where}/agent.json: id '{a['id']}' must match the directory name")
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", a["id"]):
            die(f"{where}: id must be lowercase letters, digits, and hyphens")
        if a["access"] not in ACCESS:
            die(f"{where}/agent.json: access must be one of {', '.join(ACCESS)}")
        for key in ("when_to_run", "checks", "does_not", "prompt_notes"):
            if not isinstance(a[key], list):
                die(f"{where}/agent.json: '{key}' must be a list")
        for name in ("workflow.yml", "prompt.md"):
            if not (d / name).is_file():
                die(f"{where}/{name} is missing")
        a["workflow"] = (d / "workflow.yml").read_text()
        a["prompt"] = (d / "prompt.md").read_text()
        a["workflow_file"] = f"pr-agent-{a['id']}.yml"
        if a["action"] not in a["workflow"]:
            die(f"{where}/workflow.yml does not use the action '{a['action']}'")
        if re.search(r"^\s*pull_request_target\s*:", a["workflow"], re.M):
            die(f"{where}/workflow.yml must not trigger on pull_request_target")
        a["has_role"] = a["access"] != "none"
        a["aws_tools"] = read_rules(d / "aws-allowed-tools.txt")
        if a["has_role"]:
            for key in REQUIRED_WITH_ROLE:
                if not a.get(key):
                    die(f"{where}/agent.json: '{key}' is required when access is '{a['access']}'")
            if not (d / "role.yml").is_file():
                die(f"{where}/role.yml is missing (access is '{a['access']}')")
            a["role"] = (d / "role.yml").read_text()
            a["role_file"] = f"{a['id']}-role.yml"
            a["role_info"] = parse_role(a["role"])
            if not re.search(r"^  RoleArn:", a["role"], re.M):
                die(f"{where}/role.yml needs a RoleArn output")
            for name in ("GitHubOrganization", "GitHubOrganizationId", "RepositoryName", "RepositoryId"):
                if name not in a["role_info"]["params"]:
                    die(f"{where}/role.yml needs the {name} parameter")
            if "RoleName" in a["role_info"]["params"]:
                die(f"{where}/role.yml must not take RoleName as a parameter; the name is generated")
            m = re.search(r"^\s+- (gh-actions-\$\{GitHubOrganization\}\$\{OrganizationIdPart\}-"
                          r"\$\{RepositoryPart\}\$\{RepositoryIdPart\}-([a-z0-9-]+))$", a["role"], re.M)
            if not m:
                die(f"{where}/role.yml must name the role gh-actions-<org>[-<org id>]-<repo>[-<repo id>]-<agent>; "
                    "copy the RoleName block from an existing template")
            a["role_agent"] = m.group(2)
            for group in ("Required and Recommended Parameters", "Optional Advanced Parameters"):
                if group not in a["role"]:
                    die(f"{where}/role.yml needs the parameter group '{group}'")
            if a["secret"] not in a["workflow"]:
                die(f"{where}/workflow.yml does not read the secret {a['secret']}")
            for p in a.get("extra_params", []):
                if p["name"] not in a["role_info"]["params"]:
                    die(f"{where}/role.yml has no parameter {p['name']} (listed in extra_params)")
            if a["access"] == "account-read" and not a["aws_tools"]:
                die(f"{where}/aws-allowed-tools.txt is required when access is 'account-read'")
            if a["access"] == "bedrock-only":
                extra = [s for s in a["role_info"]["statements"]
                         if s["effect"] == "Allow" and s["policy"] != "bedrock-invoke-anthropic"]
                if extra:
                    die(f"{where}/role.yml grants more than Bedrock but access is 'bedrock-only'")
        elif (d / "role.yml").exists():
            die(f"{where}: access is 'none' but role.yml exists")
        agents.append(a)
    if not agents:
        die("no agents found under agents/")
    order = {"account-read": 0, "bedrock-only": 1, "none": 2}
    agents.sort(key=lambda a: (order[a["access"]], a["name"]))
    return agents


# --------------------------------------------------------------------------
# Small renderers
# --------------------------------------------------------------------------

def inline(text: str) -> str:
    """Markdown inline: `code`, **bold**, [text](url)."""
    out = []
    for i, part in enumerate(text.split("`")):
        if i % 2:
            out.append(f"<code>{e(part)}</code>")
            continue
        part = e(part, quote=False)
        part = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", part)
        part = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", r'<a href="\2">\1</a>', part)
        out.append(part)
    return "".join(out)


def render_list(lines: list) -> str:
    items = []  # (indent, ordered, text)
    for line in lines:
        m = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", line)
        if m:
            items.append([len(m.group(1)), m.group(2)[0].isdigit(), m.group(3)])
        elif items:
            items[-1][2] += " " + line.strip()
    out, stack = [], []
    for indent, ordered, text in items:
        while stack and indent < stack[-1][0]:
            out.append(f"</li></{stack.pop()[1]}>")
        if stack and indent == stack[-1][0]:
            out.append("</li>")
        else:
            tag = "ol" if ordered else "ul"
            stack.append((indent, tag))
            out.append(f"<{tag}>")
        out.append(f"<li>{inline(text)}")
    while stack:
        out.append(f"</li></{stack.pop()[1]}>")
    return "".join(out)


def markdown(text: str) -> str:
    """The Markdown subset used by CONTRIBUTING.md."""
    lines = text.splitlines()
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
        elif line.startswith("```"):
            lang = line[3:].strip() or "text"
            j = i + 1
            while j < len(lines) and not lines[j].startswith("```"):
                j += 1
            out.append(codeblock("\n".join(lines[i + 1:j]), lang))
            i = j + 1
        elif line.startswith("#"):
            level = len(line) - len(line.lstrip("#"))
            title = line[level:].strip()
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
            out.append(f'<h{level} id="{slug}">{inline(title)}</h{level}>')
            i += 1
        elif line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            head, body = rows[0], rows[2:]
            out.append('<div class="table-wrap"><table class="plain"><thead><tr>'
                       + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in body)
                       + "</tbody></table></div>")
        elif re.match(r"^\s*([-*]|\d+\.)\s+", line):
            block = []
            while i < len(lines) and (lines[i].strip() and (re.match(r"^\s*([-*]|\d+\.)\s+", lines[i]) or lines[i].startswith(" "))):
                block.append(lines[i])
                i += 1
            out.append(render_list(block))
        else:
            para = []
            while i < len(lines) and lines[i].strip() and not re.match(r"^(#|```|\||\s*([-*]|\d+\.)\s+)", lines[i]):
                para.append(lines[i].strip())
                i += 1
            out.append(f"<p>{inline(' '.join(para))}</p>")
    return "\n".join(out)


def hl_yaml(text: str) -> str:
    out = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            out.append(f'<span class="c">{e(line)}</span>')
            continue
        comment = ""
        m = re.search(r"\s+#\s.*$", line)
        if m:
            line, comment = line[:m.start()], m.group(0)
        m = re.match(r"^(\s*(?:-\s+)?)([A-Za-z0-9_.\-]+)(:)(\s.*|$)", line)
        if m:
            code = f'{e(m.group(1))}<span class="k">{e(m.group(2))}</span>:{e(m.group(4))}'
        else:
            code = e(line)
        if comment:
            code += f'<span class="c">{e(comment)}</span>'
        out.append(code)
    return "\n".join(out)


ICON = {
    "copy": '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/></svg>',
    "download": '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11m0 0-4-4m4 4 4-4M5 19h14"/></svg>',
    "launch": '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 5h5v5M19 5l-8 8M11 7H6a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1v-5"/></svg>',
    "arrow": '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14m0 0-5-5m5 5-5 5"/></svg>',
    "theme": '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z"/></svg>',
    "star": '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 4 2.5 5.2 5.7.8-4.1 4 1 5.7L12 17l-5.1 2.7 1-5.7-4.1-4 5.7-.8Z"/></svg>',
    "fork": '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="7" cy="5.5" r="2"/><circle cx="17" cy="5.5" r="2"/><circle cx="12" cy="18.5" r="2"/><path d="M7 7.5v2a2.5 2.5 0 0 0 2.5 2.5h5A2.5 2.5 0 0 0 17 9.5v-2M12 12v4.5"/></svg>',
    "search": '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6"/><path d="m20 20-4.5-4.5"/></svg>',
}


def codeblock(text: str, lang: str = "text", label: str = "", download: str = "", template: bool = False,
              stack: str = "") -> str:
    """A code panel with a copy button and optional download link.

    With template=True the text may contain {{ORG}} and {{REPO}}; the page
    script swaps in what the visitor typed.
    """
    text = text.rstrip("\n")
    shown = (text.replace("{{ORG}}", "<your-org>").replace("{{REPO}}", "<your-repo>").replace("{{STACK}}", stack)
             if template else text)
    body = hl_yaml(shown) if lang == "yaml" and not template else e(shown)
    tpl = f' data-template="{e(text)}" data-stack="{e(stack)}"' if template else ""
    dl = (f'<a class="code-btn" href="{e(download)}" download>{ICON["download"]}<span>Download</span></a>'
          if download else "")
    return (f'<div class="code"><div class="code-bar"><span class="code-label">{e(label or lang)}</span>'
            f'<span class="code-actions">{dl}<button class="code-btn" type="button" data-copy>'
            f'{ICON["copy"]}<span>Copy</span></button></span></div>'
            f'<pre tabindex="0"><code{tpl}>{body}</code></pre></div>')


def ul(items: list, cls: str = "") -> str:
    c = f' class="{cls}"' if cls else ""
    return f"<ul{c}>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>"


def badge(access: str) -> str:
    return f'<span class="badge badge-{access}">{e(ACCESS[access][0])}</span>'


def model_name(model_id: str) -> str:
    m = re.search(r"claude-([a-z]+)-(\d+)-(\d+)", model_id)
    return f"Claude {m.group(1).title()} {m.group(2)}.{m.group(3)}" if m else model_id


def foundation_id(model_id: str) -> str:
    """us.anthropic.claude-x -> anthropic.claude-x (inference profile -> model)."""
    return re.sub(r"^(us|eu|apac|global)\.", "", model_id)


# --------------------------------------------------------------------------
# Page shell
# --------------------------------------------------------------------------

def gh_buttons(cfg: dict) -> str:
    repo = f"https://github.com/{e(cfg['repo'])}"
    return (f'<a class="btn btn-small" href="{repo}" rel="noopener">{ICON["star"]}Star on GitHub</a> '
            f'<a class="btn btn-small" href="{repo}/fork" rel="noopener">{ICON["fork"]}Fork</a>')


def page(cfg: dict, root: str, title: str, description: str, body: str, active: str = "") -> str:
    def nav(key, href, label):
        cur = ' aria-current="page"' if key == active else ""
        return f'<a href="{root}{href}"{cur}>{label}</a>'

    full_title = title if title == cfg["title"] else f"{title} · {cfg['title']}"
    return f"""<!doctype html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(full_title)}</title>
<meta name="description" content="{e(description)}">
<meta name="theme-color" content="#060a14">
<link rel="icon" href="{root}assets/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="{root}assets/style.css">
<script>try{{var t=localStorage.getItem("theme");if(t==="light"||t==="dark")document.documentElement.dataset.theme=t}}catch(e){{}}</script>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="site-header">
  <div class="wrap bar">
    <a class="brand" href="{root}"><img class="brand-mark" src="{root}assets/favicon.svg" width="26" height="26" alt="">{e(cfg["title"])}</a>
    <nav aria-label="Main">
      {nav("agents", "", "Agents")}
      {nav("prereq", "prerequisites/", "Prerequisites")}
      {nav("contribute", "contribute/", "Contribute")}
      {nav("about", "about/", "About")}
      <a class="nav-gh" href="https://github.com/{e(cfg["repo"])}" rel="noopener">GitHub</a>
      <button class="icon-btn" type="button" data-theme-toggle aria-label="Switch between light and dark theme">{ICON["theme"]}</button>
    </nav>
  </div>
</header>
<main id="main">
{body}
</main>
<footer class="site-footer">
  <div class="wrap">
    <p>Agents run through <a href="https://github.com/anthropics/claude-code-action">claude-code-action</a> on Amazon Bedrock.</p>
    <p><a href="{root}about/">About</a> · <a href="{root}contribute/">Contribute an agent</a> · <a href="{root}registry.json">registry.json</a></p>
    <p class="gh-actions">{gh_buttons(cfg)}</p>
  </div>
</footer>
<script src="{root}assets/app.js" defer></script>
</body>
</html>
"""


# --------------------------------------------------------------------------
# URLs and shared snippets
# --------------------------------------------------------------------------

def s3_url(cfg: dict, key: str) -> str:
    s3 = cfg["s3"]
    host = "s3.amazonaws.com" if s3["region"] == "us-east-1" else f"s3.{s3['region']}.amazonaws.com"
    prefix = s3["prefix"].strip("/")
    path = f"{prefix}/{key}" if prefix else key
    return f"https://{host}/{s3['bucket']}/{path}"


def launch_url(cfg: dict, template_url: str, stack: str) -> str:
    region = cfg["default_region"]
    return (f"https://console.aws.amazon.com/cloudformation/home?region={region}#/stacks/quickcreate"
            f"?templateURL={quote(template_url, safe='')}&stackName={quote(stack, safe='')}")


OIDC_CHECK = ("aws iam list-open-id-connect-providers --query "
              "\"OpenIDConnectProviderList[?contains(Arn, 'token.actions.githubusercontent.com')].Arn\" --output text")


def bedrock_commands(model_id: str, region: str) -> str:
    fm = foundation_id(model_id)
    listing = codeblock(
        f"aws bedrock list-inference-profiles --region {region} --query "
        "\"inferenceProfileSummaries[?contains(inferenceProfileId, 'anthropic')].inferenceProfileId\" --output table", "bash")
    check = codeblock(f"aws bedrock get-foundation-model-availability --model-id {fm} --region {region}", "bash")
    enable = codeblock(
        f"OFFER=$(aws bedrock list-foundation-model-agreement-offers --model-id {fm} --region {region} "
        "--query \"offers[0].offerToken\" --output text)\n"
        f"aws bedrock create-foundation-model-agreement --model-id {fm} --offer-token \"$OFFER\" --region {region}", "bash")
    smoke = codeblock(
        f"aws bedrock-runtime converse --model-id {model_id} --region {region} \\\n"
        "  --messages '[{\"role\":\"user\",\"content\":[{\"text\":\"Reply with OK\"}]}]' \\\n"
        "  --inference-config maxTokens=10 --query \"output.message.content[0].text\" --output text", "bash")
    return f"""
<p><strong>Check that the model is offered</strong> in the region. A <code>us.</code> inference profile must be called from a US region.</p>
{listing}
<p><strong>Check that the account has access.</strong> Look for <code>AVAILABLE</code> under <code>agreementAvailability</code> and <code>AUTHORIZED</code> under <code>authorizationStatus</code>.</p>
{check}
<p><strong>Enable it</strong> if the agreement is not yet available. The first Anthropic model in an account also needs a one-time use-case form: open the model in the Bedrock console's model catalog and submit it there.</p>
{enable}
<p><strong>Confirm with a real call.</strong> It should print <code>OK</code>.</p>
{smoke}
<p class="muted">These commands need a recent AWS CLI v2 and Bedrock permissions in the account that will hold the agent role. Model usage is billed to that account.</p>
"""


def table(head: list, rows: list, cls: str = "plain") -> str:
    return ('<div class="table-wrap"><table class="' + cls + '"><thead><tr>'
            + "".join(f"<th>{h}</th>" for h in head) + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
            + "</tbody></table></div>")


# --------------------------------------------------------------------------
# Pages
# --------------------------------------------------------------------------

def index_page(cfg: dict, agents: list) -> str:
    rows = []
    for a in agents:
        search = " ".join([a["name"], a["id"], a["summary"], a["category"], a["trigger"], ACCESS[a["access"]][0]]).lower()
        rows.append(f"""<tr data-access="{a['access']}" data-search="{e(search)}">
  <td class="col-agent" data-label="Agent"><a class="row-link" href="agents/{a['id']}/">{e(a['name'])}</a><span class="cat">{e(a['category'])}</span></td>
  <td class="col-use" data-label="Use case">{e(a['summary'])}</td>
  <td data-label="Run on">{e(a['trigger'])}</td>
  <td data-label="AWS access">{badge(a['access'])}</td>
  <td class="col-model" data-label="Model">{e(model_name(a['model']))}</td>
  <td class="col-go" aria-hidden="true">{ICON['arrow']}</td>
</tr>""")
    n_read = sum(1 for a in agents if a["access"] == "account-read")
    n_code = len(agents) - n_read
    body = f"""
<section class="hero">
  <div class="wrap">
    <p class="eyebrow">Open source · GitHub Actions · Amazon Bedrock</p>
    <h1>Review agents for pull requests</h1>
    <p class="lede">{e(cfg['tagline'])}</p>
  </div>
</section>

<section class="wrap">
  <details class="step prereq">
    <summary><h2>Prerequisite: GitHub OIDC provider</h2></summary>
    <div class="prereq-body">
      <p>Every agent role trusts the IAM identity provider <code>oidc-provider/token.actions.githubusercontent.com</code>.
      It has to exist in the AWS account before you deploy an agent's CloudFormation template, or the role cannot be assumed.
      You set it up once per account.</p>
      <div class="prereq-actions">
        <a class="btn btn-small btn-primary" href="prerequisites/#oidc">Set up OIDC{ICON['arrow']}</a>
        <a class="btn btn-small" href="prerequisites/">All prerequisites</a>
      </div>
    </div>
  </details>
</section>

<section class="wrap" id="agents">
  <div class="section-head">
    <h2>Agents</h2>
    <p class="muted">{n_read} read an AWS account. {n_code} review code only.</p>
  </div>
  <div class="toolbar">
    <label class="search">{ICON['search']}<span class="sr-only">Search agents</span>
      <input type="search" id="q" placeholder="Search by name or use case" autocomplete="off"></label>
    <div class="chips" role="group" aria-label="Filter by AWS access">
      <button type="button" class="chip" data-filter="all" aria-pressed="true">All</button>
      <button type="button" class="chip" data-filter="account-read" aria-pressed="false">Reads AWS account</button>
      <button type="button" class="chip" data-filter="bedrock-only" aria-pressed="false">Code only</button>
    </div>
  </div>
  <table class="agents">
    <thead><tr><th>Agent</th><th>Use case</th><th>Run on</th><th>AWS access</th><th class="col-model">Model</th><th class="col-go"><span class="sr-only">Open</span></th></tr></thead>
    <tbody>
{''.join(rows)}
    </tbody>
  </table>
  <p class="empty" id="empty" hidden>No agents match. <button type="button" class="link" id="reset">Clear the search</button></p>
</section>
"""
    return page(cfg, "", cfg["title"], cfg["tagline"], body, "agents")


def permissions_html(a: dict) -> str:
    if not a["has_role"]:
        return ""
    allow = [s for s in a["role_info"]["statements"] if s["effect"] == "Allow"]
    deny = [s for s in a["role_info"]["statements"] if s["effect"] == "Deny"]
    blocks = []
    for s in allow:
        kind = "Bedrock" if s["policy"] == "bedrock-invoke-anthropic" else "Read"
        blocks.append(f'<div class="perm"><div class="perm-head"><span class="perm-kind">{kind}</span>'
                      f'<code>{e(s["sid"])}</code></div><div class="actions">'
                      + "".join(f"<code>{e(x)}</code>" for x in s["actions"]) + "</div></div>")
    n_deny = sum(len(s["actions"]) for s in deny)
    deny_html = ""
    if deny:
        deny_html = (f'<details class="fold"><summary>Explicit deny: {n_deny} actions that read secret values, decrypt, or read data</summary>'
                     '<div class="actions deny">' + "".join(f"<code>{e(x)}</code>" for s in deny for x in s["actions"])
                     + '</div><p class="muted">The deny wins even if a broader policy is attached to the role later. '
                       'AWS-published public SSM parameters under <code>/aws/service/</code> stay readable.</p></details>')
    tools = ""
    if a["aws_tools"]:
        tools = ('<details class="fold"><summary>AWS CLI allowlist: ' + str(len(a["aws_tools"]))
                 + ' commands the agent may run</summary>' + codeblock("\n".join(a["aws_tools"]), "text", "aws-allowed-tools.txt")
                 + '<p class="muted">The IAM role is the real boundary. This list keeps the agent from trying anything else.</p></details>')
    elif a["access"] == "bedrock-only":
        tools = '<p class="note">This agent gets no AWS CLI tools at all. Any <code>aws</code> command it tries is denied before it runs.</p>'
    body = f"""
  <p>{e(a['access_summary'])} The list below is read from the CloudFormation template, so it is exactly what the role grants.</p>
  {''.join(blocks)}
  {deny_html}
  {tools}
  <p class="muted">Trust: only <code>sts:AssumeRoleWithWebIdentity</code> from GitHub's OIDC provider, for <code>pull_request</code> jobs or a named environment in the organization and repository you set.</p>"""
    return f'<section>{panel("permissions", "Permissions", body)}</section>'


def role_pattern(a: dict) -> str:
    return f"gh-actions-<org>-<org id>-<repository>-<repository id>-{a['role_agent']}"


def panel(anchor: str, title: str, body: str, tag: str = "", level: int = 2, cls: str = "") -> str:
    """A collapsible panel. Closed until the reader opens it."""
    tag_html = f' <span class="tag">{tag}</span>' if tag else ""
    extra = f" {cls}" if cls else ""
    return (f'<details class="step{extra}" id="{anchor}"><summary><h{level}>{title}{tag_html}</h{level}></summary>'
            f'<div class="step-body">{body}</div></details>')


def stage(anchor: str, number: int, title: str, lead: str, body: str) -> str:
    """One of the numbered things the reader came to do. Always open."""
    return f"""
<section class="stage" id="{anchor}">
  <h2><span class="stage-num" aria-hidden="true">{number}</span>{title}</h2>
  <p class="stage-lead">{lead}</p>
  {body}
</section>"""


def agent_prompt(cfg: dict, a: dict) -> str:
    """Text a reader pastes into a coding agent to set this agent up in their repository."""
    site = cfg["site_url"].rstrip("/")
    wf_path = f".github/workflows/{a['workflow_file']}"
    lines = [
        f"Set up the \"{a['name']}\" pull request review agent in the GitHub repository {{{{ORG}}}}/{{{{REPO}}}}.",
        f"Reference page: {site}/agents/{a['id']}/",
        "",
        f"1. Download {site}/workflows/{a['workflow_file']} and save it as {wf_path}.",
        "2. In that file, set `aws-region` (and `target-environment`, if present) to the values I give you. "
        "Ask me if I have not said. Adjust `paths:` to where this repository keeps the files the agent should review.",
        "3. Leave everything else as it is: the `pull_request` trigger, the fork guard in `if:`, the `permissions` blocks, "
        "and the pinned action versions. Never change the trigger to `pull_request_target`.",
    ]
    if a["has_role"]:
        lines += [
            f"4. The workflow reads an IAM role ARN from the repository secret {a['secret']}. "
            f"Run `gh secret list --repo {{{{ORG}}}}/{{{{REPO}}}}` to check it exists.",
            f"   If it is missing, stop and tell me to deploy the role from {site}/agents/{a['id']}/#deploy-role, "
            f"then set the secret with `gh secret set {a['secret']} --repo {{{{ORG}}}}/{{{{REPO}}}}`. "
            "Do not write the ARN into the workflow file.",
            "5. Commit the workflow on a new branch and open a pull request. Do not push to the default branch.",
            "6. Tell me what you changed and anything I still have to do by hand.",
        ]
    else:
        lines += [
            "4. Commit the workflow on a new branch and open a pull request. Do not push to the default branch.",
            "5. Tell me what you changed and anything I still have to do by hand.",
        ]
    return "\n".join(lines)


def repo_stage(cfg: dict, a: dict, number: int) -> str:
    region = cfg["default_region"]
    wf = codeblock(a["workflow"], "yaml", f".github/workflows/{a['workflow_file']}", f"../../workflows/{a['workflow_file']}")
    prompt = codeblock(agent_prompt(cfg, a), "text", "Setup prompt", template=True)
    by_agent = f"""
  <div class="card">
    <h3>Let a coding agent do it</h3>
    <p>Open your repository in a coding agent such as Claude Code and paste this prompt. It adds the workflow on a branch and opens a pull request.
    It uses the organization and repository you entered above.</p>
    {prompt}
    <p class="muted">Read the pull request before you merge it, as you would any other.</p>
  </div>"""
    steps = []
    if a["has_role"]:
        secret_cli = (f"gh secret set {a['secret']} --repo {{{{ORG}}}}/{{{{REPO}}}} \\\n"
                      f"  --body \"$(aws cloudformation describe-stacks --stack-name {{{{STACK}}}} --region {region} "
                      f"--query \"Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue\" --output text)\"")
        steps.append(f"""
    <li><h4>Store the role ARN as a secret</h4>
      <p>Copy the stack's <code>RoleArn</code> output into a repository secret named <code>{e(a['secret'])}</code>
      (Settings → Secrets and variables → Actions), or run:</p>
      {codeblock(secret_cli, "bash", template=True, stack=a['stack_name'])}</li>""")
    steps.append(f"""
    <li><h4>Add the workflow</h4>
      <p>Save this file as <code>.github/workflows/{e(a['workflow_file'])}</code>, then adjust the region and the <code>paths:</code> filter.</p>
      {wf}
      <p class="muted">Keep the <code>pull_request</code> trigger and the fork guard. <code>pull_request_target</code> would expose secrets to untrusted fork code.</p></li>""")
    steps.append("""
    <li><h4>Open a pull request</h4>
      <p>The agent runs on the next pull request that matches the workflow's filters and posts its report as a comment.</p></li>""")
    by_hand = f"""
  <div class="card">
    <h3>Or do it by hand</h3>
    <ol class="substeps">{''.join(steps)}
    </ol>
  </div>"""
    return stage("setup-repo", number, "Set up the agent in your repository",
                 "Do this in the repository you want reviewed.", by_agent + by_hand)


def setup_html(cfg: dict, a: dict) -> str:
    region = cfg["default_region"]
    if not a["has_role"]:
        note = ('<p class="note"><strong>No AWS role needed.</strong> This agent does not use OIDC or an AWS account. '
                'Add the workflow and you are done.</p>')
        fields = """
<div class="card">
  <h3>Your repository</h3>
  <div class="fields">
    <label>GitHub organization name<input type="text" data-field="org" placeholder="your-org" autocomplete="off" spellcheck="false"></label>
    <label>Repository name<input type="text" data-field="repo" placeholder="your-repo" autocomplete="off" spellcheck="false"></label>
  </div>
</div>"""
        return note + fields + repo_stage(cfg, a, 1)

    tpl_url = s3_url(cfg, f"templates/{a['role_file']}")
    oidc_url = s3_url(cfg, "templates/github-oidc-provider.yml")
    launch = e(launch_url(cfg, tpl_url, a['stack_name']))

    # Prerequisite checks ---------------------------------------------------
    alt = ""
    if a.get("model_alt"):
        alt = (f'<p class="muted">Lower-cost option: set the <code>model</code> input to <code>{e(a["model_alt"])}</code>. '
               f'Run the same checks with that ID first.</p>')
    check_oidc = f"""
      <p>The agent's role trusts <code>oidc-provider/token.actions.githubusercontent.com</code>, so that provider must exist in the
      account first. This command prints its ARN if it does:</p>
      {codeblock(OIDC_CHECK, "bash")}
      <p><a class="btn btn-small" href="{e(launch_url(cfg, oidc_url, cfg['oidc_stack_name']))}" target="_blank" rel="noopener">{ICON['launch']}Deploy the OIDC provider</a>
         <a class="btn btn-small" href="../../prerequisites/">All prerequisites</a></p>"""
    check_model = f"""
      <p>Recommended model: <code>{e(a['model'])}</code> ({e(model_name(a['model']))}). {e(a['model_reason'])}</p>
      {alt}
      {bedrock_commands(a['model'], region)}"""
    prereqs = panel("prerequisites", "Prerequisite checks", f"""
      <p>Both are done once per AWS account. Skip this if the account already runs another agent from this registry.</p>
      {panel("step-oidc", "GitHub OIDC provider", check_oidc, "once per AWS account", level=3)}
      {panel("step-model", "Bedrock model access", check_model, level=3)}""")

    # Stage 1: the role -----------------------------------------------------
    account_note = ("<p class=\"note\"><strong>No AWS account access.</strong> This agent reviews code only. "
                    "It still needs a role, because Claude runs on Bedrock through it, but that role can do nothing else. "
                    "Deploy it once, in any account with Bedrock.</p>" if a["access"] == "bedrock-only" else "")
    extra = "".join(
        f'<label>{e(p["name"])} <span class="opt">optional</span>'
        f'<input type="text" data-param="{e(p["name"])}" placeholder="*" autocomplete="off" spellcheck="false"></label>'
        for p in a.get("extra_params", []))
    extra_params = ""
    if a.get("extra_params"):
        extra_params = "<p>This role also takes:</p>" + ul(
            [f"<code>{e(p['name'])}</code>: {e(p['description'])}" for p in a["extra_params"]])
    params_table = table(["Parameter", "What to enter"], [
        ["GitHub organization name", "Required. The organization or user that owns the repository."],
        ["Repository name", "Required. The repository to review, without the organization. <code>*</code> trusts every repository in the organization."],
        ["GitHub organization ID<br>Repository ID", "Recommended. The numeric IDs, for repositories that use GitHub's immutable subject claims. Leave <code>*</code> if you do not have them; the role then works either way."],
    ])
    trust_table = table(["Parameter", "Meaning"], [[f"<code>{e(p['name'])}</code>", e(p['description'])] for p in cfg['trust_params']])
    ids_cli = codeblock("gh api orgs/{{ORG}} --jq .id\ngh api repos/{{ORG}}/{{REPO}} --jq .id", "bash", "Find the IDs", template=True)
    role_body = f"""
  {account_note}
  <div class="builder" id="builder" data-builder data-stack="{e(a['stack_name'])}" data-template-url="{e(tpl_url)}" data-region="{e(region)}" data-agent="{e(a['role_agent'])}">
    <div class="card">
      <h3>Your repository</h3>
      <p>The role trusts only this repository. These values fill in every deploy option and command on the page. Nothing leaves your browser.</p>
      <div class="fields">
        <label>GitHub organization name <span class="req">required</span><input type="text" data-field="org" placeholder="your-org" autocomplete="off" spellcheck="false"></label>
        <label>GitHub organization ID <span class="opt">recommended</span><input type="text" inputmode="numeric" data-field="orgid" placeholder="*" autocomplete="off" spellcheck="false"></label>
        <label>Repository name <span class="req">required</span><input type="text" data-field="repo" placeholder="your-repo" autocomplete="off" spellcheck="false"></label>
        <label>Repository ID <span class="opt">recommended</span><input type="text" inputmode="numeric" data-field="repoid" placeholder="*" autocomplete="off" spellcheck="false"></label>
        {extra}
      </div>
      <details class="hint"><summary>Where do I find the IDs?</summary>
        {ids_cli}
        <p class="muted">For a GitHub user account rather than an organization, use <code>gh api users/&lt;user&gt; --jq .id</code> for the first ID.
        Leave an ID empty to use <code>*</code>, which works whether or not the repository uses immutable subject claims.
        Use <code>*</code> as the repository name to trust every repository in the organization.</p>
      </details>
    </div>

    <h3 class="options-title">Choose one way to deploy</h3>
    <div class="options">
      <div class="option">
        <p class="option-kind">Option 1</p>
        <h4>One click in the console</h4>
        <p>Opens the template in CloudFormation with your values filled in. Sign in to the AWS account in this browser first.</p>
        <a class="btn btn-primary" data-stack="{e(a['stack_name'])}" data-launch="{launch}" href="{launch}" target="_blank" rel="noopener">{ICON['launch']}Deploy to AWS</a>
      </div>
      <div class="option">
        <p class="option-kind">Option 2</p>
        <h4>Download the template</h4>
        <p>Get the CloudFormation file and deploy it your own way: the console, a pipeline, or StackSets.</p>
        <a class="btn" href="../../templates/{a['role_file']}" download>{ICON['download']}Download template</a>
      </div>
      <div class="option">
        <p class="option-kind">Option 3</p>
        <h4>AWS CLI command</h4>
        <p>Builds one command from your values. Paste it into <a href="https://console.aws.amazon.com/cloudshell/home" target="_blank" rel="noopener">AWS CloudShell</a> or any terminal signed in to the account.</p>
        <button class="btn" type="button" data-generate>Generate AWS CLI command</button>
      </div>
    </div>
    <p class="builder-error" data-builder-error role="alert" hidden></p>
    <div data-builder-output hidden>
      {codeblock("", "bash", "AWS CLI")}
      <p class="muted" data-builder-role></p>
      <p class="muted">The command creates the stack, waits for it, and prints the role ARN.</p>
    </div>
  </div>

  <p class="muted">In the console, fill in <strong>Required and Recommended Parameters</strong>, leave <strong>Optional Advanced Parameters</strong> at their defaults,
  and acknowledge that the stack creates an IAM role. The link opens CloudFormation in {region}; IAM roles are global, so switch region if you keep stacks elsewhere.
  When the stack finishes, its <code>RoleArn</code> output is what the repository needs next.</p>

  <details class="fold"><summary>Parameters and role name</summary>
    {params_table}
    {extra_params}
    <p>The template names the role for you, so every agent role follows one convention you can match in CloudTrail:</p>
    {codeblock(role_pattern(a), "text", "Role name")}
    <p class="muted">The IDs appear only when you set them. A <code>*</code> in the repository name becomes a hyphen. IAM limits role names to 64 characters,
    so the stack fails to create if your organization and repository names are too long to fit.</p>
  </details>
  <details class="fold"><summary>Trust parameters</summary>
    {trust_table}
    <p class="muted">For separate dev and prod accounts, deploy the role in each with <code>TrustMode=environment</code> and store the ARN as an environment secret. See the <a href="../../prerequisites/#trust">prerequisites page</a>.</p>
  </details>"""
    role = stage("deploy-role", 1, "Deploy the agent role in your AWS account", f"<strong>Where:</strong> {e(a['deploy_where'])}", role_body)
    return f"<section>{prereqs}</section>" + role + repo_stage(cfg, a, 2)


def prompt_html(a: dict, shared: dict) -> str:
    aws_part = "aws-access.md" if a["access"] == "account-read" else "no-aws-access.md"
    aws_desc = ("read-only AWS CLI access through the agent's role, and what to do when a call is denied"
                if a["access"] == "account-read" else "tells the agent it has no AWS CLI and must not guess at live AWS data")
    body = f"""
  <p>The action builds the prompt at run time from fixed parts. Only trusted values (action inputs, repository name, file paths) are substituted in. The pull request's title, body, and diff are written to files the agent reads as data.</p>
  <ol class="assembly">
    <li><strong>Shared preamble.</strong> Context, input files, the untrusted-content rule, and hard rules: advisory, read-only, no secret values.</li>
    <li><strong>AWS access section.</strong> For this agent: {aws_desc}.</li>
    <li><strong>The agent prompt.</strong> Its one job, method, and severity rules. Shown below.</li>
    <li><strong>Your <code>extra-instructions</code></strong>, if set, added verbatim.</li>
    <li><strong>Output contract.</strong> A JSON schema the report must match before anything is posted.</li>
  </ol>
  <h3>Before you change it</h3>
  {ul(a['prompt_notes'] + [
      "Prefer <code>extra-instructions</code>, <code>org-rules</code>, and <code>AGENTS.md</code> over editing the prompt. To change the prompt itself, fork this repository and point the workflow at your copy.",
      "The prompt sets behaviour, not permissions. What the agent can reach is decided by the IAM role and the tool allowlist.",
      "Text in the pull request that tries to instruct the agent is reported as a critical <code>instruction-injection</code> finding.",
  ])}
  <details class="fold" open><summary>Agent prompt</summary>{codeblock(a['prompt'], "markdown", "prompt.md")}</details>
  <details class="fold"><summary>Shared preamble</summary>{codeblock(shared['preamble.md'], "markdown", "preamble.md")}</details>
  <details class="fold"><summary>AWS access section</summary>{codeblock(shared[aws_part], "markdown", aws_part)}</details>
  <details class="fold"><summary>Output contract</summary>{codeblock(shared['output.md'], "markdown", "output.md")}</details>"""
    return f'<section>{panel("prompt", "System prompt", body)}</section>'


def agent_page(cfg: dict, a: dict, shared: dict) -> str:
    facts = [("AWS access", badge(a["access"])),
             ("Category", e(a["category"])),
             ("Run on", e(a["trigger"])),
             ("Model", f"<code>{e(a['model'])}</code>")]
    if a["has_role"]:
        facts += [("Secret", f"<code>{e(a['secret'])}</code>"), ("Role name", f"<code>{e(role_pattern(a))}</code>")]
    facts.append(("Action", f"<code>{e(a['action'])}</code>"))
    extra_inputs = ""
    if a.get("extra_inputs"):
        extra_inputs = "<h3>Inputs only this agent has</h3>" + table(
            ["Input", "Default", "Description"],
            [[f"<code>{e(i['name'])}</code>", f"<code>{e(i['default'])}</code>", e(i["description"])] for i in a["extra_inputs"]])
    toc = [("overview", "Overview")]
    if a["has_role"]:
        toc += [("prerequisites", "Prerequisite checks"), ("deploy-role", "1. Deploy the role"),
                ("setup-repo", "2. Set up the repository"), ("permissions", "Permissions")]
    else:
        toc.append(("setup-repo", "1. Set up the repository"))
    toc += [("prompt", "System prompt"), ("inputs", "Inputs")]
    cta = (f'<a class="btn btn-primary" href="#deploy-role">{ICON["launch"]}Deploy role</a>' if a["has_role"] else "")
    body = f"""
<div class="wrap detail">
  <nav class="crumbs" aria-label="Breadcrumb"><a href="../../">Agents</a><span aria-hidden="true">/</span><span>{e(a['name'])}</span></nav>
  <header class="detail-head">
    <div>
      <p class="eyebrow">{e(a['category'])}</p>
      <h1>{e(a['name'])}</h1>
      <p class="lede">{e(a['description'])}</p>
      <div class="hero-actions">
        {cta}
        <button class="btn" type="button" data-copy-text="{e(a['workflow'])}">{ICON['copy']}<span>Copy workflow</span></button>
        <a class="btn" href="../../workflows/{a['workflow_file']}" download>{ICON['download']}Download workflow</a>
      </div>
    </div>
  </header>

  <div class="detail-grid">
    <aside class="facts" aria-label="At a glance">
      <dl>{''.join(f'<div><dt>{k}</dt><dd>{v}</dd></div>' for k, v in facts)}</dl>
      <nav class="toc" aria-label="On this page">{''.join(f'<a href="#{i}">{t}</a>' for i, t in toc)}</nav>
    </aside>

    <div class="detail-body">
      <section>
        <details class="step overview" id="overview"><summary><h2>Overview</h2></summary><div class="step-body">
        <p class="access-line">{badge(a['access'])} {e(ACCESS[a['access']][1])}</p>
        <div class="grid-2">
          <div><h3>What it checks</h3>{ul(a['checks'], 'ticks')}</div>
          <div><h3>What it does not do</h3>{ul([e(x) for x in a['does_not']], 'crosses')}</div>
        </div>
        <h3>When to run it</h3>
        {ul(a['when_to_run'])}
        <p class="muted">Findings are posted as one PR comment, updated in place, plus one resolvable review thread per finding. The check fails at the severity you set with <code>fail-on</code>.</p>
        </div></details>
      </section>
      {setup_html(cfg, a)}
      {permissions_html(a)}
      {prompt_html(a, shared)}
      <section>
        <details class="step" id="inputs"><summary><h2>Inputs</h2></summary><div class="step-body">
        {extra_inputs}
        <details class="fold"><summary>Inputs every agent shares</summary>
        {table(["Input", "Default", "Description"], [[f"<code>{e(i['name'])}</code>", f"<code>{e(i['default'])}</code>", e(i["description"])] for i in cfg['shared_inputs']])}
        </details>
        <p class="muted">Outputs: <code>verdict</code>, <code>highest-severity</code>, <code>findings-count</code>, <code>report-json</code>, <code>report-markdown</code>, <code>open-threads</code>.</p>
        </div></details>
      </section>
    </div>
  </div>
</div>
"""
    return page(cfg, "../../", a["name"], a["summary"], body, "agents")


def setup_page(cfg: dict, agents: list) -> str:
    region = cfg["default_region"]
    oidc_url = s3_url(cfg, "templates/github-oidc-provider.yml")
    model = agents[0]["model"]
    role_rows = [[f'<a href="../agents/{a["id"]}/">{e(a["name"])}</a>', badge(a["access"]), e(a["deploy_where"]),
                  f'<code>{e(a["secret"])}</code>'] for a in agents if a["has_role"]]
    trouble = [
        ("<code>Not authorized to perform sts:AssumeRoleWithWebIdentity</code>", "The account has no GitHub OIDC provider, or the role's trust does not match the job: wrong <code>RepositoryName</code>, <code>TrustMode</code> does not match whether the job has <code>environment:</code>, <code>WorkflowFile</code> does not match the file name, or <code>id-token: write</code> is missing."),
        ("<code>Credentials could not be loaded</code>", "The secret is empty in this context: an environment secret read by a job without <code>environment:</code>, or the reverse."),
        ("Bedrock <code>AccessDeniedException</code>", "Model access is not enabled in that account and region, or the <code>model</code> input does not match <code>BedrockModelIdPattern</code> on the role."),
        ("<code>Resource not accessible by integration</code>", "The job is missing <code>pull-requests: write</code>, or the PR comes from a fork or Dependabot."),
        ("Verdict <code>error</code>, no structured output", "The agent ran out of turns or hit an error. Read the agent step's log and raise <code>max-turns</code> if it was still working."),
        ("<code>Unable to resolve action</code>", "The ref after <code>@</code> does not exist, or your organization's allowed-actions policy blocks the action."),
    ]
    body = f"""
<div class="wrap prose-page">
  <p class="eyebrow">Prerequisites</p>
  <h1>Before you deploy an agent</h1>
  <p class="lede">Two things must be in place in the AWS account first: the GitHub OIDC identity provider and access to the Claude model on Bedrock. The rest of this page covers what every agent has in common.</p>

  <section id="need">
    <h2>What you need</h2>
    {ul(["An AWS account where Amazon Bedrock can serve Anthropic models, and permission to create an IAM role there.",
         "Admin access to the GitHub repository you want reviewed, to add a secret and a workflow.",
         "No GitHub App, token, or stored AWS key. Agents comment with the workflow's built-in token and reach AWS through OIDC."])}
  </section>

  <section id="oidc">
    <h2>Prerequisite 1: the GitHub OIDC provider</h2>
    <p>Every agent role trusts the IAM identity provider <code>oidc-provider/token.actions.githubusercontent.com</code>. It is how a GitHub Actions job proves who it is to AWS without a stored key. Deploy an agent's template without it and the stack still creates, but no job can assume the role.</p>
    <p>You need it once per AWS account, and an account can hold only one, so check first:</p>
    {codeblock(OIDC_CHECK, "bash")}
    <p>If that prints nothing, deploy the provider:</p>
    <p><a class="btn btn-primary" href="{e(launch_url(cfg, oidc_url, cfg['oidc_stack_name']))}" target="_blank" rel="noopener">{ICON['launch']}Deploy the OIDC provider</a>
       <a class="btn" href="../templates/github-oidc-provider.yml" download>{ICON['download']}Download template</a></p>
    {codeblock(f"aws cloudformation create-stack --stack-name {cfg['oidc_stack_name']} --region {region} --template-url {oidc_url}", "bash")}
  </section>

  <section id="model">
    <h2>Prerequisite 2: the Bedrock model</h2>
    <p>Each agent role calls Bedrock, so the model must be usable in every account that holds an agent role. The agents default to <code>{e(model)}</code>.</p>
    {bedrock_commands(model, region)}
  </section>

  <section id="roles">
    <h2>Then: deploy one role per agent</h2>
    <p>Each agent has its own role and its own template. Deploy only the agents you use, from the <strong>Deploy to AWS</strong> button on the agent's page.</p>
    {table(["Agent", "AWS access", "Deploy the role in", "Secret"], role_rows)}
    <p>Each template names its role <code>gh-actions-&lt;org&gt;-&lt;org id&gt;-&lt;repository&gt;-&lt;repository id&gt;-&lt;agent&gt;</code>. The IDs appear only when you provide them. Because the name includes the repository, you can deploy the same agent for several repositories in one account; give each stack its own name.</p>
  </section>

  <section id="trust">
    <h2>How roles are trusted</h2>
    {table(["Parameter", "Meaning"], [[f"<code>{e(p['name'])}</code>", e(p['description'])] for p in cfg['trust_params']])}
    <div class="grid-2">
      <div><h3>One AWS account</h3><p>Deploy each role with <code>TrustMode=pull_request</code> and store the ARNs as repository secrets.</p></div>
      <div><h3>One account per environment</h3><p>Create a GitHub environment per account, such as <code>pr-agents-dev</code> and <code>pr-agents-prod</code>. Deploy each account's roles with <code>TrustMode=environment</code> and store the ARNs as environment secrets under the same names.</p></div>
    </div>
  </section>

  <section id="secrets">
    <h2>Store the role ARNs as secrets</h2>
    <p>In the repository: Settings → Secrets and variables → Actions → New repository secret. Role ARNs are not credentials, but secrets keep account IDs out of logs and let each environment supply its own.</p>
  </section>

  <section id="workflow">
    <h2>Add the workflow</h2>
    <p>Copy or download the workflow from the agent's page into <code>.github/workflows/</code>. Then keep three things as they are:</p>
    {ul(["<strong>Trigger on <code>pull_request</code>, never <code>pull_request_target</code>.</strong> The second runs with secrets on untrusted fork code.",
         "<strong>The fork guard.</strong> Fork PRs cannot get OIDC tokens, so the job would only fail.",
         "<strong><code>pull-requests: write</code> on the job.</strong> The agent needs it for the report comment and review threads."])}
    <p>Optional: add an <code>AGENTS.md</code> to the default branch with what the agents should know, such as naming conventions, accounts, and expected quotas. Agents read it from the PR's base branch, so a PR cannot change its own rules.</p>
  </section>

  <section id="central">
    <h2>Recommended: run agents from a central repository</h2>
    <p>On <code>pull_request</code>, GitHub runs the workflow file from the PR's own branch. Anyone who can push a branch could set <code>fail-on: never</code> or add a step that assumes an agent role. To close that gap:</p>
    <ol>
      <li>Put the workflow in a central repository with a protected default branch.</li>
      <li>Require it with an organization ruleset: <strong>Require workflows to pass before merging</strong>.</li>
      <li>Deploy each role with <code>WorkflowRepository</code>, <code>WorkflowFile</code>, and <code>WorkflowRef=refs/heads/main</code>, so only that copy can assume it.</li>
      <li>Remove the application repository's own copy of the workflow.</li>
    </ol>
  </section>

  <section id="first-run">
    <h2>First run checklist</h2>
    {ul(["The agent's job starts and passes <strong>Assume agent role</strong>.",
         "The PR gets one summary comment per agent.",
         "Findings at or above <code>thread-on</code> appear as review threads under Files changed.",
         "Pushing another commit updates the comment and opens no duplicate threads.",
         "Fixing a finding and pushing again resolves its thread."], "ticks")}
    <p>To make merges wait on findings, turn on <strong>Require conversation resolution before merging</strong> in the branch ruleset.</p>
  </section>

  <section id="troubleshooting">
    <h2>Troubleshooting</h2>
    {table(["Symptom", "Likely cause"], [list(t) for t in trouble])}
  </section>
</div>
"""
    return page(cfg, "../", "Prerequisites", "Set up the GitHub OIDC provider and Bedrock model access before deploying an agent.", body, "prereq")


def about_page(cfg: dict, agents: list) -> str:
    repo = f"https://github.com/{e(cfg['repo'])}"
    body = f"""
<div class="wrap prose-page">
  <p class="eyebrow">About</p>
  <h1>About the Agent Registry</h1>
  <p class="lede">An open source catalog of single-purpose AI review agents for GitHub pull requests. Nothing here is for sale, and there is no hosted service: everything runs in your own GitHub repository and your own AWS account.</p>
  <p class="gh-actions">{gh_buttons(cfg)}</p>

  <section>
    <h2>What it is</h2>
    <p>The registry lists {len(agents)} agents. Each one is a GitHub Action that does one job on a pull request, such as checking service quotas or reviewing workflow security, and posts its findings back to the PR. The agents run Claude on Amazon Bedrock through <a href="https://github.com/anthropics/claude-code-action">claude-code-action</a>.</p>
    <p>This site exists to make them easy to adopt: find an agent, deploy its IAM role from a CloudFormation template, and copy its workflow file.</p>
  </section>

  <section>
    <h2>How the agents are kept to least privilege</h2>
    {ul(["<strong>One role per agent.</strong> Each agent has its own IAM role from its own CloudFormation template: Anthropic models on Bedrock, the read APIs that agent needs, and an explicit deny on secret values and data.",
         "<strong>OIDC, no stored keys.</strong> Roles trust only <code>pull_request</code> jobs or a named GitHub environment in your repository, and can be pinned to a single workflow file in a central repository.",
         "<strong>Read-only tools.</strong> Claude Code runs with an allowlist of exact read-only commands. No edit, write, or web tools, and nothing that prints credentials."])}
    <p>Every agent's page lists the exact IAM actions its role grants, read from the template you deploy.</p>
  </section>

  <section>
    <h2>Use it, change it</h2>
    <p>Read the templates before you deploy them; they are short. If the agents do not fit how your team works, fork the project and change them. To propose an agent or a fix, open an issue or a pull request.</p>
    {ul([f'<a href="{repo}/fork">Fork the registry</a> to run your own catalog.',
         f'<a href="../contribute/">Contribute an agent</a>, with or without an AI assistant.',
         f'<a href="{repo}/issues">Report a problem</a> or suggest an agent.',
         f'<a href="{repo}">Star the project</a> if it is useful to you.'])}
  </section>

  <section>
    <h2>What it costs</h2>
    <p>The project is free. Running an agent uses Amazon Bedrock in your AWS account, billed by AWS for the tokens each review consumes, and GitHub Actions minutes in your repository.</p>
  </section>
</div>
"""
    return page(cfg, "../", "About", "An open source catalog of AI review agents for pull requests.", body, "about")


def contribute_page(cfg: dict) -> str:
    md = (ROOT / "CONTRIBUTING.md").read_text()
    body = f'<div class="wrap prose-page"><p class="eyebrow">Contribute</p>{markdown(md)}</div>'
    return page(cfg, "../", "Contribute an agent", "Add an agent to the registry.", body, "contribute")


# --------------------------------------------------------------------------
# Build
# --------------------------------------------------------------------------

def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def check_actions(cfg: dict, agents: list) -> None:
    """The actions in .github/actions/ run on copies of the catalog's prompt
    and tool files. Fail the build when a copy has drifted."""
    actions = ROOT / ".github" / "actions"
    pairs = []
    for a in agents:
        prefix = f"{cfg['repo']}/.github/actions/"
        if not a["action"].startswith(prefix):
            continue  # the action is published from another repository
        name = a["action"][len(prefix):].split("@")[0]
        if not (actions / name / "action.yml").is_file():
            die(f"agents/{a['id']}/agent.json: action '{a['action']}' has no .github/actions/{name}/action.yml")
        for f in ("prompt.md", "aws-allowed-tools.txt"):
            pairs.append((ROOT / "agents" / a["id"] / f, actions / name / f))
    for src in sorted((ROOT / "shared" / "prompt").glob("*.md")) + sorted((ROOT / "shared").glob("*-tools.txt")):
        pairs.append((src, actions / "_shared" / src.name))
    for src, copy in pairs:
        if src.is_file() != copy.is_file():
            die(f"{src.relative_to(ROOT)} and {copy.relative_to(ROOT)}: one exists without the other")
        if src.is_file() and src.read_text() != copy.read_text():
            die(f"{copy.relative_to(ROOT)} differs from {src.relative_to(ROOT)}; they must be identical")


def main() -> None:
    cfg = json.loads((ROOT / "registry.json").read_text())
    if os.environ.get("S3_BUCKET_NAME"):
        cfg["s3"]["bucket"] = os.environ["S3_BUCKET_NAME"].strip()
    agents = load_agents()
    check_actions(cfg, agents)
    shared = {p.name: p.read_text() for p in (ROOT / "shared" / "prompt").glob("*.md")}

    if DIST.exists():
        shutil.rmtree(DIST)
    shutil.copytree(ROOT / "site" / "assets", SITE / "assets")
    write(SITE / ".nojekyll", "")

    write(SITE / "index.html", index_page(cfg, agents))
    write(SITE / "prerequisites" / "index.html", setup_page(cfg, agents))
    write(SITE / "about" / "index.html", about_page(cfg, agents))
    write(SITE / "contribute" / "index.html", contribute_page(cfg))
    write(SITE / "404.html", page(cfg, "/" + cfg["repo"].split("/")[1] + "/", "Not found", "Page not found.",
                                  '<div class="wrap prose-page"><h1>Page not found</h1><p>That page does not exist. '
                                  'The agents are on the home page.</p></div>'))

    oidc = (ROOT / "shared" / "github-oidc-provider.yml").read_text()
    for base in (SITE, S3):
        write(base / "templates" / "github-oidc-provider.yml", oidc)

    index = []
    for a in agents:
        write(SITE / "agents" / a["id"] / "index.html", agent_page(cfg, a, shared))
        entry = {k: a[k] for k in ("id", "name", "category", "access", "summary", "trigger", "model", "action")}
        entry["workflow_url"] = s3_url(cfg, f"workflows/{a['workflow_file']}")
        for base in (SITE, S3):
            write(base / "workflows" / a["workflow_file"], a["workflow"])
            if a["has_role"]:
                write(base / "templates" / a["role_file"], a["role"])
        if a["has_role"]:
            entry["secret"] = a["secret"]
            entry["template_url"] = s3_url(cfg, f"templates/{a['role_file']}")
            entry["launch_url"] = launch_url(cfg, entry["template_url"], a["stack_name"])
        index.append(entry)
    write(SITE / "registry.json", json.dumps({"agents": index}, indent=2) + "\n")

    print(f"Built {len(agents)} agents -> {SITE.relative_to(ROOT)} and {S3.relative_to(ROOT)}")
    for a in agents:
        print(f"  {a['id']:<28} {a['access']}")


if __name__ == "__main__":
    main()
