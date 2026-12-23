# CURRENT: host the replay demo on Cloudflare

Started 2026-12-23 on `feat/host-replay-demo`. Design and all decisions:
docs/specs/host-replay-demo-cloudflare.md. Previous notes:
docs/notes/archive/2026-12-23-host-replay-demo-aws.md.

## Goal
A public link to the replay demo that stays up and cannot run up a bill. Terraform describes the site;
a merge to `main` publishes it with a token limited to this one Worker, then `check:live` checks it.

## Constraints
- Claude never runs a command that reaches a Cloudflare account (`terraform plan`, `apply`, `destroy`,
  `import`; `wrangler login`, `deploy`, `delete`, `rollback`) and never sees a token or
  `terraform.tfvars`. Eric runs those. `wrangler deploy --dry-run` and `wrangler dev` are fine.
- Workflow files are protected: Claude writes `docs/proposed/`, Eric copies.
- No paid plan and no payment card. If Cloudflare asks for one, stop and tell Eric.
- `agent/` and `dashboard/src/` do not change. The only new dependency is wrangler 4.177.0.
- Steps in the spec's order, each checked before the next.

done_when (full text in the spec, "Verification"):
1. `uv run ruff check . && uv run mypy && uv run pytest -q -m "not integration"`
2. `cd dashboard && npm ci && npm run typecheck && npm test && npm run check:demo`
3. `terraform fmt -check -recursive infra`, and in all three folders
   `terraform init -backend=false -lockfile=readonly && terraform validate`
4. `cd deploy && npm ci && npx wrangler deploy --dry-run` lists only the demo files
5. `check:live` against `wrangler dev` reports only the missing `http://` redirect
6. `git diff --stat main -- agent/ dashboard/src/` prints nothing
7. `git ls-files | grep -E 'tfstate|tfvars$|tfplan|\.terraform/|\.wrangler/|\.dev\.vars'` prints nothing
8. `gh run list --workflow deploy-demo.yml --limit 1` shows success on `main`
9. `cd dashboard && npm run check:live -- https://gated-crm-agent.<subdomain>.workers.dev` exits 0
10. The deploy in step 11 with another Worker name is refused
11. `terraform plan` (Eric) after the first deploy says `No changes`
12. Browser check in step 13, with screenshots at both widths

## Progress
- Step 1: contract written, AWS folders moved to `infra/aws/`.

## tried

## never
- Never set `Cache-Control` under `/*` in `_headers`: Cloudflare joins it with the more specific rule.
