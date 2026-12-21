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
