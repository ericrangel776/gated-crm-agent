# Going public: checklist

Prepared 2026-12-23. The repo is still private. Only Eric does the steps below.

## What was checked
- **Secret scan:** gitleaks v8.30.1 over every commit on all branches, up to `09b6b6d`. One finding, a fake:
  `tests/unit/test_week1_verifier_findings.py` line 18 (commit `f7ed3a8`) holds a made-up token, which the
  tests use to prove that tokens never reach error messages. So the scan exits 1, and that is expected.
- **Known placeholders:** `mock-local-token` and `local` in `docker-compose.yml`, `replace-me` in
  `.env.example`. None opens anything.
- **Files that hold secrets:** no `.env`, key, Terraform state or `.tfvars` file was ever committed.
- **Actions logs:** gitleaks found nothing in the logs of all 29 runs so far. The deploy logs do show the
  Cloudflare account ID (see below).
- **Pull request texts and comments:** a search for the Windows username, Gmail addresses, Windows paths and
  Anthropic keys found nothing.
- **Personal details in the current files:** the Windows username is removed. The demo address contains the
  GitHub name. `infra/cloudflare/README.md` holds the Worker's id, which is not a credential.

## Before switching
- [ ] Read the scan result above and its date. Scan again if there are newer commits:

  ```
  docker run --rm --network none -v "<full path to the repo>/.git:/scan/.git:ro" -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=* ghcr.io/gitleaks/gitleaks:v8.30.1 git /scan --log-opts="--all" --redact -v
  ```
- [ ] Decide about the Gmail address: most commits carry it as author. Either accept that, or rewrite
      history, which needs a force-push and breaks every commit link in results files and notes. For future
      commits, GitHub's noreply address avoids it.
- [ ] Old commits still contain the Windows username. Same choice.
- [ ] Decide about the Cloudflare account ID in the deploy logs. It grants no access without a token. To
      hide it, delete those runs' logs and store the ID as a secret, which GitHub masks, not as a variable.
- [ ] Skim pull request texts and Actions logs: they become public too.

## Switching, and after
- [ ] Switch visibility. Then open the README signed out: if the video does not play, upload it again
      (GitHub does not document what happens to files uploaded while the repo was private).
- [ ] Turn on secret scanning, push protection and a rule that protects `main`.
- [ ] Set the repo's website to the demo address, and add topics.
- [ ] Follow-up: a source link on the demo page.
