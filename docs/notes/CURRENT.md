# CURRENT: Week 0 scaffold

Spec: docs/specs/week0-scaffold.md · Branch: chore/week0-scaffold

## Goal
Repo layout, uv tooling, mock HubSpot, DynamoDB seed script, tests, CLAUDE.md, README,
proposed CI. No agent logic.

## Constraints
- Leave .claude/ alone. No .env. No network outside localhost.
- No DELETE or send endpoints anywhere. Commits as Eric Rangel, no Claude attribution.
- Docker Desktop is not installed yet: steps 9-10 (Dockerfile, compose, integration test)
  are held until it is.

## done_when
- [ ] `uv sync --frozen`
- [ ] `uv run ruff check . && uv run ruff format --check . && uv run mypy`
- [ ] `uv run pytest -q -m "not integration"`
- [ ] `docker compose up -d --build --wait` (blocked: no Docker)
- [ ] `uv run python scripts/seed.py` twice (blocked: no Docker)
- [ ] `uv run pytest -q -m integration` (blocked: no Docker)
- [ ] `git log --format='%b' | grep -iE 'co-authored-by|anthropic'` prints nothing

## tried
(none yet)

## never
- Don't put the text of an env filename in a bash heredoc: the shell guard blocks it.
  Write such files with the Write tool.
