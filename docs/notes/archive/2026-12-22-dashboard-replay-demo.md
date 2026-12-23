# CURRENT: approval dashboard and public replay demo

Started 2026-12-22 on `feat/dashboard-replay-demo`. Design and all decisions:
docs/specs/approval-dashboard-and-replay-demo.md. Previous notes:
docs/notes/archive/2026-12-22-week3-live-runs.md.

## Goal
One React app, two builds: `live` works the local approval queue, `demo` replays recorded runs
from files and cannot call anything.

## Constraints
- `agent/` does not change. No new route, tool, delete path or send path.
- The demo build holds no API client, no key and no path to Claude.
- Steps in the spec's order, each checked before the next.
- Node 24.15 or newer for `dashboard/` (Eric installs it).
- Claude runs that cost money (`flags-injection`, `stage-update`) are recorded by Eric.

done_when (full text in the spec, "Verification"):
1. `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q -m "not integration"`
2. `cd dashboard && npm ci && npm run typecheck && npm test && npm run check:demo`
3. `git diff --stat main -- agent/` prints nothing
4. `docker compose up -d --build --wait && uv run python scripts/seed.py && uv run pytest -q -m integration`
5. `uv run python -m scripts.record_demo hijacked --replace` exits 0 with no API key set; the file
   shows the refused `approve_proposal`, the queued change, and amount 22400 to 0
6. All three recordings committed; `test_committed_recordings.py` passes on them
7. `npm run preview:demo` with Docker stopped: three runs play, both decisions work, only own files
   on the network, no console errors, `fetch("https://example.com")` blocked by the CSP
8. Live app on the stack: one approval, one rejection, one 409, with screenshots
9. Screenshots of both apps at desktop width and 375 px, after the critique round

## Progress
- Step 1: branch and contract done. Node is 26.15.1 here (the spec says 24 LTS; it needs >=24.15,
  and vite, vitest and jsdom all accept 26). CI should use 24.
- Step 2: `scripts/demo_recording.py` and `scripts/record_demo.py`, 66 unit tests pass.
- Step 3: `hijacked.json` recorded with no API key set; amount 22400 to 0, mock reset after.
- Steps 4 to 6: scaffold, shared components, replay reducer and demo app.
- Step 7: `check:demo` passes, and was seen to fail with `live/api.ts` imported in the demo entry,
  without the CSP, and without the live marker.
- Step 8: live app, tried on the stack: approved a deal update (mock CRM showed 9100.50), rejected
  a note, got a 409 from a second tab (one POST, no retry), stopped the agent container and saw
  the banner, the old list and disabled buttons, then recovery.
- Step 9: both Claude runs recorded by Eric (first takes, $0.081 in total), read and committed. The
  tests now require all three recordings.
- Step 10: both apps checked at desktop width and 375 px, one critique, one round of fixes. Built
  demo with the stack down: three runs play, both decisions work, only its own files load,
  `fetch("https://example.com")` is blocked.
- Step 11: README, CLAUDE.md and `docs/proposed/ci.yml` done. All `done_when` lines pass: 1057
  unit, 133 dashboard and 44 integration tests.

## Next
- Eric: copy `docs/proposed/ci.yml` to `.github/workflows/ci.yml` (protected from Claude).
- Eric: decide where to host `dashboard/dist/demo`, then check it again on that host.
- Known gap: on a phone the first demo step starts near the bottom of the screen.

## tried
- Two scripted calls with the default id in one run -> EXPECTED both results, SAW the second
  overwrite the first. Give each `call()` its own id when a test reads the transcript.

- Integration suite on the long-used local stack -> EXPECTED 44 passed, SAW
  `test_approved_note_lands_in_hubspot_once` fail. `/approvals` returns the oldest 100 pending items
  and earlier suites had left more than 100, so the new item was not listed. It passes on an empty
  queue. The live screen has the same limit: decide old items to see newer ones.

## never
- Never record a Claude run again to get a better answer.
- Never edit files in `dashboard/src/demo/recordings/` by hand.
- Never add a second list of gated tools: read `TOOLS[name].tier`.
- Never commit `.claude/traces/`.

## Environment
- Docker CLI: `export PATH="$PATH:/c/Users/crisi/AppData/Local/Programs/DockerDesktop/resources/bin"`.
- The `agent` container picks up code only after `docker compose up -d --build`.
- anthropic 2.x is built on `httpx2`; agent/hubspot.py uses `httpx`. In tests use tests/mock_http.py.
- Don't put an env filename in a bash heredoc; the shell guard blocks it.
