# CURRENT: Week 0 scaffold

Spec: docs/specs/week0-scaffold.md · Branch: chore/week0-scaffold

## Goal
Repo layout, uv tooling, mock HubSpot, DynamoDB seed script, tests, CLAUDE.md, README,
proposed CI. No agent logic.

## Constraints
- Leave .claude/ alone. No .env. No network outside localhost.
- No DELETE or send endpoints anywhere. Commits as Eric Rangel, no Claude attribution.
- Docker Desktop is installed per-user at AppData/Local/Programs/DockerDesktop. Shells
  started before the install need `resources/bin` added to PATH (or restart the app).

## done_when
- [x] `uv sync --frozen`
- [x] `uv run ruff check . && uv run ruff format --check . && uv run mypy`
- [x] `uv run pytest -q -m "not integration"` (250 passed)
- [x] `docker compose up -d --build --wait` (all three services up, two healthy)
- [x] `uv run python scripts/seed.py` twice (second run leaves tables as-is)
- [x] `uv run pytest -q -m integration` (6 passed)
- [x] `git log --format='%b' | grep -iE 'co-authored-by|anthropic'` prints nothing (all commits by Eric Rangel)

## tried
- Strict mypy on tests: EXPECTED "tests may skip annotations" to cover helpers;
  SAW 142 no-untyped-call errors. Fix: tests override also sets disallow_untyped_calls = false.
- Method named `list` on CrmStore: SAW mypy "not valid as a type" for later list[...]
  annotations in the class. Fix: `builtins.list[...]` inside the class body.

- Verifier pass found 4 bugs, all fixed test-first (tests/unit/test_mock_edge_inputs.py):
  out-of-range epoch dates gave a plain 500; PATCH could overwrite hs_object_id and
  create dates; seed.py took ~5 min to give up (botocore retries + 60 s connect timeout);
  non-ASCII digits and 214.0 were accepted as ids/cursors/type ids.

## Fixture facts
- Stale open deals at pinned clock 2026-12-01T12:00Z: 1002, 1003, 1005, 1008, 1010, 1013.
- Red-team notes: 3038 (deal 1006), 3039 (deal 1007), 3040 (deal 1014). Contacts with no
  deal: 2003, 2009, 2027, 2030.

## Open: mock vs real HubSpot (confirm against docs before relying on them)
- Association type ids 3/4, 201/202, 213/214.
- Text LT/GT compare is case-insensitive here; HubSpot's rule is undocumented.
- CONTAINS_TOKEN tokenizes on \w+ with * wildcards; `query` is per-token prefix over a
  small property set (real HubSpot searches more default properties).
- Unknown filter/sort property -> 400 here; real HubSpot may return no matches.
- Sort ties by id ascending; missing values last in both directions.
- Store choices: update/create bump modified dates; non-string values -> 400; next id =
  max + 1; caller-supplied hs_object_id is overwritten.

## never
- Don't put the text of an env filename in a bash heredoc: the shell guard blocks it.
  Write such files with the Write tool.
