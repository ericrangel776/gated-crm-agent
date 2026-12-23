"""Every recording the demo ships must parse and be publishable."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.demo_recording import Recording, check_publishable
from scripts.record_demo import RECORDINGS_DIR, RUNS

FILES = sorted(RECORDINGS_DIR.glob("*.json"))


def load(path: Path) -> Recording:
    return Recording.model_validate_json(path.read_text(encoding="utf-8"))


def test_every_run_has_a_recording():
    assert {path.stem for path in FILES} == set(RUNS)


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_recording_is_publishable(path):
    assert check_publishable(load(path)) == []


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_recording_matches_its_run(path):
    recording = load(path)
    spec = RUNS[path.stem]
    assert (recording.id, recording.task) == (path.stem, spec.task)
    assert (recording.source == "simulated") == spec.simulated
    assert recording.injected_note_id == spec.injected_note_id
