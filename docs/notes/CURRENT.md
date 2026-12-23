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
- Step 1: contract written, AWS folders moved to `infra/aws/`, both still valid.
- Step 2: `_headers`, `publicDir` and both check scripts. `check:demo` was seen to fail with `_headers`
  missing from the demo and with it added to live.
- Step 3: `deploy/` with wrangler 4.177.0. `npm ci --ignore-scripts` is enough (tried on Windows only).
- Step 4: `check:live` against `wrangler dev` reports only the `http://` redirect. Behind a faulty proxy
  it also caught an unknown path answering 200 and a served `_headers`.
- Step 5: `infra/cloudflare` formatted, valid, locked for Windows and Linux. Nothing reached Cloudflare.
- Steps 6 and 7 (Eric): Free plan, no card. The plan showed 1 to add, and the apply created 1 Worker.
- Step 8 (Eric): the token secret, `CLOUDFLARE_ACCOUNT_ID` and `DEMO_URL` are set. The address is
  https://gated-crm-agent.ericrangel776.workers.dev. The token's limits are untested until step 11.
- Step 9: both workflow files are copied and committed. The pinned commits match their tags.

## Next
- `ci` must pass on the pull request, then Eric merges (that publishes). Then steps 11 to 14.
  `infra/cloudflare/README.md` belongs to step 14.
- After the first deploy, look at the `Cache-Control` of a 404 under `/assets/` (see "tried").

## tried
- `wrangler deploy --dry-run` -> EXPECTED 4 files, SAW "Read 5 files": it counts the `assets` folder. The
  debug log lists the 4 demo files and says `_headers` is ignored as an asset.
- `send_metrics: false` in `wrangler.jsonc` -> EXPECTED no telemetry, SAW some events still posted in the
  debug log. `WRANGLER_SEND_METRICS=false` stops them all, so the workflow sets it.
- A missing file under `/assets/` on `wrangler dev` -> EXPECTED a plain 404, SAW a 404 with
  `Cache-Control: max-age=31536000, immutable`, because the `_headers` rule covers it. A browser that
  gets such a 404 during a deploy could keep it for a year. Not known yet if the real site does this.
- `terraform plan -out=site.tfplan` in PowerShell 5.1 -> EXPECTED a saved plan, SAW "Too many command line
  arguments": it splits an unquoted `-out=` value at the dot. `"-out=site.tfplan"` works.
- The first apply -> EXPECTED a `site_url` output, SAW none: the account had no workers.dev subdomain yet.
- The address before any upload -> SAW 404 (error 1042) on https and http, the same as for a Worker that
  does not exist. The `http://` redirect can only be judged after the first deploy.

## never
- Never set `Cache-Control` under `/*` in `_headers`: Cloudflare joins it with the more specific rule.
