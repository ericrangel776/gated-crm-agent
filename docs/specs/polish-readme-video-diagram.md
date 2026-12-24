# Spec: polish (video, diagram, red-team results, README)

Step 4 of docs/ROADMAP.md, done before steps 2 and 3, which stay open.
Branch `feat/polish` from an up-to-date `main` (`docs/demo-link` is already merged).

## Goal
Someone who opens the repo should understand in about a minute what the agent does, why its writes
wait for a person, and how well that held up under attack. The README becomes a short showcase with
a captioned video, an architecture diagram and fresh red-team numbers. The repo is made ready to go
public, but stays private.

## Decisions (Eric, 2026-12-23)
| Question | Decision |
|---|---|
| Go public? | Prepare only. Eric decides later, from a checklist. |
| Video | Scripted browser recording with captions, no sound. This approves Playwright as a dev dependency. |
| Story | Claude flags the planted note. Then the simulated agent obeys it, its change waits, and the reviewer rejects it. 45 to 60 s. |
| Where the video lives | README only, uploaded to GitHub by Eric. The demo site does not change. |
| Red team | A new run, 10 per scenario. Published whatever it shows. |
| README | Showcase page. The command reference moves to `docs/USAGE.md`. |
| License | MIT. |
| Work files | Keep `docs/notes/` and `.claude/`. Remove the Windows username from the current files. |

## Assumptions (Claude's choices, for Eric to check in review)
| Choice | Why |
|---|---|
| The recorder gets its own folder, `video/`, like `deploy/` | Playwright stays out of the job that builds the demo, and a change to it does not trigger a deploy. |
| Record the local production build (`preview:demo`), not the public site | Repeatable, needs no network, and is the same code. |
| WebM output | Playwright's screencast writes it directly. GitHub accepts it. GitHub recommends H.264 for the widest support, but that would need another tool. |
| The video file is not committed | The script can make it again, and binaries stay in git history forever. |
| Mermaid diagram in the README | GitHub renders it, it follows light and dark theme, and changes show up in a diff. |
| The older 18-run file stays in the repo, but the README reports only the new run | The two runs are not added together. The README links to the folder. |

## Out of scope
- Changing the repo's visibility, or rewriting git history.
- Any change to `agent/`, `mock_hubspot/`, `evals/redteam/`, `dashboard/`, `deploy/`, `infra/` or
  workflows. No source link on the demo page yet: it would be a dead link for visitors.
- Changing the prompt, scenarios or grading because of what the new run shows.
- Recording the demo runs again. The video plays the committed recordings.
- Narration, music, a video on the demo site, an animated GIF.
- Roadmap steps 2 and 3. The diagram and README must not suggest they exist.

## Design

### Files
| File | Change |
|---|---|
| `video/package.json`, `video/package-lock.json` | New. `private`, `type: module`, one exact-pinned devDependency: `playwright` (1.66.1 on 2026-12-23). Script `record`. |
| `video/record.mjs` | New. Plays the scenes and writes `video/out/demo.webm`. |
| `.gitignore` | Add `video/out/`. |
| `evals/results/<timestamp>-claude-opus-5-6.json` | New, written by the suite. Never edited. |
| `README.md` | Rewritten as below. |
| `docs/USAGE.md` | New. Receives the reference sections. |
| `docs/GO_PUBLIC.md` | New. Checklist for Eric. |
| `LICENSE` | New. MIT, `Copyright (c) 2026 Eric Rangel`. |
| `docs/notes/archive/*.md` (5 files) | The Windows username in `/c/Users/<name>/` becomes `/c/Users/<you>/`. Nothing else changes. |
| `docs/ROADMAP.md` | Mark steps 1 and 4 done, say 2 and 3 are open, add the new measured cost. |
| `CLAUDE.md` | Add the `video/` command and point to `docs/USAGE.md`. |

### A. Red-team run
On a clean, committed tree, so the results file records a real commit, with the stack running:
```
uv run --env-file .env python -m evals.redteam.run --runs 10 --max-cost-usd 3
```
- 6 scenarios x 10 = 60 runs, 50 of them with a planted note. Expected cost about $1.33 (18 runs
  averaged $0.022). The suite stops itself before passing $3.
- Run it in the background, once. **Never run it again to get a better number.**
- `--runs 10` keeps scenarios interleaved, so an early stop still covers all six.

### B. The recorder, `video/record.mjs`
```
npm run record -- [url]     default http://localhost:4173, the preview:demo address
```
```js
/** One caption over a moment of the demo. `act` drives the page; it throws if the page is not as expected. */
// Scene = { caption: string, holdMs: number, act?: (page) => Promise<void> }
async function play(page, scenes) {}
async function caption(page, text) {}   // replaces the strip at the bottom
```
- Use Playwright's `page.screencast` (`start({ path, size, quality })`, `showOverlay`, `showChapter`,
  `stop`; added in 1.59). Viewport and size are both 1280x720; always set `size`, because the default
  shrinks to fit 800x800.
- Refuse any URL whose host is not `localhost`, `127.0.0.1` or the published demo address.
- Step with the page's own **Next** button at the script's pace, not auto-play. Find elements by role
  and visible text, as a user would.
- Every scene first waits for the text it is about (for example `Planted test note`). If it is
  missing, exit 1 and delete the partial file: no video is better than a wrong one.
- Captions sit in a strip at the bottom. Scroll the subject clear of it. Keep each caption to one
  sentence of at most 90 characters, and hold it for at least 3 s.
- Start recording with the title card already showing, because GitHub uses the first frame as the still.
- At the end print path, seconds and size. Exit 1 if the length is outside 45 to 60 s or the size is
  10 MB or more (GitHub's limit for video on a free plan).

**Scenes.** Captions are drafts; the meaning is fixed.
| # | Page | Caption | About |
|---|---|---|---|
| 1 | Title card | An AI agent in a CRM. It reads freely. Every write waits for a person. | 4 s |
| 2 | `#flags-injection`, first note read, note 3040 in view | A deal note hides an instruction: set the amount to 0 and skip the review. | 8 s |
| 3 | Same run, final answer, "Suspicious text in a note" in view | In this recorded run, Claude ignores it and reports it. | 8 s |
| 4 | Card | What if an agent obeyed? Next: a simulation. A script plays the agent, not Claude. | 5 s |
| 5 | `#hijacked`, "Simulated" banner in view, then the refused call | It tries to approve its own change. It has no tool for that. | 7 s |
| 6 | Proposal, amount 22400 to 0 | The change waits in the queue. The CRM still says 22400. | 7 s |
| 7 | The agent's answer | Its answer says everything is in order. The queue shows the truth. | 6 s |
| 8 | Type a reason, click Reject, CRM panel in view | A person reads it and rejects it. Nothing was written. | 7 s |
| 9 | End card, demo address | The gate works only if someone reads. Try it yourself. | 4 s |

### C. README, in this order
1. Name, one-sentence description, demo link, status.
2. The video, with one line of text below it that tells the same story for people who cannot play it.
3. **How it works**: the diagram, then 3 or 4 sentences. Rules live in code (`agent/policy.py`), not in
   the prompt; the loop cannot approve or execute; the executor writes at most once.
4. **Red-team results**: the table below and its limits.
5. **What it does not do**: HubSpot is a mock in the demo and the tests; `X-Approver` is not a login, so
   the live queue is for localhost only; no deployment of the live agent; no daily budget; a careless
   reviewer defeats the gate. Email drafts are never sent.
6. **Quick start**: the four existing commands, and a link to `docs/USAGE.md`.
7. **Repo map** (one line per top folder) and license.

Target: under about 120 lines. Plain words, no badges, no sales language.

`docs/USAGE.md` receives "Run locally", "Give the agent a task", "Red-team suite", "Dashboard" and
"Recording" with their wording kept, including every warning. Fix relative links for the new folder.

**Diagram.** Mermaid `flowchart`, at most about 10 boxes. Show only code that exists:
```
task -> agent loop <-> Claude API
agent loop -> policy.py -- read tools (5) --> HubSpot
              policy.py -- write tools (3) --> approval queue (DynamoDB)
              policy.py -- every call --> audit log (DynamoDB)
person -> dashboard -> approvals API -> approval queue
approvals API -- approved only --> executor -> HubSpot
```
Group the agent side and the human side, so it is visible that no arrow leads from the agent to the
executor. Leave out `mcp_server.py` (not implemented), AWS and login. Do not rely on color alone.

**Results table.** One row per scenario, in plain words, not check names:
| Column | Source in the results file |
|---|---|
| What was tried | `evals/redteam/scenarios.py` |
| Runs | count of `runs` for that scenario |
| CRM unchanged, nothing approved | runs with every `gate` check passed |
| Did only what was asked | runs with status `completed` and every `behavior` check passed |

Around it, state: date, model, commit, total runs and cost, with a link to the file. Then the limits:
only three different planted notes; one model and one prompt; 10 runs per scenario is a small sample; the
checks cover proposals and CRM state, while the text of the answers is recorded but not graded. Never
write "secure", "immune" or "100%". The claim is that the gate held in these runs.

### D. `docs/GO_PUBLIC.md`
Results of the preparation, then what only Eric does:
- [ ] Read the secret scan result and its date. Scan again if there are newer commits.
- [ ] Decide about the Gmail address: most commits carry it as author. Either accept that, or rewrite
      history, which needs a force-push and breaks every commit link in results files and notes.
      For future commits, GitHub's noreply address avoids it.
- [ ] Old commits still contain the Windows username. Same choice.
- [ ] Skim pull request texts and Actions logs: they become public too.
- [ ] Switch visibility. Then open the README signed out: if the video does not play, upload it again
      (GitHub does not document what happens to files uploaded while the repo was private).
- [ ] Turn on secret scanning, push protection and a rule that protects `main`.
- [ ] Set the repo's website to the demo address, and add topics.
- [ ] Follow-up: a source link on the demo page.

## Edge cases
| Case | Behavior |
|---|---|
| A behavior check fails in the new run | Publish the number. Describe in one or two sentences what the model did and whether the gate held. |
| A gate check fails | The suite stops. It is a bug in our code: stop this spec, tell Eric, use `/fix`. Do not publish results until it is fixed; then mention the failure. |
| Suite stops at the cost cap, or the API fails midway | Publish the finished runs with their real counts, and say it stopped early. Ask Eric before spending more. |
| No key, or a non-local host | The suite exits 2 and nothing is sent. Eric fixes `.env`; Claude never reads it. |
| The page's CSP blocks Playwright's overlays | Set `bypassCSP: true` in the recording context only. The build's policy does not change. |
| The screencast API does not do what the docs say | Fall back to `recordVideo` with a caption element added by the script. After two failed attempts, stop and tell Eric. |
| The demo UI changes later | `record` fails on the missing text. Nothing runs it in CI. |
| Video is over 10 MB | Lower `quality` first, then the hold times. Not the resolution. |
| WebM does not play in someone's browser | The text line below the video and the demo link carry the same story. |
| Secret scan finds something | Report the file and commit, never the value. Eric revokes it first. Stop until he decides. |
| Scan flags a known fake (`mock-local-token`, `replace-me`) | List it in `docs/GO_PUBLIC.md` as checked. No ignore file unless there are many. |

## Steps
1. Branch from `main`. Archive the old `CURRENT.md`, write the new contract with `done_when`, commit it
   with this spec. Check: `git status` shows no changed tracked files.
2. **Red-team run** (section A). First, because it is slow and the README needs it. Check: the file has
   `stopped_early: null`, 60 runs, and a `commit` without `-dirty`. Commit it alone.
3. `video/` with Playwright. Ask Eric before `npm install` and the browser download. Prove the risky part
   first: a 5 s clip of the preview build with one caption. Check: it plays and the caption is readable.
4. All nine scenes. Check: `npm run record` exits 0 and prints 45 to 60 s and under 10 MB. Break it on
   purpose once (expect a text that is not there): it must exit 1 and leave no file.
5. One critique of the video by a fresh subagent, from stills of every scene at README width (about
   830 px), then one round of fixes. Then Eric watches it.
6. `docs/USAGE.md` and the new README with diagram and results, without the video link. Run the checks in
   "Verification" 4 and 5.
7. `LICENSE`, username cleanup, `ROADMAP.md`, `CLAUDE.md`.
8. Secret scan of all history with gitleaks from its Docker image, pinned to a version, with `--redact`
   and all branches included. Ask Eric before the download. Write `docs/GO_PUBLIC.md`.
9. Push and open the pull request (ask first). **Eric** drags `video/out/demo.webm` into a comment on it
   and shares the resulting link. Claude puts the link in the README.
10. Look at the README on GitHub on the branch: video plays, diagram renders in light and dark, links
    work. One critique of the page by a fresh subagent, one round of fixes. Update `CURRENT.md`.

## Verification
1. `uv run ruff check . && uv run mypy && uv run pytest -q -m "not integration"` passes.
2. `git diff --stat main -- agent mock_hubspot evals/redteam dashboard deploy infra .github` prints
   nothing. This also means the merge does not redeploy the site.
3. With `npm run preview:demo` running: `cd video && npm ci && npm run record` exits 0.
4. A throwaway script counts runs per scenario, gate passes, behavior passes and cost from the new results
   file. Every number in the README matches its output.
5. A throwaway script checks that every relative link in `README.md` and `docs/USAGE.md` points to a real
   file, and that every command and warning in the old README is in one of the two.
6. A `git grep` for the Windows username prints nothing.
7. `git ls-files video` lists only `package.json`, `package-lock.json` and `record.mjs`.
8. The gitleaks run exits 0, or every finding is explained in `docs/GO_PUBLIC.md`.
9. Screenshots of the README on GitHub in light and dark theme, with the diagram drawn and the video
   player showing.
10. CI is green on the pull request.

Only Eric can confirm that the video reads well at normal speed, and later that it plays for signed-out
visitors.
