"""HTTP API for the agent. Week 0: only a health check for the compose stack."""

from fastapi import FastAPI

app = FastAPI(title="gated-crm-agent")


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness probe used by docker compose and the smoke test."""
    return {"status": "ok"}
