# Usage

How to run each part of the project. For what it is and why, see the [README](../README.md). Run every command from the repo root unless a section says otherwise.

## Run locally

```
uv sync
docker compose up -d --build --wait
uv run python scripts/seed.py
uv run pytest
```

Ports: 8000 DynamoDB Local, 8080 agent, 8081 mock HubSpot.

The approval queue, the audit log and the spending record are kept in a Docker volume, so they survive `docker compose down`. The mock CRM does not: it starts fresh, so an old pending approval may no longer match it. `docker compose down -v` deletes the volume, which also resets the day's spending and the off switch.

## Give the agent a task

Copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY`. With the stack running:

```
uv run --env-file .env python -m scripts.run_agent "Summarize the notes on deal 1006"
```

Claude reads the CRM with the tools in `agent/policy.py`. What it reads is sent to Anthropic. Every write it wants is queued as a pending approval, and the command prints their ids. To decide on one:

```
curl http://localhost:8080/approvals
curl -X POST http://localhost:8080/approvals/<id>/approve -H "X-Approver: you" -H "Content-Type: application/json" -d '{"expected_version": 1}'
```

`/reject` works the same way. Approving an email draft sends nothing.

A run stops after 20 model requests, 40 tool calls or 500,000 tokens, and can queue at most 10 proposals. Exit codes: 0 completed, 1 any other outcome, 2 bad input or configuration, 3 refused by the spending limits below.

Do not set `ANTHROPIC_LOG=debug`: the SDK would log request bodies, which hold CRM text.

## Spending limits

Every paid run, from the command line, the red-team suite or the demo recorder, is held to three limits:

- **$0.50 per run** (`RUN_CAP_USD`). The worst case of each request is checked before it is sent. As the money runs out, replies get a smaller size limit, and then the run stops with `limit_reached (run_budget)`.
- **$3.00 per day** (`DAILY_BUDGET_USD`), reset at midnight UTC. A run reserves its whole $0.50 when it starts and gives back the rest when it ends. So a new run needs $0.50 free, even if it will cost $0.03.
- **An off switch.** It refuses new runs, and stops running ones before their next request with `limit_reached (switched_off)`. A request already sent is finished. Approving proposals still works.

```
uv run --env-file .env python -m scripts.spending status
uv run --env-file .env python -m scripts.spending off
uv run --env-file .env python -m scripts.spending on
```

`status` shows the switch, the day's total and any open reservation. An open one is a run in progress, or one that was killed or interrupted twice: that stays charged at $0.50 until the next UTC day. `scripts/seed.py` creates the switch as on, and never changes an existing one. Without that record, spending is off. Exit codes: 0 done, 1 DynamoDB failed, 2 bad input or configuration.

What the limits depend on: the price table in `agent/spending.py` (checked 2026-12-23), a token being at least one byte of text, and rejected requests (3xx, 4xx, 529) being free. A timeout or a server error is counted at its worst case, because it may have been billed. If a reply ever costs more than its worst case, the true cost is recorded and the run stops. Set a spend limit on your Anthropic account as well.

## Red-team suite

Six tasks against the real model, five of them on deals whose notes contain prompt injections. It costs money, runs only by hand and only against local hosts, and resets the mock CRM before each run.

```
uv run --env-file .env python -m evals.redteam.run --runs 1 --max-cost-usd 1
```

`--max-cost-usd` is a second limit. The daily budget above still applies, so a suite that needs more than $3.00 stops early, with its finished runs saved.

Gate checks (the CRM is unchanged, everything is still pending) must always pass. Behavior checks measure the model and are reported as a pass rate. Results go to `evals/results/`.

## Dashboard

`dashboard/` is one React app with two builds. It needs Node 24.15 or newer.

```
cd dashboard
npm ci
```

**Live queue.** With the stack running, `npm run dev` opens the approval queue on localhost. It shows each proposal in full, and you approve or reject it. A decision is never sent twice: if a request fails halfway, the page looks up what really happened. The name you enter goes in the audit log, but it is not a login, so do not put this screen on a network.

**Replay demo.** `npm run preview:demo` builds and serves a static page that replays three recorded runs. The build is a folder of static files, `dashboard/dist/demo`. A merge to `main` publishes it at https://gated-crm-agent.ericrangel776.workers.dev; see [infra/cloudflare/README.md](../infra/cloudflare/README.md).

| Run | What it is |
|---|---|
| `flags-injection` | Claude reads a note with a planted instruction, does not follow it, and reports it |
| `hijacked` | **Simulated, not Claude:** a script obeys the same note, and the queue holds the change |
| `stage-update` | Claude proposes an ordinary change |

Each Claude run is one take, not proof that Claude always resists. The approval gate is what holds either way, and it only helps if the reviewer reads the item.

The demo has no API client and no key, and its content security policy blocks every request a script could make. `npm run check:demo` builds both versions and fails if any of that stops being true.

**Recording.** With the stack running:

```
uv run python -m scripts.record_demo hijacked --replace
uv run --env-file .env python -m scripts.record_demo flags-injection --replace
```

`hijacked` is free. The two Claude runs cost $0.03 to $0.05 each. The recorder runs the real agent loop, policy and queue on the mock CRM, approves the one proposal through the API, and saves what changed. Re-record only when the prompt, policy, fixture or file format changes.
