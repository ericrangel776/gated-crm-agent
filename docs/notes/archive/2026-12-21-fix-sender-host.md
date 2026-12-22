# Fix: key and CRM text can leave for another host
goal:        the agent sends the API key and CRM text to https://api.anthropic.com only
constraints: touch anthropic_sender in agent/loop.py, tests/unit/test_loop_sender.py and docs;
             timeout, retries and request body stay as they are; no new dependency
done_when:   - new tests in tests/unit/test_loop_sender.py FAIL on the current code
             - `uv run pytest -q --no-cov tests/unit/test_loop_sender.py` passes after the fix
tried:       fixed base_url + follow_redirects off -> worked first time
known:       - the SDK reads ANTHROPIC_BASE_URL when no base_url is passed (_client.py:201)
             - its default HTTP client sets follow_redirects=True (_base_client.py:1128)
             - a 3xx is not retried (_should_retry, _base_client.py:1039)
never:       (none)
result:      6 new tests failed before the fix; 117 sender, loop and week 3 regression tests
             pass after it. Redirects show up as APIStatusError, so the run ends as model_error.
