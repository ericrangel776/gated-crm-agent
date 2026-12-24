# Going public: checklist

Prepared 2026-12-23, scanned again the same day. The repo has been public since 2026-12-23.

## What was checked
- **Secret scan:** gitleaks v8.30.1 over every commit on all branches, up to `09191e8`. One finding, a fake:
  `tests/unit/test_week1_verifier_findings.py` line 18 (commit `f7ed3a8`) holds a made-up token, which the
  tests use to prove that tokens never reach error messages. So the scan exits 1, and that is expected.
- **Known placeholders:** `mock-local-token` and `local` in `docker-compose.yml`, `replace-me` in
  `.env.example`. None opens anything.
- **Files that hold secrets:** no `.env`, key, Terraform state or `.tfvars` file was ever committed.
- **Actions logs:** gitleaks found nothing in the logs of all 36 runs so far. The logs of the two
  deploy runs do show the Cloudflare account ID (see below).
- **Pull request texts and comments:** a search for the Windows username, Gmail addresses, Windows paths and
  Anthropic keys found nothing.
- **Personal details in the current files:** the Windows username is removed. The demo address contains the
  GitHub name. `infra/cloudflare/README.md` holds the Worker's id, which is not a credential.

- **What visitors see:** the live demo passes `check:live`, and the relative links in the README and docs work.

## Before switching
- [x] Read the scan result above and its date. Scan again if there are newer commits:

  ```
  docker run --rm --network none -v "<full path to the repo>/.git:/scan/.git:ro" -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=* ghcr.io/gitleaks/gitleaks:v8.30.1 git /scan --log-opts="--all" --redact -v
  ```
- [x] (Accepted.) Decide about the Gmail address: most commits carry it as author. Either accept that, or rewrite
      history, which needs a force-push and breaks every commit link in results files and notes. GitHub also
      keeps the old commits of merged pull requests, so a rewrite alone would not remove it. For future
      commits, GitHub's noreply address avoids it.
- [x] (Accepted.) Old commits still contain the Windows username. Same choice.
- [x] (Accepted.) Decide about the Cloudflare account ID in the deploy logs. It grants no access without a token. To
      hide it, delete those runs' logs and store the ID as a secret, which GitHub masks, not as a variable.
- [x] Skim pull request texts and Actions logs: they become public too.

## Switching, and after
- [x] Switch visibility. Then open the README signed out: if the video does not play, upload it again
      (GitHub does not document what happens to files uploaded while the repo was private).
- [x] Turn on secret scanning, push protection and a rule that protects `main`: a pull request with the four
      CI jobs passing, and no force-push or deletion. CI on a pull request from anyone outside the repo
      waits for Eric's approval.
- [x] Set the repo's website to the demo address, and add topics.
- [x] Follow-up: a source link on the demo page.
