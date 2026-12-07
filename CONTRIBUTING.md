# Contribute an agent

The registry is a static site generated from the files in this repository.
Adding an agent means adding one directory under `agents/` and opening a
pull request. When it merges to `main`, the pipeline rebuilds the site and
delivers the agent's CloudFormation template and workflow file to S3.

## What an agent is

An agent has one job. It runs Claude on Amazon Bedrock inside a GitHub
Actions job, reads the pull request, and posts findings. It never writes to
the repository or to AWS.

Every agent in the registry ships with:

- **Its own IAM role.** One CloudFormation template per agent, assumed through GitHub OIDC. No shared roles and no stored keys.
- **Least privilege.** The role can invoke Anthropic models on Bedrock, plus only the read APIs that agent needs. Code-only agents get Bedrock and nothing else.
- **A copy-and-paste workflow.** One workflow file that runs only this agent.
- **A documented prompt.** The system prompt, and what a user should know before changing it.

## Files for one agent

Create `agents/<id>/`, where `<id>` is lowercase letters, digits, and hyphens.

| File | Required | Purpose |
|---|---|---|
| `agent.json` | yes | Registry metadata: name, use case, when to run, access level, model, secret name. |
| `workflow.yml` | yes | Example GitHub Actions workflow that runs only this agent. |
| `prompt.md` | yes | The agent's system prompt, as the action uses it. |
| `role.yml` | when the agent uses AWS | CloudFormation template for the agent's OIDC role. |
| `aws-allowed-tools.txt` | when the agent calls the AWS CLI | One read-only Claude Code permission rule per line. |

The quickest start is to copy an existing agent: `agents/maintainability/`
for a code-only agent, or `agents/quota-preflight/` for one that reads an
AWS account.

## Steps

1. **Build the action.** Create `.github/actions/<id>/` by copying the closest existing action, then:
   - edit its `agent.json`: `title`, `description`, `icon`, `aws_cli` (`true` when the agent calls the AWS CLI), `role_template` (`agents/<id>/role.yml`), and `inputs`;
   - write `prompt.md`, and `aws-allowed-tools.txt` when `aws_cli` is `true`;
   - adjust `schema.json`, the report contract, if the agent's findings need different categories;
   - run `python3 scripts/generate_actions.py` to write `action.yml`. Never edit `action.yml` by hand: it comes from `scripts/action.template.yml`.

   `prompt.md` and `aws-allowed-tools.txt` also sit in `agents/<id>/`. The two copies must be identical; the build fails when they differ.
2. **Add the agent directory** with the files above.
3. **Pick the access level** in `agent.json`:
   - `account-read`: the agent makes read-only AWS CLI calls against an account.
   - `bedrock-only`: the role exists only to invoke Claude on Bedrock.
   - `none`: the agent needs no AWS role. Leave out `role.yml`; the site shows only the workflow.
4. **Write the role template.** Start from an existing `role.yml` so it keeps the parameter groups, the OIDC trust, the generated role name, the `bedrock-invoke-anthropic` policy, and the `deny-data-reads` policy. Change the agent name at the end of the role name, and grant only the read actions that match `aws-allowed-tools.txt`.
5. **Write the workflow.** Trigger on `pull_request`, never `pull_request_target`. Keep the fork guard, pin third-party actions to a commit SHA, and read the role ARN from the secret named in `agent.json`.
6. **Build and check locally.**
7. **Open a pull request.** CI builds the site, lints the templates, and checks that every `action.yml` is up to date.

## agent.json

```json
{
  "id": "iam-policy-review",
  "name": "IAM Policy Review",
  "category": "Security",
  "access": "bedrock-only",
  "summary": "One line for the registry table: the use case.",
  "description": "Two or three sentences for the details page.",
  "access_summary": "What the role can and cannot do.",
  "secret": "AWS_PR_AGENT_IAM_POLICY_ROLE_ARN",
  "stack_name": "github-pr-agent-iam-policy-review",
  "action": "grolston/agent-registry/.github/actions/iam-policy-review@v1",
  "trigger": "PRs that change IAM policies",
  "when_to_run": ["When and where the workflow should run."],
  "deploy_where": "Which AWS account the role belongs in.",
  "checks": ["What the agent looks for."],
  "does_not": ["What is out of scope."],
  "prompt_notes": ["What to know before changing the prompt."],
  "model": "us.anthropic.claude-opus-5-5",
  "model_reason": "Why this model fits the job."
}
```

Optional fields: `model_alt` (a lower-cost model ID), `extra_inputs` (action
inputs only this agent has), and `extra_params` (CloudFormation parameters
only this agent's role has). Text fields may contain inline HTML such as
`<code>`.

## Build and check locally

The build needs only Python 3.9 or later. No packages to install.

```bash
python3 scripts/build.py
```

```bash
python3 -m http.server --directory dist/site 8000
```

The build fails if an agent is missing a required field or file, if the
workflow does not reference the agent's secret, or if the role template
lacks a `RoleArn` output. If you have the linters installed:

```bash
cfn-lint agents/*/role.yml shared/github-oidc-provider.yml
```

```bash
actionlint agents/*/workflow.yml
```

## Rules for roles

- **Read-only.** No action that creates, changes, or deletes anything.
- **No data or secret values.** Keep the `deny-data-reads` policy from the existing templates.
- **Bedrock limited to Anthropic models**, through `BedrockModelIdPattern`.
- **Trust limited** to `pull_request` jobs or a named GitHub environment in the named organization and repository.
- **One role per agent.** Do not reuse another agent's role, even when the permissions match.
- **Generated role name.** The template names the role `gh-actions-<org>-<org id>-<repository>-<repository id>-<agent>`, so roles can be matched in CloudTrail. The role name is never a parameter.
- **Two parameter groups.** Required and Recommended Parameters, then Optional Advanced Parameters. Keep the labels as they are.

## Use an AI assistant

[AGENTS.md](https://github.com/grolston/agent-registry/blob/main/AGENTS.md)
describes this repository for coding assistants: the file layout, every
`agent.json` field, the rules above, and how to verify the result. Point
your assistant at the repository and ask for the agent you want, for
example:

```text
Read AGENTS.md, then add a registry agent called iam-policy-review that
reviews IAM policy changes in a pull request for wildcard actions and
privilege escalation. It reviews code only.
```

Review what it produces before you open the pull request, the role template
most of all.
