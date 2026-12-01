# Agent Registry

A static site that catalogs single-purpose AI review agents for GitHub pull
requests. Find an agent, deploy its least-privilege IAM role with one click,
and copy its workflow.

**Site:** https://grolston.github.io/agent-registry/

Each agent runs Claude on Amazon Bedrock inside a GitHub Actions job and
reaches AWS only through its own OIDC role. The actions themselves live in
[grolston/github-actions-agents](https://github.com/grolston/github-actions-agents);
this repository is the catalog.

## Agents

| Agent | Use case | AWS access |
|---|---|---|
| Quota Preflight | Catch AWS service quota limits before a deployment hits them. | Account, read-only |
| Prerequisite Validator | Confirm the parameters, secrets, IDs, and exports a change relies on exist. | Account, read-only |
| Deployment Plan Analysis | Explain a change set or Terraform plan and flag risky changes. | Account, read-only |
| Maintainability | Flag changes that make code harder to understand, change, or debug. | Bedrock only |
| Conventions | Enforce the conventions written in `AGENTS.md` and org rules. | Bedrock only |
| Workflow Security | Review GitHub Actions changes for unpinned actions, injection, and unsafe triggers. | Bedrock only |

## Prerequisite

Every agent role trusts the IAM identity provider
`oidc-provider/token.actions.githubusercontent.com`. It must exist in the AWS
account before you deploy an agent's template. The site's
[Prerequisites](https://grolston.github.io/agent-registry/prerequisites/)
page has a one-click template for it.

## Role naming

Each template names its role from the parameters, so the roles follow one
convention you can match in CloudTrail:

```
gh-actions-<org>[-<org id>]-<repository>[-<repository id>]-<agent>
```

The IDs appear only when set. `<agent>` is fixed in each template: `quota`,
`prereq`, `plan`, `maintain`, `conventions`, or `workflow`. IAM limits role
names to 64 characters.

## How it is built

```
agents/<id>/     agent.json, role.yml, workflow.yml, prompt.md
shared/          OIDC provider template, shared prompt sections, tool lists
registry.json    site config: S3 location, shared inputs
scripts/build.py validator and generator (Python 3.9+, no dependencies)
site/assets/     CSS and JavaScript
```

Build and preview:

```bash
python3 scripts/build.py
```

```bash
python3 -m http.server --directory dist/site 8000
```

The build validates every agent, then writes `dist/site/` (the site) and
`dist/s3/` (CloudFormation templates and workflow files).

## Deployment

On every push to `main`, [deploy.yml](.github/workflows/deploy.yml):

1. Lints the CloudFormation templates and builds the site.
2. Assumes `S3_DELIVERY_ROLE_ARN` through OIDC and copies `dist/s3/` to
   `s3://<S3_BUCKET_NAME>/agent-registry/`.
3. Publishes `dist/site/` to GitHub Pages.

One-time setup:

- Repository secrets `S3_DELIVERY_ROLE_ARN` and `S3_BUCKET_NAME`.
- **Settings → Pages → Source: GitHub Actions.**
- The delivery role's trust policy must allow this repository's `main`
  branch (`repo:grolston/agent-registry:ref:refs/heads/main`), and the role
  needs `s3:PutObject` on `agent-registry/*` in the bucket.
- The objects under `agent-registry/` must be readable by the people who
  deploy. The "Deploy to AWS" buttons hand CloudFormation an S3 URL, and
  CloudFormation fetches it as the signed-in user, so a public registry
  needs public read (`s3:GetObject`) on that prefix.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Working with an AI assistant? Point
it at [AGENTS.md](AGENTS.md).
