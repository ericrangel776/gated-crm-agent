#!/usr/bin/env python
"""Summarize .claude/traces/*.jsonl into a short report for /retro.

Usage:  python .claude/hooks/trace_summary.py [--days 14]

Counting, grouping and sorting never need a model, so this is plain code: the
/retro skill reads the report and does the judgment part (which layer owns a
repeated failure, and what rule, check or tool would stop it next time).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.dont_write_bytecode = True  # keep __pycache__ out of the repo
from _common import project_dir  # noqa: E402

TOP = 8


def load(folder: Path, since: dt.datetime) -> list[dict]:
    rows: list[dict] = []
    for path in sorted(folder.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
                ts = dt.datetime.fromisoformat(row["ts"])
            except (json.JSONDecodeError, KeyError, ValueError):
                continue
            if ts >= since:
                rows.append(row)
    return rows


def first_word(command: str) -> str:
    """'uv run pytest -q tests/x' -> 'uv run pytest' (group commands by what they run)."""
    words = command.split()
    return " ".join(words[:3]) if words[:1] in (["uv"], ["npx"], ["python"], ["dotnet"]) else " ".join(words[:2])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=14)
    args = parser.parse_args()

    folder = project_dir() / ".claude" / "traces"
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=args.days)
    rows = load(folder, since) if folder.is_dir() else []
    if not rows:
        print(f"No traces in {folder} for the last {args.days} days.")
        return 0

    sessions = {r["session"] for r in rows}
    stops = [r for r in rows if r["kind"] == "stop"]
    tools = [r for r in rows if r["kind"] == "tool"]
    outcome = Counter(r.get("result") for r in stops)

    print(f"# Trace summary: last {args.days} days, {len(sessions)} sessions, {len(tools)} tool calls\n")

    print("## Loop outcomes (Stop hook)")
    for result, n in outcome.most_common():
        print(f"- {result}: {n}")
    passes = [r.get("attempts", 0) for r in stops if r.get("result") == "pass"]
    if passes:
        first_try = sum(1 for a in passes if a == 0)
        print(f"- passed on the first try: {first_try}/{len(passes)}")

    # The same failure headline in more than one session = a lesson nobody filed yet.
    by_headline: dict[str, set] = defaultdict(set)
    for r in stops:
        if r.get("result") in ("fail", "stall", "budget") and r.get("headline"):
            by_headline[r["headline"]].add(r["session"])
    recurring = sorted(by_headline.items(), key=lambda kv: -len(kv[1]))
    print("\n## Failures (most sessions first)")
    for head, sess in recurring[:TOP]:
        print(f"- {len(sess)} session(s): {head}")
    if not recurring:
        print("- none")

    stalls = [r for r in stops if r.get("result") in ("stall", "budget")]
    if stalls:
        print("\n## Stalls and budget exits")
        for r in stalls[-TOP:]:
            print(f"- {r['ts'][:16]} {r['result']} at attempt {r.get('attempt')}: {r.get('headline')}")

    tamper = [r for r in stops if r.get("result") == "tamper"]
    if tamper:
        print("\n## Test guard hits")
        for r in tamper[-TOP:]:
            print(f"- {r['ts'][:16]}: " + "; ".join(r.get("findings", [])))

    blocked = Counter(r.get("path") for r in rows if r["kind"] == "blocked_edit")
    if blocked:
        print("\n## Edits blocked by protect_files")
        for path, n in blocked.most_common(TOP):
            print(f"- {n}x {path}")

    lint = Counter(r.get("first_line") for r in rows if r["kind"] == "lint_fail")
    if lint:
        print("\n## Lint failures after edits")
        for line, n in lint.most_common(TOP):
            print(f"- {n}x {line}")

    bash = [r for r in tools if r.get("tool") == "Bash" and r.get("target")]
    failing = Counter(first_word(r["target"]) for r in bash if r.get("error"))
    if failing:
        print("\n## Commands that errored")
        for cmd, n in failing.most_common(TOP):
            print(f"- {n}x {cmd}")

    by_tool = Counter(r.get("tool") for r in tools)
    print("\n## Tool use")
    print(", ".join(f"{t} {n}" for t, n in by_tool.most_common(12)))
    edits = Counter(r.get("target") for r in tools if r.get("tool") in ("Edit", "Write", "MultiEdit"))
    churn = [(p, n) for p, n in edits.most_common(TOP) if n >= 5]
    if churn:
        print("\n## Most-edited files (5+ edits)")
        for path, n in churn:
            print(f"- {n}x {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
