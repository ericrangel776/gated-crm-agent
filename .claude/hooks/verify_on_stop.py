#!/usr/bin/env python
"""Stop hook - Claude cannot say "done" until the evidence says done.

The loop (article: "loop on evidence, not confidence"):

  Claude tries to finish
    -> no changes since the session started        allow (nothing to verify)
    -> TEST GUARD: assertions removed, skip/only
       markers added, or test files deleted         block once, then warn YOU
    -> changed files don't match check_paths        allow (e.g. docs-only change)
    -> run check_command
         exit 0  SUCCESS                            allow, reset
         exit 3  UNVERIFIABLE (e.g. Unity open)     one turn to tell you, then allow
         fails, new failure                         block with feedback + dead ends
         fails, SAME failure as before   STALL      one turn to escalate, then allow
         fails, max_stop_retries reached BUDGET     one turn to escalate, then allow

"Changes" are measured against the commit the session started on (recorded by
session_context.py), so committing mid-session does not skip the check.

Every outcome is written to .claude/traces/<session>.jsonl for /retro.
Settings live in config.json: check_command, check_paths, check_timeout_seconds,
max_stop_retries, test_globs.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True  # keep __pycache__ out of the repo
from _common import load_config, load_state, project_dir, read_event, save_state, trace  # noqa: E402

TAIL_LINES = 60
UNVERIFIABLE_EXIT = 3

DEFAULT_TEST_GLOBS = [
    "tests/**", "test/**", "e2e/**", "**/test_*.py", "**/*_test.py",
    "**/*.test.*", "**/*.spec.*", "**/*Tests.cs", "**/Tests/**/*.cs",
]
# A line that checks something. Removing more of these than you add = weaker tests.
ASSERT_RE = re.compile(
    r"(\bassert\w*\b|Assert\.|\bexpect\(|\.should\b|\bt\.(equal|ok|deepEqual|throws)\b|\bassert\.\w+\()"
)
# A line that switches a test off or narrows the run to a few tests.
SKIP_RE = re.compile(
    r"(pytest\.mark\.(skip|xfail)|pytest\.skip\(|unittest\.skip|\[Ignore|\[Explicit"
    r"|Assert\.(Ignore|Inconclusive)|\b(it|test|describe)\.(only|skip|todo)\b|\bx(it|describe)\()"
)
# Lines worth fingerprinting: they name what failed.
SIGNAL_RE = re.compile(r"(FAIL|Error|error|assert|Exception|failed|Traceback|\bE\s{2,})")
# Noise that changes between identical failures: durations, times, addresses, temp paths.
NOISE_RE = re.compile(
    r"(\d+(\.\d+)?\s?(ms|s|sec|seconds)\b|\d{1,2}:\d{2}(:\d{2})?|0x[0-9a-fA-F]+"
    r"|\b\d{4}-\d{2}-\d{2}[T ][\d:.]+Z?|[A-Za-z]:\\[^\s]*\\Temp\\[^\s]*|/tmp/[^\s]*)"
)


# ---------------------------------------------------------------- state ----
def reset_loop(state: dict) -> None:
    for key in ("attempts", "failures", "escalated"):
        state.pop(key, None)


# ------------------------------------------------------------------ git ----
def git(root: Path, *args: str) -> tuple[int, str]:
    try:
        out = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=20,
        )
        return out.returncode, out.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def session_base(root: Path, state: dict) -> str:
    """Commit the session started on (set by session_context.py), else HEAD."""
    base = state.get("base")
    if base and git(root, "cat-file", "-e", f"{base}^{{commit}}")[0] == 0:
        return base
    return "HEAD"


def changed_files(root: Path, base: str) -> list[str] | None:
    """Files changed since `base` (committed or not) plus untracked files.
    None = not a git repo, so we can't tell and always verify."""
    code, tracked = git(root, "diff", "--name-only", base)
    if code != 0:
        return None
    _, untracked = git(root, "ls-files", "--others", "--exclude-standard")
    files = {f.strip() for f in (tracked + untracked).splitlines() if f.strip()}
    return sorted(f for f in files if not f.startswith(".claude/traces/"))


def glob_match(rel: str, patterns: list[str]) -> bool:
    for p in patterns:
        if fnmatch.fnmatch(rel, p) or (p.startswith("**/") and fnmatch.fnmatch(rel, p[3:])):
            return True
    return False


# ----------------------------------------------------------- test guard ----
def find_test_tampering(root: Path, base: str, test_globs: list[str]) -> list[str]:
    """Rule 'never weaken a test', written a second time as a check."""
    findings: list[str] = []
    code, status = git(root, "diff", "--name-status", base)
    if code != 0:
        return findings
    modified = []
    for line in status.splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or not glob_match(parts[-1], test_globs):
            continue
        if parts[0].startswith("D"):
            findings.append(f"{parts[-1]}: test file deleted")
        elif parts[0].startswith(("M", "R")):
            modified.append(parts[-1])

    for path in modified:
        _, diff = git(root, "diff", "-U0", base, "--", path)
        removed = added = 0
        for line in diff.splitlines():
            if line.startswith(("---", "+++")):
                continue
            if line.startswith("-") and ASSERT_RE.search(line):
                removed += 1
            elif line.startswith("+"):
                if ASSERT_RE.search(line):
                    added += 1
                if SKIP_RE.search(line):
                    findings.append(f"{path}: added `{line[1:].strip()[:100]}`")
        if removed > added:
            findings.append(f"{path}: {removed - added} more assertion line(s) removed than added")
    return findings


# ------------------------------------------------------------ feedback ----
def signal_lines(output: str) -> list[str]:
    lines = [NOISE_RE.sub("#", ln.strip()) for ln in output.splitlines()]
    hits = [ln for ln in lines if ln and SIGNAL_RE.search(ln)]
    return hits or [ln for ln in lines if ln][-20:]


def fingerprint(output: str) -> str:
    joined = "\n".join(sorted(set(signal_lines(output))))
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:12]


def headline(output: str) -> str:
    """The most specific line: a FAILED/Error line beats a section header like '=== FAILURES ==='."""
    lines = [ln for ln in signal_lines(output) if ln.strip("=-_ #*")]
    lines = [ln for ln in lines if not re.fullmatch(r"[=\-_ ]*\w+[=\-_ ]*", ln)] or lines
    best = next((ln for ln in lines if ln.startswith(("FAILED", "FAIL ", "COMPILE", "error"))), None)
    return (best or (lines[0] if lines else "no output"))[:160]


NOTICES: list[str] = []  # user-facing warnings gathered on the way to one final reply


def respond(decision_reason: str | None = None, user_message: str | None = None) -> int:
    """Block (reason goes to Claude) and/or show a message to the user. Exit 0 + one JSON."""
    payload: dict = {}
    if decision_reason:
        payload.update(decision="block", reason=decision_reason)
    messages = NOTICES + ([user_message] if user_message else [])
    if messages:
        payload["systemMessage"] = "\n".join(messages)
    if payload:
        print(json.dumps(payload))
    return 0


ESCALATE = (
    "Stop changing code now. In your reply to the user, give: the goal and done_when, "
    "each approach you tried and what it showed (EXPECTED vs SAW), the exact failing "
    "command and its key output line, and your best guess at what is missing "
    "(information you can't see, a wrong assumption, or a task framed wrong). Then finish."
)


# ---------------------------------------------------------------- main ----
def main() -> int:
    event = read_event()
    cfg = load_config()
    root = project_dir(event)
    session = event.get("session_id", "default")
    state = load_state(session)

    # A previous stop already gave Claude its one escalation turn: let it finish.
    if state.get("escalated"):
        reset_loop(state)
        save_state(session, state)
        trace(event, "stop", result="escalated_done")
        return 0

    base = session_base(root, state)
    changed = changed_files(root, base)
    if changed == []:
        reset_loop(state)
        save_state(session, state)
        return 0

    # 1. Test guard - runs even when no check_command is set.
    tamper = find_test_tampering(root, base, cfg.get("test_globs") or DEFAULT_TEST_GLOBS)
    if tamper:
        fp = hashlib.sha1("\n".join(tamper).encode()).hexdigest()[:12]
        listing = "\n".join(f"  - {t}" for t in tamper)
        seen = state.setdefault("tamper_seen", [])
        trace(event, "stop", result="tamper", findings=tamper, repeat=fp in seen)
        if fp not in seen:
            seen.append(fp)
            save_state(session, state)
            return respond(
                "Test guard: the tests look weaker than at the start of this session:\n"
                f"{listing}\n"
                "Never weaken, skip, or delete a test to get to green. Restore them and fix "
                "the code instead. If the user explicitly asked for this change, list each "
                "item above in your reply with the reason, then finish."
            )
        save_state(session, state)
        NOTICES.append(f"⚠ Test guard: tests were weakened in this session:\n{listing}\n"
                       "Review these before you merge.")
        # fall through: still run the check below

    # 2. Skip the check when nothing it covers changed.
    command = (cfg.get("check_command") or "").strip()
    check_paths = cfg.get("check_paths") or []
    if not command:
        return respond()
    if check_paths and changed is not None and not any(glob_match(f, check_paths) for f in changed):
        trace(event, "stop", result="skip", reason="no changed file matches check_paths")
        return respond()

    # 3. Run the check.
    started = time.monotonic()
    try:
        result = subprocess.run(
            command, shell=True, cwd=root, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=int(cfg.get("check_timeout_seconds", 300)),
        )
        code, output = result.returncode, (result.stdout or "") + (result.stderr or "")
    except subprocess.TimeoutExpired:
        code, output = 1, f"Check timed out after {cfg.get('check_timeout_seconds', 300)} s: {command}"
    seconds = round(time.monotonic() - started, 1)
    tail = "\n".join(output.strip().splitlines()[-TAIL_LINES:])

    if code == 0:
        trace(event, "stop", result="pass", command=command, seconds=seconds,
              attempts=state.get("attempts", 0))
        reset_loop(state)
        save_state(session, state)
        return respond()

    if code == UNVERIFIABLE_EXIT:
        state["escalated"] = True
        save_state(session, state)
        trace(event, "stop", result="unverifiable", command=command, why=headline(output))
        return respond(
            f"The check could not run, so this change is NOT verified:\n{tail}\n"
            "Tell the user plainly that the checks did not run and why, and what they should "
            "run themselves. Do not call the work done. Then finish.",
            user_message="⚠ Checks did not run: " + headline(output),
        )

    # 4. Failed. New failure, stall, or out of budget?
    fp = fingerprint(output)
    failures = state.setdefault("failures", [])  # [{fp, headline}]
    state["attempts"] = state.get("attempts", 0) + 1
    attempts, max_retries = state["attempts"], int(cfg.get("max_stop_retries", 3))
    seen_before = next((i + 1 for i, f in enumerate(failures) if f["fp"] == fp), None)
    dead_ends = "\n".join(f"  attempt {i + 1}: {f['headline']}" for i, f in enumerate(failures))

    if seen_before:
        state["escalated"] = True
        save_state(session, state)
        trace(event, "stop", result="stall", attempt=attempts, fp=fp, same_as=seen_before,
              headline=headline(output))
        return respond(
            f"STALL: attempt {attempts} failed exactly like attempt {seen_before}, so more "
            f"rounds of the same approach won't help.\n--- last {TAIL_LINES} lines ---\n{tail}\n---\n"
            + ESCALATE,
            user_message=f"⏸ Stalled: same failure twice (`{command}`). Claude will report instead of retrying.",
        )

    failures.append({"fp": fp, "headline": headline(output)})
    if attempts >= max_retries:
        state["escalated"] = True
        save_state(session, state)
        trace(event, "stop", result="budget", attempt=attempts, fp=fp, headline=headline(output))
        return respond(
            f"BUDGET: {attempts} failed attempts (max_stop_retries={max_retries}).\n"
            f"Dead ends so far:\n{dead_ends}\n  attempt {attempts}: {headline(output)}\n"
            f"--- last {TAIL_LINES} lines ---\n{tail}\n---\n" + ESCALATE,
            user_message=f"⏸ Out of retries ({attempts}/{max_retries}) on `{command}`. Claude will report.",
        )

    save_state(session, state)
    trace(event, "stop", result="fail", attempt=attempts, fp=fp, headline=headline(output),
          seconds=seconds)
    return respond(
        f"Verification failed (attempt {attempts}/{max_retries}): `{command}`\n"
        f"--- last {TAIL_LINES} lines ---\n{tail}\n---\n"
        + (f"Dead ends (don't repeat these):\n{dead_ends}\n" if failures[:-1] else "")
        + "Before editing again, state in one line EXPECTED vs SAW for the first failure and "
        "where in the code it comes from. Then fix the cause. If the failure is unrelated to "
        "your change, stop and explain that to the user with the output."
    )


if __name__ == "__main__":
    sys.exit(main())
