# AGENTS.md

Guidance for AI coding assistants working in this repository. Humans:
see [CONTRIBUTING.md](CONTRIBUTING.md) for the same process in prose.

## What this repository is

A static site, the **Agent Registry**, that catalogs single-purpose AI
review agents for GitHub pull requests. Each agent runs Claude on Amazon
Bedrock inside a GitHub Actions job and reaches AWS only through its own
OIDC IAM role.

This repository holds the catalog, not the actions. The action code lives in
`grolston/github-actions-agents`. Here, each agent is a directory of
metadata, a CloudFormation role template, an example workflow, and its
prompt. `scripts/build.py` turns those into the site.

## Layout

```
agents/<id>/
  agent.json              registry metadata (required)
  workflow.yml            example workflow that runs only this agent (required)
  prompt.md               the agent's system prompt (required)
  role.yml                CloudFormation template for its OIDC role (unless access is "none")
  aws-allowed-tools.txt   read-only AWS CLI rules (only when access is "account-read")
shared/
  github-oidc-provider.yml  once-per-account OIDC provider template
  prompt/                   prompt sections every agent shares
  *-tools.txt               tool allow and deny lists every agent shares
registry.json             site config: S3 location, shared inputs, trust parameters
scripts/build.py          validator and site generator (Python 3.9+, standard library only)
site/assets/              style.css, app.js, favicon.svg
CONTRIBUTING.md           rendered as the site's Contribute page
                          (Prerequisites and About pages are written in scripts/build.py)
.github/workflows/        ci.yml (pull requests), deploy.yml (main -> S3 and GitHub Pages)
dist/                     build output, git-ignored; never edit or commit
```

## Commands

```bash
python3 scripts/build.py                               # validate every agent and build dist/
python3 -m http.server --directory dist/site 8000      # preview at http://localhost:8000
cfn-lint agents/*/role.yml shared/github-oidc-provider.yml   # if installed
actionlint agents/*/workflow.yml                       # if installed
```

Run the build after every change. It is the test suite: it exits non-zero
with a message naming the file and field at fault.

## Task: add an agent

1. Choose an `<id>`: lowercase letters, digits, hyphens. It names the
   directory, the default stack name (`github-pr-agent-<id>`), and the workflow file
   (`pr-agent-<id>.yml`).
2. Decide the access level. This drives everything else:
   - `account-read`: makes read-only AWS CLI calls against an account.
     Needs `role.yml` with a read policy and `aws-allowed-tools.txt`.
   - `bedrock-only`: reviews code only. Needs `role.yml` that grants
     Bedrock and nothing else. No `aws-allowed-tools.txt`.
   - `none`: needs no AWS role at all (for example, an agent that calls a
     model through another provider). No `role.yml`; the site shows only the
     workflow and says no role is required.
3. Copy the closest existing agent as a starting point:
   `agents/maintainability/` (bedrock-only) or `agents/quota-preflight/`
   (account-read).
4. Write the five files as specified below.
5. Run `python3 scripts/build.py` and fix every error.
6. Open `dist/site/agents/<id>/index.html` and check the page reads well.

Do not edit `scripts/build.py`, `site/assets/`, or `registry.json` to add
an agent. A new agent is data only.

## agent.json fields

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | Must equal the directory name. |
| `name` | yes | Display name, title case. |
| `category` | yes | One of `Infrastructure`, `Code quality`, `Security`, or a new short label. |
| `access` | yes | `account-read`, `bedrock-only`, or `none`. |
| `summary` | yes | One sentence, the use case, shown in the registry table. Start with a verb. Under 90 characters. |
| `description` | yes | Two or three sentences for the details page. |
| `access_summary` | yes | What the role can and cannot do, in plain words. |
| `action` | yes | The `uses:` reference, e.g. `grolston/github-actions-agents/.github/actions/<id>@v1`. Must appear in `workflow.yml`. |
| `trigger` | yes | Short phrase for the table's "Run on" column, e.g. `Every pull request`. |
| `when_to_run` | yes | List: when and where the workflow should run. |
| `checks` | yes | List: what the agent looks for. |
| `does_not` | yes | List: what is out of scope. Plain text. |
| `prompt_notes` | yes | List: what a user should know before changing the prompt or its inputs. |
| `model` | yes | Recommended Bedrock model or inference profile ID. Default `us.anthropic.claude-opus-5-5`. |
| `model_reason` | yes | One sentence: why that model fits this job. |
| `secret` | with a role | Secret that holds the role ARN: `AWS_PR_AGENT_<NAME>_ROLE_ARN`. Must appear in `workflow.yml`. |
| `stack_name` | with a role | `github-pr-agent-<id>`. |
| `deploy_where` | with a role | Which AWS account the role belongs in. |
| `model_alt` | no | A lower-cost model ID, offered as an option. |
| `extra_inputs` | no | List of `{name, default, description}` for action inputs only this agent has. |
| `extra_params` | no | List of `{name, description}` for CloudFormation parameters only this role has. Each must exist in `role.yml`, and each gets an optional field in the page's CloudShell command builder. |

`when_to_run`, `checks`, and `prompt_notes` may use inline HTML such as
`<code>`. Other fields are escaped.

## role.yml rules

Start from an existing `role.yml`; never write one from scratch. Keep,
unchanged:

- Every parameter, its description, and the `AssumeRolePolicyDocument`
  that uses them.
- The two parameter groups in `Metadata`, with these exact labels:
  **Required and Recommended Parameters** (organization name and ID,
  repository name and ID, trust mode, environment name, and any parameter
  that scopes this agent's access) and **Optional Advanced Parameters**
  (everything else). A new parameter goes in one of the two groups and gets
  a `ParameterLabels` entry.
- The `RoleName` block. The role name is generated, never a parameter:
  `gh-actions-<org>[-<org id>]-<repository>[-<repository id>]-<agent>`.
  The IDs appear only when set, and a `*` in the repository name becomes a
  hyphen. The build rejects a template with a `RoleName` parameter.
- The `bedrock-invoke-anthropic` policy.
- The `deny-data-reads` policy.
- The `RoleArn` and `RoleName` outputs. Update the secret name in the
  `RoleArn` description.

Change only: the description, the agent name at the end of the `RoleName`
string and in the naming comment, the `pr-agent-role` tag value, and the
read policy.

The agent name in the role is a short, fixed, lowercase word chosen in the
template (`quota`, `prereq`, `plan`, `maintain`, `conventions`,
`workflow`). Keep a new one under 12 characters and unique across agents:
IAM limits role names to 64 characters, and the organization and
repository names share that budget.

The read policy (`<id>-read`), for `account-read` agents only:

- Read-only actions: `Describe*`, `Get*`, `List*` style calls, named
  individually. No wildcards in action names.
- Nothing that returns secret values, decrypted data, or data contents.
- One statement per purpose, each with a `Sid` in PascalCase. The site
  lists these statements on the agent's page.
- Every action maps to a rule in `aws-allowed-tools.txt`, and the reverse.
- Scope `Resource` when the service supports it; add a parameter for the
  scope (see `StackNamePattern` in `agents/deployment-plan-analysis/role.yml`).

A `bedrock-only` role has no read policy. The build rejects one that does.

## workflow.yml rules

- Trigger on `pull_request`. Never `pull_request_target`; the build rejects it.
- Keep the fork guard: `github.event.pull_request.head.repo.full_name == github.repository`.
- Top-level `permissions: contents: read`; on the job, `contents: read`,
  `id-token: write`, `pull-requests: write`.
- Pin third-party actions to a full commit SHA with the version in a
  comment. Copy the pinned `actions/checkout` line from an existing workflow.
- `persist-credentials: false` on checkout.
- Read the role ARN from `${{ secrets.<secret> }}`, matching `agent.json`.
- Open with a comment block: what the agent is, where to copy the file, and
  which secrets it needs.
- Run only this agent. One workflow file per agent.

## prompt.md rules

Follow the shape of the existing prompts: `# Agent: <Name>`, then `## Role`
(one job, and what it explicitly does not do), the method or what to look
for, `## Severity` (critical, important, suggestion), finding categories,
and `## Report`. The prompt may use `{{CONTEXT_DIR}}`, `{{TARGET_REGION}}`,
`{{TARGET_ENVIRONMENT}}`, `{{REPO}}`, `{{PR_NUMBER}}`, `{{AGENT}}`,
`{{ORG_RULES_VERSION}}`, and `{{COST_THRESHOLD_USD}}`.

Keep the copy here identical to the prompt the action uses. If the action
lives in `grolston/github-actions-agents`, the prompt there is the source.

## Conventions

- One job per agent. If a description needs "and also", it is two agents.
- Never weaken a role, a trust condition, or a workflow guard to make
  something work. Say what is blocked instead.
- Never invent AWS actions, CLI commands, model IDs, or action SHAs. Copy
  them from existing files or look them up.
- Site copy is plain and specific: sentence case, no marketing language.
- Python in `scripts/` stays standard-library only and compatible with 3.9.
- Do not commit `dist/`.

## Deployment

Merging to `main` runs `.github/workflows/deploy.yml`: it lints and builds,
copies `dist/s3/` to `s3://<S3_BUCKET_NAME>/<prefix>/` using the
`S3_DELIVERY_ROLE_ARN` role through OIDC, then publishes `dist/site/` to
GitHub Pages. The "Deploy to AWS" buttons open the templates from that S3
location, so the bucket and prefix in `registry.json` must match where the
pipeline writes.
