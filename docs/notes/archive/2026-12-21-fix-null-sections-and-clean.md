# Fix: null HubSpot sections crash a run; invisible characters reach the terminal
goal:        a null section in a HubSpot reply counts as empty and a wrong type is a normal
             crm error; printed text has no invisible or text-reversing characters
constraints: touch agent/hubspot.py, clean() in scripts/run_agent.py, their tests and docs;
             agent/policy.py does not change
done_when:   - new tests in test_week1_verifier_findings.py and test_run_agent.py FAIL first
             - `uv run pytest -q --no-cov tests/unit/test_week1_verifier_findings.py tests/unit/test_run_agent.py` passes
             - `uv run pytest -m integration` passes on a rebuilt stack
tried:       shape checks in HubSpotClient, category Cf in clean() -> worked first time
known:       - policy.py chains .get("associations", {}).get(...): the default is not used for null
             - same crash for paging: null in search (_page) and associated_ids
             - clean() drops Unicode categories Cc and Cs; U+202E and U+200B are Cf
never:       (none)
result:      26 new test cases failed before the fix; 341 related unit tests and 44 integration
             tests pass after it.
