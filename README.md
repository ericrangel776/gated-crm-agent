# gated-crm-agent

A Claude agent that works inside HubSpot: it reads freely, and every write waits for a human to approve it. Status: in development.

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
