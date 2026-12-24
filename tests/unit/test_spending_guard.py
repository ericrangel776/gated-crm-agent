"""`Unmetered` switches every spending limit off, so only the simulated demo run may use it."""

from __future__ import annotations

import ast
from pathlib import Path

HOME = Path("agent/spending.py")  # where it is defined
USER = Path("scripts/record_demo.py")


def test_only_the_demo_recorder_mentions_unmetered():
    files = [p for folder in ("agent", "evals", "scripts") for p in Path(folder).rglob("*.py")]
    assert {HOME, USER} < set(files)
    # Plain text, so an alias, a getattr or a string cannot slip past.
    mentions = {p for p in files if "Unmetered" in p.read_text(encoding="utf-8")}
    assert mentions == {HOME, USER}


def test_the_recorder_uses_it_once_and_only_when_simulated():
    tree = ast.parse(USER.read_text(encoding="utf-8"))
    names = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "Unmetered"]
    choices = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.IfExp) and ast.unparse(n.body) == "Unmetered()"
    ]
    assert len(names) == len(choices) == 1
    assert ast.unparse(choices[0].test) == "spec.simulated"


def test_only_the_simulated_run_is_marked_simulated():
    from scripts.record_demo import RUNS

    assert [name for name, spec in RUNS.items() if spec.simulated] == ["hijacked"]
