# AWS version of the demo hosting (validated, never deployed)

Terraform for hosting the replay demo on S3 and CloudFront. **Nothing here was ever applied.** It passes
`terraform validate`, which checks the code against the provider's schema, not against a real account.
CI keeps validating it.

- `bootstrap/`: the bucket that would hold the Terraform state.
- `demo-site/`: the private bucket, CloudFront, a firewall, the deploy role for GitHub Actions and a budget.

Why it stopped: the account is a type that, according to AWS's docs, cannot use CloudFront's $0 plan. The
design and the reasons are in
[docs/specs/host-replay-demo.md](../../docs/specs/host-replay-demo.md). The comments in these files name the
old folders, `infra/bootstrap` and `infra/demo-site`.

The site is hosted on Cloudflare instead: see
[docs/specs/host-replay-demo-cloudflare.md](../../docs/specs/host-replay-demo-cloudflare.md).
