# CURRENT: host the replay demo on S3 and CloudFront

Started 2026-12-23 on `feat/host-replay-demo`. Design and all decisions:
docs/specs/host-replay-demo.md. Previous notes:
docs/notes/archive/2026-12-22-dashboard-replay-demo.md.

## Goal
A public link to the replay demo that costs nothing at demo traffic and cannot run up a bill.
Terraform describes the hosting; a merge to `main` publishes with short-lived OIDC credentials.

## Constraints
- Claude never runs a command that reaches AWS (`terraform plan`, `apply`, `destroy`, `init` with
  the backend, any `aws` call) and never reads `~/.aws` or `terraform.tfvars`. Eric runs those.
- Workflow files are protected: Claude writes `docs/proposed/`, Eric copies.
- Nothing deploys before `plan_status` is `ACTIVE`. If AWS refuses the `FREE` plan, destroy and stop.
- `agent/` and `dashboard/src/` do not change. No new dependency.
- CI can only upload the site files, and only from `main`.
- Steps in the spec's order, each checked before the next.

done_when (full text in the spec, "Verification"):
1. `uv run ruff check . && uv run mypy && uv run pytest -q -m "not integration"`
2. `cd dashboard && npm ci && npm run typecheck && npm test && npm run check:demo`
3. `terraform fmt -check -recursive infra`, and in both folders
   `terraform init -backend=false -lockfile=readonly && terraform validate`
4. `git diff --stat main -- agent/ dashboard/src/` prints nothing
5. `git ls-files | grep -E 'tfstate|tfvars$|tfplan|\.terraform/'` prints nothing
6. `terraform output` (Eric) shows `plan_status = "ACTIVE"`
7. `terraform plan` (Eric) after the first deploy says `No changes`
8. `gh run list --workflow deploy-demo.yml --limit 1` shows success on `main`
9. `cd dashboard && npm run check:live -- https://<id>.cloudfront.net` exits 0
10. `https://<bucket>.s3.us-east-1.amazonaws.com/index.html` returns 403
11. The branch run in step 10 fails at the credentials step with a not-authorized error
12. Browser check in step 11, with screenshots at both widths

## Progress
- Steps 1 and 2 (Eric): Terraform 1.17.3 and the AWS CLI are installed. Account, MFA and
  `aws login` not confirmed yet.
- Step 3: contract and `.gitignore` done.

## tried

## never
- Never add a fallback to pay-as-you-go.
- Never use `StringLike` in the deploy role's trust policy.
