# Spec: host the replay demo on Cloudflare

Finishes step 1 of docs/ROADMAP.md. Replaces docs/specs/host-replay-demo.md (AWS, dropped after its
step 6). Branch: carry on with `feat/host-replay-demo`, which already has `check-live.mjs`.

## Goal
Give the replay demo a public link that stays up and cannot run up a bill. Terraform describes the
site. A merge to `main` publishes it from GitHub Actions with a token that is limited to this one site,
and `check:live` then checks the published copy from outside.

## Decisions (Eric, 2026-12-23)
| Question | Decision |
|---|---|
| Product | Workers static assets, not Pages. Its deploy token can be limited to one Worker. |
| Plan | Free, no payment card. If Cloudflare asks for a card, stop and tell Eric. |
| Address | The default `gated-crm-agent.<account subdomain>.workers.dev`. |
| When it publishes | On merge to `main` when the site changed, after the checks pass. Also a manual button. |
| Wrangler | New dependency, approved. Pinned with a lockfile in its own `deploy/` folder. |
| Terraform state | On Eric's PC, ignored by git. |
| The AWS Terraform | Keep it in `infra/aws/`, labelled "validated, never deployed". CI keeps validating it. |
| Who runs commands that reach Cloudflare | Eric. Claude writes code, reads plans, and checks the site from outside. |

## Assumptions (Claude's choices, for Eric to check in review)
| Choice | Why |
|---|---|
| Terraform owns the Worker, wrangler only uploads files | Same split as the AWS design. Both must state the same address settings, or they undo each other. |
| The deploy token expires after 1 year | An expired token only stops deploys. The site stays up. |
| Eric's Terraform token lasts 1 day and is then deleted | It can change every Worker in the account, and is needed only for an apply. |
| Preview addresses off | They are public by default, and the demo does not need them. |
| HTTP headers come from a `_headers` file in the build | That is how Workers static assets sets them. The page keeps its own CSP meta tag. |

## Out of scope
- Any AWS deployment, a custom domain, analytics, access logs, preview sites, a staging copy.
- Hosting the live build, `agent/`, any Worker script, or any other Cloudflare product.
- `terraform plan` or `apply` in CI.
- Making the repo public. Any change to what the demo shows, including the known phone gap.

## Facts checked on 2026-12-23
- Static file requests are free and unlimited on Workers. The Free plan fails at its limits and does not
  bill.
- An account token can have the scope "Specified Workers", with a level such as "Editor".
- Cloudflare has no official login with GitHub OIDC, so GitHub must store the token.
- An assets-only Worker answers an unknown path with 404. (Pages would answer 200 with `index.html`.)
- `workers_dev` defaults to true in wrangler when there are no routes, so a deploy can switch the site
  back on.
- workers.dev blocks some default script user agents (error 1010), and this cannot be turned off. Node's
  `fetch` was accepted on two public `pages.dev` sites, which have the same check.
- Current versions: wrangler 4.177.0 (needs Node 22.19+), Cloudflare provider 5.30.0.
- The repo is private on GitHub Free, and Eric is the only collaborator.

Not confirmed, so the steps test them:
- whether sign-up needs a card, and whether it accepts a GitHub login,
- whether an "Editor" token for one Worker covers the file upload and the address settings,
- whether wrangler can deploy onto a Worker that Terraform created empty,
- whether Terraform still says `No changes` after a wrangler deploy,
- whether `http://` redirects to `https://` on workers.dev.

## Design

```
merge to main -> job build:  npm ci, typecheck, test, check:demo -> artifact dist/demo
              -> job deploy: npm ci in deploy/ (no token) -> wrangler deploy (token) -> check-live
Terraform (Eric's PC) -> the Worker: name, address on or off, previews off
visitor -> Cloudflare -> static files + _headers
```

### What is weaker than the AWS design
The AWS role trusted only a run on `main`. A stored token has no such rule: anyone who can push a branch
could write a workflow that reads it. Today only Eric can push. The limits are the token's scope (this one
site), its expiry date, and that the token is given to one step only. **Before adding a collaborator,**
move the token into a GitHub environment limited to `main` (needs a paid plan or a public repo).

### Files
| File | Change |
|---|---|
| `infra/aws/bootstrap/`, `infra/aws/demo-site/` | Moved from `infra/` with `git mv`. No content change. |
| `infra/aws/README.md` | New. What it is, that it never ran, why, and a link to the dropped spec. |
| `infra/cloudflare/main.tf` | New. Terraform `>= 1.15`, provider `~> 5.30`, the Worker, variables and outputs. |
| `infra/cloudflare/terraform.tfvars.example` | New. Placeholder account id. |
| `infra/cloudflare/.terraform.lock.hcl` | New, committed, with Windows and Linux hashes. |
| `infra/cloudflare/README.md` | New. Setup, deploy, rollback, off switch, token renewal, lost state. |
| `deploy/package.json`, `deploy/package-lock.json` | New. `wrangler` 4.177.0, exact version, private package. |
| `deploy/wrangler.jsonc` | New. Below. |
| `dashboard/public-demo/_headers` | New. Below. |
| `dashboard/vite.config.ts` | `publicDir`: `public-demo` for the demo, `false` for live. |
| `dashboard/scripts/check-demo.mjs` | Also fail if `dist/demo/_headers` is missing, or if `dist/live` has one. |
| `dashboard/scripts/check-live.mjs` | Two changes, below. |
| `docs/proposed/deploy-demo.yml` | New. Eric copies it to `.github/workflows/`. |
| `docs/proposed/ci.yml` | Add an `infra` job. Eric copies it. |
| `.gitignore` | Add `.wrangler/` and `.dev.vars*`. |
| `README.md`, `docs/ROADMAP.md`, `CLAUDE.md` | The link, the hosting row, the new commands. |

`agent/` and `dashboard/src/` do not change.

### `infra/cloudflare/main.tf`
```hcl
variable "account_id" { # set in terraform.tfvars
  type = string
}

variable "site_enabled" { # the off switch
  type    = bool
  default = true
}

resource "cloudflare_worker" "demo" {
  account_id = var.account_id
  name       = "gated-crm-agent"

  subdomain = {
    enabled          = var.site_enabled
    previews_enabled = false
  }
}
```
Output: `worker_name`, and `site_url` from `cloudflare_worker.demo.subdomain.url`. The provider reads
`CLOUDFLARE_API_TOKEN` from Eric's terminal. The token never goes in a file.

### `deploy/wrangler.jsonc`
```jsonc
{
  "name": "gated-crm-agent",
  "compatibility_date": "2026-12-01",
  "workers_dev": true,    // must match site_enabled in infra/cloudflare
  "preview_urls": false,  // must match previews_enabled
  "send_metrics": false,
  "assets": {
    "directory": "../dashboard/dist/demo",
    "not_found_handling": "none"
  }
}
```
There is no `main`, so no code runs on Cloudflare. The account id comes from `CLOUDFLARE_ACCOUNT_ID`.

### `dashboard/public-demo/_headers`
```
/*
  Strict-Transport-Security: max-age=31536000
  X-Content-Type-Options: nosniff
  X-Frame-Options: SAMEORIGIN
  Referrer-Policy: strict-origin-when-cross-origin

/
  Cache-Control: no-cache

/assets/*
  Cache-Control: public, max-age=31536000, immutable
```
Never set `Cache-Control` under `/*`: Cloudflare joins values from several matching rules into one
contradictory header.

### `check-live.mjs`
1. With `[folder]`, skip `_headers` when comparing files, and check that `/_headers` is not served.
2. Check that an unknown path answers 404. If it answered 200 with the page, a missing script would look
   fine and could be cached for a year.

Everything else stays: CSP, four security headers, caching, file types, redirect, identical bytes, and
retries for 60 seconds.

### `docs/proposed/deploy-demo.yml`
Triggers: push to `main` touching `dashboard/**`, `deploy/**` or the workflow file, and
`workflow_dispatch`. Permissions: `contents: read`. Concurrency group `deploy-demo`,
`cancel-in-progress: false`.

- **`build`**: Node 24, `npm ci`, `typecheck`, `test`, `check:demo`, then upload `dashboard/dist/demo`.
  No Cloudflare secret.
- **`deploy`**: needs `build`, and runs only if
  `github.ref == 'refs/heads/main' && vars.DEMO_URL != ''`. Steps:
  1. check out the repo and set up Node 24,
  2. `npm ci` in `deploy/`, without the token,
  3. download the artifact to `dashboard/dist/demo`,
  4. `npx wrangler deploy` in `deploy/`. **Only this step gets the token.**
  5. `node dashboard/scripts/check-live.mjs "$DEMO_URL" dashboard/dist/demo`.

In GitHub: secret `CLOUDFLARE_API_TOKEN`; variables `CLOUDFLARE_ACCOUNT_ID` and `DEMO_URL`. An empty
`DEMO_URL` turns deploys off.

Actions, pinned by commit:
| Action | Commit |
|---|---|
| `actions/checkout` v7 | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| `actions/setup-node` v7 | `8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce` |
| `actions/upload-artifact` v7.0.2 | `cf430e030ddbb5b0abf93d22962f4752f3646cd9` |
| `actions/download-artifact` v8.0.2 | `9000827ccba6bdab643e8b6fd33ac0654aef8333` |
| `hashicorp/setup-terraform` v4.0.1 (in `ci`) | `dfe3c3f87815947d99a8997f908cb6525fc44e9e` |

### `infra` job in `docs/proposed/ci.yml`
Terraform 1.17.3, `terraform fmt -check -recursive infra`, then `init -backend=false -lockfile=readonly`
and `validate` in `infra/cloudflare`, `infra/aws/bootstrap` and `infra/aws/demo-site`. No credentials.

## Edge cases
| Case | Behavior |
|---|---|
| Sign-up asks for a card | Stop and tell Eric. Do not add one. |
| The one-Worker "Editor" token is refused | Try the next higher level for the same single Worker. If that fails too, stop and ask Eric before using any account-wide token. |
| wrangler refuses the empty Worker, or Terraform shows changes after a deploy | Fix it once by lining up the settings in both files. If it still happens, stop and report. |
| `http://` does not redirect | Report it. Browsers only use HTTPS for `.dev` names, so propose changing that one check and let Eric decide. **Decided 2026-12-23:** `check:live` skips it for `.dev` names only. |
| Tests or `check:demo` fail on `main` | `deploy` does not run. The old version stays up. |
| Upload fails | The old version stays up. Re-run the job. |
| `check-live` fails after the upload | The run is red but the new files are live. Roll back. |
| Rollback | Re-run the last good `deploy-demo` run, or revert the commit on `main`. |
| Two merges close together | Runs wait their turn. |
| The site must go down now | `gh workflow disable deploy-demo.yml`, then `terraform apply -var="site_enabled=false"`. Without the first command, the next deploy switches it back on. Quickest: turn off workers.dev in the dashboard. |
| Token expired or leaked | Expired: deploys fail and the site stays up. Leaked: delete it in Cloudflare first, then make a new one. |
| Terraform state lost | One `terraform import` of the Worker. The exact command goes in the README. |
| Workflow started from another branch | `deploy` is skipped by its condition. |

## Rules for the build session
- Claude never runs a command that reaches a Cloudflare account (`terraform plan`, `apply`, `destroy`,
  `import`; `wrangler login`, `deploy`, `delete`, `rollback`) and never sees a token or
  `terraform.tfvars`. Eric runs those in his own terminal and shares the output.
- Claude may run `terraform fmt`, `init -backend=false`, `validate`, `providers lock`,
  `wrangler deploy --dry-run` and `wrangler dev` (local only).
- Workflow files are protected. Claude writes `docs/proposed/`, and Eric copies.
- No paid plan and no card, at any point.

## Steps
Steps 1 to 5 need no account, so the design is tested locally before Eric signs up.

1. **Contract.** Archive `CURRENT.md`, write the new one. Move the AWS folders and write their README.
   Check: `terraform fmt -check -recursive infra`, and `validate` passes in both moved folders.
2. **Headers and checks.** Add `_headers`, the `publicDir` setting and the changes to both check scripts.
   Check: `check:demo` passes, and fails when `_headers` is removed from the demo or added to live.
3. **Deploy folder.** Write `deploy/`. Check: `npm ci && npx wrangler deploy --dry-run` lists only the
   demo files. See whether `npm ci --ignore-scripts` works too, and use it in CI if it does.
4. **Local test.** Run `npx wrangler dev` in `deploy/` and point `check:live` at it with the folder.
   Expected: headers, caching, 404 and file checks all pass, and only the `http://` redirect fails.
5. **Terraform.** Write `infra/cloudflare`, format, validate, and lock for `windows_amd64` and
   `linux_amd64`.
6. **Eric: account.** Sign up on the Free plan, turn on two-factor login, and choose the account subdomain.
   It is public in the address. Stop if a card is required.
7. **Eric: create the Worker.** Make a 1-day account token that can edit Workers. Enter it in the terminal
   with `Read-Host -AsSecureString`, so it stays out of the history. Run `terraform plan -out=site.tfplan`.
   Claude confirms it creates exactly 1 resource. Eric applies it, then deletes the token.
8. **Eric: deploy token.** Make an account token limited to the Worker `gated-crm-agent`, level "Editor",
   1-year expiry. Save it with `gh secret set CLOUDFLARE_API_TOKEN`, which asks for the value. Set the two
   variables with `gh variable set`.
9. **Workflows.** Claude writes both proposed files. Eric copies them. Open a pull request.
   Check: `ci` passes with the new `infra` job.
10. **First deploy.** Eric merges. Check: `deploy-demo` is green, including `check-live`.
11. **Try to break the limits.** With the deploy token in his terminal, Eric runs
    `npx wrangler deploy --name gated-crm-agent-probe`. Expected: refused, because the token covers one
    Worker. If it works, the token is too wide: delete the probe and the token, and stop.
12. **Drift.** Eric runs `terraform plan` with a new 1-day token. Expected: `No changes`.
13. **Look at it.** In a browser, desktop width and 375 px: three runs play, both decisions work, only the
    site's own files load, no console errors, and `fetch("https://example.com")` is blocked.
14. **Docs.** Second small pull request: the link in the README, `infra/cloudflare/README.md`, the ROADMAP
    hosting row, and the new commands in `CLAUDE.md`.

## Verification
`done_when`:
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

What this does not prove: that Cloudflare keeps its free terms, or that a leaked token would be noticed.

## Sources
- [Static assets billing](https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/),
  [headers](https://developers.cloudflare.com/workers/static-assets/headers/) and
  [unknown paths](https://developers.cloudflare.com/workers/static-assets/)
- [Account tokens and the one-Worker scope](https://developers.cloudflare.com/fundamentals/api/get-started/account-owned-tokens/)
- [workers.dev](https://developers.cloudflare.com/workers/configuration/routing/workers-dev/) and
  [version URLs](https://developers.cloudflare.com/workers/configuration/previews/)
- [Wrangler configuration](https://developers.cloudflare.com/workers/wrangler/configuration/) and
  [deploying from GitHub Actions](https://developers.cloudflare.com/workers/ci-cd/external-cicd/github-actions/)
- [Terraform `cloudflare_worker`](https://raw.githubusercontent.com/cloudflare/terraform-provider-cloudflare/main/docs/resources/worker.md)
- [Cloudflare OIDC request, still open](https://github.com/cloudflare/workers-sdk/discussions/11434)
- [Why Pages was not chosen: it recommends Workers for new sites](https://developers.cloudflare.com/pages/get-started/direct-upload/)
