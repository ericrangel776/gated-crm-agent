#!/usr/bin/env python
"""Run Unity tests in batchmode and print feedback Claude can act on.

Used as check_command by verify_on_stop.py in Unity projects:
  python .claude/hooks/checks/unity_tests.py --unity "<path to Unity.exe>" [--platform EditMode]

Exit codes (what verify_on_stop.py understands):
  0  all tests passed
  1  compile errors or failing tests (printed as FAILED / EXPECTED vs SAW / WHERE)
  3  could not run: the Editor has this project open, or Unity.exe was not found
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.dont_write_bytecode = True

MAX_FAILURES = 10
# "in C:\...\Assets\_Project\X.cs:42" (paths may contain spaces) or "(at Assets/_Project/X.cs:42)"
STACK_RE = re.compile(r"in (?P<file>.+?\.cs):(?P<line>\d+)|\(at (?P<file2>Assets/.+?\.cs):(?P<line2>\d+)\)")


def editor_has_project_open(root: Path) -> bool:
    """Unity holds Temp/UnityLockfile open (locked on Windows) while the project is open."""
    lock = root / "Temp" / "UnityLockfile"
    if not lock.exists():
        return False
    try:
        with lock.open("a"):
            return False  # file is left over from a crash; not locked
    except OSError:
        return True


def where(stack: str) -> str:
    for match in STACK_RE.finditer(stack or ""):
        file = (match.group("file") or match.group("file2")).replace("\\", "/")
        line = match.group("line") or match.group("line2")
        if "Assets/" in file:  # our code, not Unity's or NUnit's frames
            return f"{file[file.index('Assets/'):]}:{line}"
    return ""


def report_failures(xml_path: Path) -> tuple[int, int, list[str]]:
    run = ET.parse(xml_path).getroot()
    total = int(run.get("total", 0))
    failed = int(run.get("failed", 0))
    lines: list[str] = []
    for case in run.iter("test-case"):
        if case.get("result") != "Failed":
            continue
        message = (case.findtext("failure/message") or "").strip()
        stack = case.findtext("failure/stack-trace") or ""
        lines.append(f"FAILED  {case.get('fullname')}")
        expected = re.search(r"Expected:\s*(.+)", message)
        saw = re.search(r"But was:\s*(.+)", message)
        if expected and saw:
            lines.append(f"  EXPECTED  {expected.group(1).strip()}")
            lines.append(f"  SAW       {saw.group(1).strip()}")
        else:
            lines.extend("  " + ln for ln in message.splitlines()[:4])
        if loc := where(stack):
            lines.append(f"  WHERE     {loc}")
        if len(lines) > MAX_FAILURES * 4:
            lines.append(f"... {failed} failures in total, first {MAX_FAILURES} shown")
            break
    return total, failed, lines


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--unity", required=True, help="Path to Unity.exe for this project's version")
    parser.add_argument("--platform", default="EditMode", choices=["EditMode", "PlayMode"])
    args = parser.parse_args()

    root = Path.cwd()
    unity = Path(args.unity)
    if not unity.is_file():
        print(f"Unity not found at {unity}. Fix --unity in .claude/hooks/config.json check_command.")
        return 3
    if editor_has_project_open(root):
        print("The Unity Editor has this project open, so batchmode tests cannot run. "
              f"Close the Editor, or run Window > General > Test Runner > {args.platform} > Run All.")
        return 3

    out_dir = root / "TestResults"
    out_dir.mkdir(exist_ok=True)
    xml_path = out_dir / f"claude-{args.platform.lower()}.xml"
    log_path = out_dir / f"claude-{args.platform.lower()}.log"
    xml_path.unlink(missing_ok=True)

    cmd = [str(unity), "-batchmode", "-nographics", "-projectPath", str(root),
           "-runTests", "-testPlatform", args.platform,
           "-testResults", str(xml_path), "-logFile", str(log_path)]
    subprocess.run(cmd, check=False)

    if not xml_path.is_file():
        log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        errors = sorted(set(ln.strip() for ln in log.splitlines() if "error CS" in ln))
        if errors:
            print(f"COMPILE ERRORS ({len(errors)}):")
            print("\n".join(errors[:20]))
        else:
            print(f"Unity produced no test results. Last log lines ({log_path}):")
            print("\n".join(log.splitlines()[-30:]))
        return 1

    total, failed, lines = report_failures(xml_path)
    if failed:
        print(f"{args.platform}: {failed} of {total} tests failed")
        print("\n".join(lines))
        return 1
    print(f"{args.platform}: all {total} tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
