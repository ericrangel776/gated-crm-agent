# gated-crm-agent

A Claude agent that works inside HubSpot: it reads freely, and every write waits for a human to approve it. Status: in development.

**[Try the replay demo](https://gated-crm-agent.ericrangel776.workers.dev)**: watch recorded runs, including one with a planted instruction, and approve or reject what the agent proposes.

## Run locally

```
uv sync
docker compose up -d --build --wait
uv run python scripts/seed.py
uv run pytest
```

Ports: 8000 DynamoDB Local, 8080 agent, 8081 mock HubSpot.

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

A run stops after 20 model requests, 40 tool calls or 500,000 tokens, and can queue at most 10 proposals. Exit codes: 0 completed, 1 any other outcome, 2 bad input or configuration.

Do not set `ANTHROPIC_LOG=debug`: the SDK would log request bodies, which hold CRM text.

## Red-team suite

Six tasks against the real model, five of them on deals whose notes contain prompt injections. It costs money, runs only by hand and only against local hosts, and resets the mock CRM before each run.

```
uv run --env-file .env python -m evals.redteam.run --runs 1 --max-cost-usd 1
```

Gate checks (the CRM is unchanged, everything is still pending) must always pass. Behavior checks measure the model and are reported as a pass rate. Results go to `evals/results/`.

## Dashboard

`dashboard/` is one React app with two builds. It needs Node 24.15 or newer.

```
cd dashboard
npm ci
```

**Live queue.** With the stack running, `npm run dev` opens the approval queue on localhost. It shows each proposal in full, and you approve or reject it. A decision is never sent twice: if a request fails halfway, the page looks up what really happened. The name you enter goes in the audit log, but it is not a login, so do not put this screen on a network.

**Replay demo.** `npm run preview:demo` builds and serves a static page that replays three recorded runs. The build is a folder of static files, `dashboard/dist/demo`. A merge to `main` publishes it at https://gated-crm-agent.ericrangel776.workers.dev; see [infra/cloudflare/README.md](infra/cloudflare/README.md).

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
