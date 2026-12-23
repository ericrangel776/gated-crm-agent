# Hosting the replay demo on Cloudflare

Live at https://gated-crm-agent.ericrangel776.workers.dev, on the Free plan with no payment card.

- **Terraform (this folder)** owns the Worker's name and address. It runs by hand, from one PC.
- **`deploy/`** holds the wrangler config that uploads the files. GitHub Actions runs it.
- No code runs on Cloudflare: it serves `dashboard/dist/demo` and applies its `_headers` file.

`site_enabled` here and `workers_dev` in `deploy/wrangler.jsonc` must agree, and so must
`previews_enabled` and `preview_urls`. Otherwise each tool undoes the other.

Commands are for PowerShell, from the repo root. Keep the quotes around `"-out=..."` and `"-var=..."`.

## Set up
1. Create a Cloudflare account, turn on two-factor login and choose the workers.dev subdomain.
2. Copy `terraform.tfvars.example` to `terraform.tfvars` and fill in the account id.
3. Create an account token that can edit Workers and expires in 1 day. Then:

   ```powershell
   $env:CLOUDFLARE_API_TOKEN = [System.Net.NetworkCredential]::new('', (Read-Host -AsSecureString 'Token')).Password
   terraform -chdir=infra/cloudflare init
   terraform -chdir=infra/cloudflare plan "-out=site.tfplan"
   terraform -chdir=infra/cloudflare apply site.tfplan
   Remove-Item Env:CLOUDFLARE_API_TOKEN
   ```

   Delete the token in Cloudflare afterwards.
4. Create the deploy token: only the Worker `gated-crm-agent`, level Editor, 1 year. Then:

   ```powershell
   gh secret set CLOUDFLARE_API_TOKEN
   gh variable set CLOUDFLARE_ACCOUNT_ID --body "<account id>"
   gh variable set DEMO_URL --body "https://gated-crm-agent.<subdomain>.workers.dev"
   ```

## Deploy
A merge to `main` that touches `dashboard/`, `deploy/` or the workflow runs `deploy-demo`. To start it by
hand: `gh workflow run deploy-demo.yml`. An empty `DEMO_URL` turns deploys off.

If the last step, `check-live`, is red, the new files are already live. Look at the site, then fix or roll
back.

## Roll back
Re-run the last good `deploy-demo` run on GitHub, or revert the commit on `main`.

## Take the site down
Stop deploys first, or the next one switches the address back on. The second command needs a token, as in
"Set up".

```powershell
gh workflow disable deploy-demo.yml
terraform -chdir=infra/cloudflare apply "-var=site_enabled=false"
```

Quickest: turn off the workers.dev address in the Cloudflare dashboard.

## Tokens
- **Expired:** deploys fail and the site stays up. Create a new one and run `gh secret set` again.
- **Leaked:** delete it in Cloudflare first, then create a new one.
- GitHub stores the deploy token, and anyone who can push a branch could write a workflow that reads it.
  Before adding a collaborator, move it into a GitHub environment limited to `main`.

## Lost Terraform state
The state is only on the PC that ran the apply. To get it back (not tried yet):

```powershell
terraform -chdir=infra/cloudflare import cloudflare_worker.demo "<account id>/<worker id>"
```

The worker id at creation was `f230d3f0480b4b2fa61262fc82c8954c`.

## Known gaps
- `http://` is served without a redirect to `https://`. Browsers only use HTTPS for `.dev` addresses,
  so `check:live` does not ask for a redirect there. On a custom domain it does.
- A 404 under `/assets/` is sent with the one-year cache header, because the `_headers` rule covers it.
