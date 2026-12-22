#!/usr/bin/env python
"""PostToolUse hook (matcher: *) - one trace line per tool call.

Records which tool ran, on what (file path, command, or pattern) and whether it
reported an error. Together with the lines verify_on_stop.py and protect_files.py
write, this lets /retro answer "what did the agent actually do?" in five minutes.
Never blocks; never prints.
"""
import sys

sys.dont_write_bytecode = True  # keep __pycache__ out of the repo
from _common import read_event, trace  # noqa: E402

MAX_TARGET = 200


def target_of(tool_input: dict) -> str:
    for key in ("file_path", "notebook_path", "command", "pattern", "url", "query",
                "prompt", "description", "skill", "subagent_type"):
        value = tool_input.get(key)
        if value:
            return " ".join(str(value).split())[:MAX_TARGET]
    return ""


def errored(response) -> bool:
    if isinstance(response, dict):
        if response.get("is_error") or response.get("error") or response.get("interrupted"):
            return True
        code = response.get("exit_code", response.get("returncode"))
        return isinstance(code, int) and code != 0
    return False


def main() -> int:
    event = read_event()
    tool_input = event.get("tool_input") or {}
    trace(
        event, "tool",
        tool=event.get("tool_name", "?"),
        target=target_of(tool_input) if isinstance(tool_input, dict) else "",
        error=errored(event.get("tool_response")),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
