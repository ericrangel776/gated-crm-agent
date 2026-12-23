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
- Step 4: `csp.mjs` and `check-live.mjs`. `check:demo` passes. `check:live` fails against the preview
  (no headers, no redirect), passes on a simulated CloudFront, and caught 7 planted faults there.
- Step 5: `infra/bootstrap` written and valid. Not applied.
- Step 6: `infra/demo-site` written, formatted, valid, providers locked for Windows and Linux.
  Nothing has reached AWS yet, so the bucket, plan and role are untested.

## Next
- **AWS is dropped for now, everything else stays (Eric, 2026-12-23).** Steps 7 to 13 of the AWS spec
  will not run. Nothing was applied. `infra/` stays as written and validated, never deployed.
- **The new spec is docs/specs/host-replay-demo-cloudflare.md.** It chose Workers, not Pages, and
  overrides the proposals below. Eric reviews it, then a fresh session implements it.

### Input for the Cloudflare spec (from its docs, 2026-12-23; proposals, not decisions)
- Static requests are free and unlimited on Pages and on Workers static assets.
- Proposal: Pages, because `cloudflare_pages_project` needs only an account id, a name and a branch, so
  Terraform owns the project and CI only uploads. Cloudflare recommends Workers for new static sites,
  but calls the matching Terraform resources beta. Pages is not announced as deprecated.
- Keep: separate build and deploy jobs, `main` only, pinned actions, `check:live` after each deploy.
- Headers come from a `_headers` file in the build.
- Weaker than AWS: no official OIDC login, so GitHub must store an API token. The narrowest documented
  permission is Pages Edit for the account, which can also delete projects. Give it an expiry date.
- `wrangler` runs in the job that holds the token, and is a new tool: ask Eric, and pin it.
- Preview deployments are public by default.
- Not confirmed: card at sign-up, GitHub sign-up, HSTS and the https redirect on `*.pages.dev`,
  a quick way to go offline, where the Terraform state should live.

## tried
- An AWS account made with GitHub sign-in -> EXPECTED it could run this design, SAW in AWS's docs
  (not tested) that Free Tier accounts cannot use the $0 CloudFront plan, that the Paid plan's
  policy leaves out `pricingplanmanager`, and that WAF with CloudFront is not available there.
  "Advanced features" may lift this, but the upgrade and the activation are both permanent.
  https://docs.aws.amazon.com/accounts/latest/reference/scps-and-rcps-for-projects.md
- `terraform providers schema` in `infra/demo-site` -> EXPECTED a schema, SAW "Backend initialization
  required". It needs the real backend; `validate` does not.

## never
- Never add a fallback to pay-as-you-go.
- Never use `StringLike` in the deploy role's trust policy.
