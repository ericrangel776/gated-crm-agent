# CURRENT: polish (video, diagram, red-team results, README)

Started 2026-12-23 on `feat/polish`. Design and all decisions:
docs/specs/polish-readme-video-diagram.md. Previous notes:
docs/notes/archive/2026-12-23-host-replay-demo-cloudflare.md.

## Goal
Someone who opens the repo understands in about a minute what the agent does, why its writes wait for a
person, and how well that held up under attack. The repo is ready to go public, but stays private.

## Constraints
- No change to `agent/`, `mock_hubspot/`, `evals/redteam/`, `dashboard/`, `deploy/`, `infra/` or `.github/`.
- One red-team run, 10 per scenario, cap $3. Published whatever it shows, never repeated for a better number.
- A failed gate check stops this work: tell Eric, use `/fix`.
- Ask Eric before `npm install playwright`, the browser download, the gitleaks image, and the push.
- No secrets or personal details in the files. Never print a value that a scan finds.
- Steps in the spec's order, each checked before the next.

done_when (full text in the spec, "Verification"):
1. `uv run ruff check . && uv run mypy && uv run pytest -q -m "not integration"`
2. `git diff --stat main -- agent mock_hubspot evals/redteam dashboard deploy infra .github` prints nothing
3. With `npm run preview:demo` running: `cd video && npm ci && npm run record` exits 0
4. Every number in the README matches a count from the new results file
5. Every relative link in `README.md` and `docs/USAGE.md` works, and no old command or warning is lost
6. A `git grep` for the Windows username prints nothing (stricter than the first draft of the spec)
7. `git ls-files video` lists only `package.json`, `package-lock.json` and `record.mjs`
8. gitleaks over all history exits 0, or every finding is explained in `docs/GO_PUBLIC.md`
9. Screenshots of the README on GitHub in light and dark, with the diagram and the video player
10. CI is green on the pull request

## Progress
- Step 1: contract written.

## tried

## never
- Never run the red-team suite again to get a better number.
