# Spec: host the replay demo on S3 and CloudFront

**Status: dropped on 2026-12-23, after step 6. Nothing was created in AWS.** Eric's account is the
newer project type (GitHub sign-in), and he does not want a second one. See docs/notes/archive/2026-12-23-host-replay-demo-aws.md.

Finishes step 1 of docs/ROADMAP.md. Builds on docs/specs/approval-dashboard-and-replay-demo.md.
Branch `feat/host-replay-demo` from `main`.

## Goal
Give the replay demo a public link that stays up, costs nothing at demo traffic and cannot run up a
bill. Terraform describes the hosting. A merge to `main` publishes the site from GitHub Actions
with short-lived OIDC credentials, so no AWS key is stored anywhere.

## Decisions (Eric, 2026-12-23)
| Question | Decision |
|---|---|
| AWS account | None yet. Eric creates one (step 1). |
| Address | The default `*.cloudfront.net` address. |
| What CI may do in AWS | Upload the site files only. CI never runs a Terraform command that reaches AWS. |
| When it publishes | On merge to `main` when `dashboard/` changed, after the checks pass. Also a manual button. |
| Cost guard | CloudFront's $0 flat-rate plan (`FREE`): 1M requests and 100 GB a month, no overage charges. |
| If AWS refuses that plan | Stay offline and tell Eric. No automatic fallback to pay-as-you-go. |
| Terraform state | A private, versioned S3 bucket, made once by a bootstrap config. |
| Who runs `terraform apply` | Eric. Claude writes code, explains plans, and checks the site from outside. |

## Assumptions (Claude's choices, for Eric to check in review)
| Choice | Why |
|---|---|
| Sign up on the **paid** account plan (Eric answered "not sure") | AWS refuses flat-rate plans for accounts "using AWS Free Tier", and the free account plan ends after 6 months or when its credits run out. |
| Sign in with an IAM user with MFA and `aws login`, no access keys | IAM Identity Center would create an AWS Organization, and joining one ends the sign-up credits at once. |
| A $1 budget with emails, on top of the plan | The plan covers the site. The budget catches anything else, such as a WAF left outside the plan (about $5 a month or more). |
| AWS managed cache and header policies only | The `FREE` tier does not include custom ones. |
| No cache clearing, and no CloudFront permission for CI | `index.html` is sent with `no-cache`, which the managed cache policy holds for 1 second. Asset names contain a content hash. |
| Old asset files are never deleted | A page opened just before a deploy keeps working, and CI needs no delete permission. Each version adds about 260 KB. |
| Build and upload are separate jobs | npm packages never run in a job that can get AWS credentials. |
| Everything is in `us-east-1` | CloudFront's WAF and the pricing plan API require it, and one region is simpler. |

## Out of scope
- Custom domain, certificate, DNS, analytics, access logs.
- Hosting the live build, `agent/`, Lambda, DynamoDB, secrets or login (roadmap step 3).
- `terraform plan` or `apply` in CI, preview sites for pull requests, a staging copy.
- Making the repo public. Any change to what the demo shows, including the known phone gap.
- Paid CloudFront tiers and automatic shutoff.

## Facts checked on 2026-12-23
- Terraform 1.17.3 and AWS CLI 2.44.7 are on winget. Neither is installed on this PC.
- AWS provider 6.75.0 has `aws_pricingplanmanager_subscription` (added in 6.69.0). For CloudFront it
  needs exactly one distribution and one WAF web ACL. Destroying a `FREE` one takes effect at once.
- **The OIDC subject has a new format.** This repo was created after 2026-07-15, so GitHub puts IDs in
  it. Read from the GitHub API:
  `repo:ericrangel776@152134719/gated-crm-agent@1506025041:ref:refs/heads/main`.
  Most tutorials show `repo:owner/name:...`, which will not match here.
- The repo is private on GitHub Free, so GitHub environments and branch protection are not available.
  The limit to `main` therefore lives in the AWS trust policy.

Not confirmed, so the steps test them: whether a new paid account with sign-up credits may use the
plan, whether `FREE` accepts the managed `CachingOptimized` policy and a rate limit rule, and
whether Terraform reads an `aws login` session directly.

## Design

```
merge to main -> job build:  npm ci, typecheck, test, check:demo -> artifact dist/demo
              -> job deploy: OIDC token -> AWS role (main only) -> s3 cp -> check-live
visitor -> CloudFront (WAF, HTTPS, headers) -> origin access control -> private S3 bucket
```

### Files
| File | Change |
|---|---|
| `infra/bootstrap/main.tf` | New. The state bucket. Run once, with local state. |
| `infra/demo-site/versions.tf` | New. Terraform `>= 1.15`, provider `~> 6.75`, `us-east-1`, S3 backend. |
| `infra/demo-site/variables.tf` | New. Inputs below. |
| `infra/demo-site/site.tf` | New. Bucket, distribution, web ACL, plan. |
| `infra/demo-site/deploy_role.tf` | New. OIDC provider and the CI role. |
| `infra/demo-site/budget.tf` | New. $1 budget. |
| `infra/demo-site/outputs.tf` | New. `site_url`, `bucket_name`, `deploy_role_arn`, `plan_status`. |
| `infra/demo-site/terraform.tfvars.example` | New. Placeholder values. |
| `infra/*/.terraform.lock.hcl` | New, committed, with Windows and Linux hashes. |
| `infra/README.md` | New. Setup, deploy, rollback, off switch, teardown. |
| `dashboard/scripts/check-live.mjs` | New. Checks a published copy. |
| `dashboard/package.json` | Add the `check:live` script. No new dependency. |
| `docs/proposed/deploy-demo.yml` | New. Eric copies it to `.github/workflows/`. |
| `docs/proposed/ci.yml` | Add an `infra` job. Eric copies it. |
| `.gitignore` | `infra/**/.terraform/`, `*.tfvars`, `*.tfplan`. Today only `infra/.terraform/` is ignored. |
| `README.md`, `docs/ROADMAP.md`, `CLAUDE.md` | The link, the hosting row, the new commands. |

`agent/` and `dashboard/src/` do not change.

### `infra/bootstrap`
One bucket, `gated-crm-agent-tfstate-<account id>`: versioning on, all public access blocked,
`prevent_destroy = true`. Its own state file stays on Eric's PC and is ignored by git. If that file is
lost, one `terraform import` of the bucket restores it.

### `infra/demo-site`
**Backend.** `backend "s3"` with `key = "demo-site/terraform.tfstate"` and `use_lockfile = true`. The
bucket name is passed at init with `-backend-config="bucket=..."`, because a backend block cannot use
variables.

**Variables.**
```hcl
variable "alert_email" { # set in terraform.tfvars, never committed
  type = string
}

variable "site_enabled" { # the off switch
  type    = bool
  default = true
}

variable "github_subject" {
  type    = string
  default = "repo:ericrangel776@152134719/gated-crm-agent@1506025041:ref:refs/heads/main"
}
```

**`site.tf`.**
- `aws_s3_bucket` `gated-crm-agent-demo-<account id>`, `force_destroy = true` (the files can always be
  rebuilt), all public access blocked. No S3 website hosting.
- Bucket policy: only `cloudfront.amazonaws.com` may `s3:GetObject`, and only when `AWS:SourceArn` is
  this distribution.
- `aws_cloudfront_origin_access_control`: S3, `sigv4`, always sign.
- `aws_wafv2_web_acl`, scope `CLOUDFRONT`: allow by default, plus one rule that blocks an IP over 1000
  requests in 5 minutes.
- `aws_cloudfront_distribution`: `enabled = var.site_enabled`, `default_root_object = "index.html"`,
  `web_acl_id`, redirect to HTTPS, `GET` and `HEAD` only, compression on, the default certificate. The
  policies come from data sources by name: `Managed-CachingOptimized` and
  `Managed-SecurityHeadersPolicy`.
- `aws_pricingplanmanager_subscription`: `CloudFront`, `FREE`, with the distribution and web ACL ARNs.

The managed header policy adds HSTS, `nosniff`, `X-Frame-Options: SAMEORIGIN` and `Referrer-Policy`.
The page's own CSP meta tag still blocks its network calls.

**`deploy_role.tf`.** An `aws_iam_openid_connect_provider` for
`https://token.actions.githubusercontent.com` with audience `sts.amazonaws.com`, and one role:
- Trust: `sts:AssumeRoleWithWebIdentity`, with `StringEquals` (never `StringLike`) on both `aud` and
  `sub = var.github_subject`.
- Permission: `s3:PutObject` on `<bucket>/index.html` and `<bucket>/assets/*`. Nothing else: no list,
  read, delete, CloudFront or IAM.
- Longest session: 1 hour.

**`budget.tf`.** $1 a month, emails `alert_email` at 50% and 100% of actual cost, with
`include_credit = false` so sign-up credits do not hide a charge.

### `docs/proposed/deploy-demo.yml`
Triggers: push to `main` touching `dashboard/**` or the workflow file, and `workflow_dispatch`.
Workflow permissions: `contents: read`. Concurrency group `deploy-demo`, `cancel-in-progress: false`.

- **`build`**: `npm ci`, `typecheck`, `test`, `check:demo`, then upload `dashboard/dist/demo`.
- **`deploy`**: needs `build`, adds `id-token: write`, and runs only if
  `github.ref == 'refs/heads/main' && vars.DEMO_DEPLOY_ROLE_ARN != ''`. It does not run `npm ci`. It
  checks out the repo (for `check-live.mjs`), downloads the artifact, gets the role, then:
  1. copies `assets/` with `public,max-age=31536000,immutable`,
  2. copies `index.html` last with `no-cache`, so it never points at files that are not there yet,
  3. runs `check-live.mjs "$DEMO_URL" <artifact folder>`.

It uses `aws s3 cp`, not `sync`: `sync` needs list permission.

GitHub repository **variables** (not secrets; none is sensitive): `DEMO_DEPLOY_ROLE_ARN`,
`DEMO_BUCKET`, `DEMO_URL`. An empty `DEMO_DEPLOY_ROLE_ARN` keeps the site offline until the plan is
active.

Actions in `deploy` are pinned by commit, because that job can get AWS credentials:
| Action | Commit |
|---|---|
| `actions/checkout` v7 | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| `actions/download-artifact` v8.0.2 | `9000827ccba6bdab643e8b6fd33ac0654aef8333` |
| `aws-actions/configure-aws-credentials` v6.3.3 | `789683517d297d8e6dae7a179e3ab5483a61a739` |

`build` uses `actions/upload-artifact` v7.0.2 (`cf430e030ddbb5b0abf93d22962f4752f3646cd9`).

### `infra` job in `docs/proposed/ci.yml`
`hashicorp/setup-terraform` v4.0.1 with Terraform 1.17.3, then `terraform fmt -check -recursive infra`,
and `init -backend=false -lockfile=readonly` plus `validate` in both folders. No AWS credentials.

### `dashboard/scripts/check-live.mjs`
`node scripts/check-live.mjs <url> [folder]`, using Node's built-in `fetch`. Prints each problem and
exits 1 if there is any. It checks that:
- `/` is 200 HTML and contains the expected CSP meta tag,
- the four security headers above are present,
- `index.html` is `no-cache`, and every asset it names is 200, `immutable` and has the right type,
- `http://` redirects to `https://`,
- with `[folder]`: every served file is byte-for-byte the local one. It retries for up to 60 seconds,
  because a new version can take a moment to appear.

Move the CSP list and the code that reads the tag from `check-demo.mjs` to `dashboard/scripts/csp.mjs`,
so both scripts use one copy.

## Edge cases
| Case | Behavior |
|---|---|
| AWS refuses the plan for this account | Eric runs `terraform destroy` right away, since the web ACL costs money outside a plan. Leave the GitHub variables empty, report the exact error, stop. |
| AWS refuses the plan because of a setting | Remove the rate limit rule, or change the cache policy to one it accepts, and apply again. At most 2 tries, then treat it as refused. |
| Traffic passes the plan's allowance | No charge. AWS emails Eric and may slow delivery if it continues for months. |
| The site must go down now | `terraform apply -var="site_enabled=false"`. Takes a few minutes. |
| Tests or `check:demo` fail on `main` | `deploy` does not run. The old version stays up. |
| Upload fails halfway | `index.html` goes last, so visitors keep the old version. Re-run the job. |
| `check-live` fails after the upload | The run is red but the new files are live. Roll back. |
| Rollback | Re-run the last good `deploy-demo` run, or revert the commit on `main`. |
| Two merges close together | Runs wait their turn, so an older version cannot land last. |
| Workflow started from another branch | `deploy` is skipped. If someone removes that condition, AWS still refuses the role. |
| Unknown path such as `/foo` | S3's plain 403. The demo is one page with no routes. |
| Direct S3 address | 403. Only CloudFront can read the bucket. |
| Repo renamed or moved | The subject changes and deploys fail with `AssumeRoleWithWebIdentity`. Read the new prefix with `gh api repos/{owner}/{repo}/actions/oidc/customization/sub` and update `github_subject`. |
| `terraform apply` run twice at once | The state lock stops the second. |

## Rules for the build session
- Claude never runs a command that reaches AWS (`terraform plan`, `apply`, `destroy`, `init` with the
  backend, or any `aws` call) and never reads `~/.aws` or `terraform.tfvars`. Eric runs those in his own
  terminal and shares the output.
- Claude may run `terraform fmt`, `init -backend=false`, `validate` and `providers lock`.
- Workflow files are protected. Claude writes `docs/proposed/`, and Eric copies.
- Nothing deploys before `plan_status` is `ACTIVE`.

## Steps
1. **Eric: AWS account.** Sign up on the paid plan. Turn on MFA for root. As root, allow IAM access to
   billing. Create an IAM user with console access, MFA and `AdministratorAccess`, and no access keys.
   Stop using root.
2. **Eric: tools.** `winget install Hashicorp.Terraform` and `winget install Amazon.AWSCLI`. Open a new
   terminal and run `aws login --profile gated-crm-admin` with region `us-east-1`.
   Check: `aws sts get-caller-identity --profile gated-crm-admin` shows the IAM user, not root.
3. **Contract.** On `feat/host-replay-demo` (it already exists), archive the old `CURRENT.md`, write the new one, and update
   `.gitignore`. Check: `git check-ignore infra/demo-site/terraform.tfvars infra/demo-site/.terraform/x`
   prints both paths.
4. **Live check script.** Write `csp.mjs` and `check-live.mjs`. Check: `check:demo` still passes, and
   `check-live` fails with clear messages against `npm run preview:demo`, which has no such headers.
5. **Bootstrap.** Claude writes and validates it. Eric applies it with `AWS_PROFILE` set in his
   terminal. If Terraform cannot read the `aws login` session, add a second profile that uses
   `credential_process = aws configure export-credentials --profile gated-crm-admin --format process`.
   Check: the bucket exists with versioning on.
6. **Site config.** Claude writes `infra/demo-site`, formats and validates it, and locks the providers
   for `windows_amd64` and `linux_amd64`.
7. **Eric: plan, then apply.** Run `terraform plan -out=demo.tfplan`. Claude reads the output and
   confirms that it only creates resources, that no bucket is public, and that the trust policy names the
   exact subject. Eric applies that file. Check: `plan_status` is `ACTIVE`. If it is refused, follow the
   edge case and stop.
8. **Workflows.** Claude writes both proposed files. Eric copies them and sets the three variables. Open
   a pull request. Check: `ci` passes with the new `infra` job.
9. **First deploy.** Eric merges. Check: `deploy-demo` is green, including `check-live`.
10. **Try to break the limits.** Eric pushes a throwaway branch whose workflow has no `if` on `deploy`
    and starts it from there. Expected: AWS refuses the role. Then delete the branch.
11. **Look at it.** In a browser, desktop width and 375 px: three runs play, both decisions work, only
    the site's own files load, no console errors, and `fetch("https://example.com")` is blocked.
12. **Docs.** Second small pull request: the link in the README, `infra/README.md`, the ROADMAP hosting
    row and AWS cost note, and the new commands in `CLAUDE.md`.
13. **Eric: a few days later.** Confirm the budget email address and that Billing shows about $0.

## Verification
`done_when`:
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
10. The bucket's direct address, `https://<bucket>.s3.us-east-1.amazonaws.com/index.html`, returns 403
11. The branch run in step 10 fails at the credentials step with a not-authorized error
12. Browser check in step 11, with screenshots at both widths

What this does not prove: how the site behaves past the plan's allowance, that the budget email arrives
(it only sends when money is spent), or that AWS keeps the `FREE` tier's terms.

## Sources
- [Immutable OIDC subjects](https://github.blog/changelog/2026-04-23-immutable-subject-claims-for-github-actions-oidc-tokens)
- [CloudFront flat-rate plans](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html)
  and [plan eligibility](https://docs.aws.amazon.com/PricingPlanManager/latest/UserGuide/plans.html)
- [Terraform plan resource](https://github.com/hashicorp/terraform-provider-aws/blob/v6.75.0/website/docs/r/pricingplanmanager_subscription.html.markdown)
- [Managed header policies](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-managed-response-headers-policies.html)
- [AWS account plans](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html)
  and [`aws login`](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html)
- [GitHub environments by plan](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)
