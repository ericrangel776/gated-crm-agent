# Roadmap

Written 2026-12-22, after week 3. This sets direction only: each step gets its own spec in
`docs/specs/` before any code.

## Goal
Show the project publicly without letting a visitor spend API credit, and run the real agent
only where one logged-in owner can start it.

| | Public demo | Private live version |
|---|---|---|
| Who uses it | Anyone with the link | The owner, after login |
| What it does | Replays recorded runs; approve and reject are simulated in the browser | Runs the real agent |
| Claude calls | None | Capped per run and per day |
| Data | The made-up CRM fixtures | Mock CRM or a HubSpot test account, never real customers |
| Hosting | Static site on Cloudflare Workers: https://gated-crm-agent.ericrangel776.workers.dev | AWS Lambda and DynamoDB, set up with Terraform |

## Steps
Steps 1, 2 and 4 are done (2026-12-23). Step 3 is open, and nothing in the repo does it yet.

1. **Dashboard and public demo (done).** The approval screen, plus recorded runs to replay. One
   recording shows an injected note, the agent flagging it, and the approval gate. The loop does
   not save a run's steps today, so recording is part of this step.
2. **Spending controls (done).** A daily budget that refuses new runs once it is spent, a dollar cap per
   run, and an off switch. Design: docs/specs/spending-controls.md.
3. **Private deployment (open).** Real login in place of the unauthenticated `X-Approver` header, the
   API key in AWS secret storage, and a billing alert. An alert only warns, so step 2 comes first.
4. **Polish (done).** A short video, an architecture diagram and the red-team results in the README.

The project can stop after step 1 and still be complete enough to show.

## Rules for every step
- The public demo contains no API key and no code path to Claude.
- Nothing that can start a paid run goes online before steps 2 and 3 are done.
- `agent/api.py` is not exposed while approvals are unauthenticated.

## Not planned
- A public "try it live" box: anyone could use up the budget.
- Automatic runs from HubSpot events: more cost and risk, and the demo does not need them.
- Multiple customers or billing.

## Measured cost
18 live red-team runs on `claude-opus-5-6` averaged $0.022 each and peaked at $0.034
(evals/results/20261223T011613Z-claude-opus-5-6.json). A second suite of 60 runs averaged $0.025 and
peaked at $0.051, $1.53 in total (evals/results/20261223T235814Z-claude-opus-5-6.json). AWS cost is
not measured or estimated yet: check current pricing when writing the step 3 spec.
