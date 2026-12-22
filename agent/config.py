"""The one place the agent reads configuration from the environment."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

DEFAULT_MODEL = "claude-opus-5-6"


@dataclass(frozen=True)
class Settings:
    hubspot_base_url: str
    hubspot_token: str = field(repr=False)
    dynamodb_endpoint: str
    region: str
    approvals_table: str
    audit_table: str
    anthropic_api_key: str = field(repr=False)
    anthropic_model: str


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from `env` (default: os.environ). Defaults match scripts/seed.py."""
    e = os.environ if env is None else env
    return Settings(
        hubspot_base_url=e.get("HUBSPOT_BASE_URL", "http://localhost:8081"),
        hubspot_token=e.get("HUBSPOT_TOKEN", ""),
        dynamodb_endpoint=e.get("DYNAMODB_ENDPOINT", "http://localhost:8000"),
        region=e.get("AWS_REGION", "us-east-1"),
        approvals_table=e.get("APPROVALS_TABLE", "approvals"),
        audit_table=e.get("AUDIT_TABLE", "audit_log"),
        anthropic_api_key=e.get("ANTHROPIC_API_KEY", ""),
        anthropic_model=e.get("ANTHROPIC_MODEL", DEFAULT_MODEL),
    )
