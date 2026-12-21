"""DynamoDB access for the approvals and audit_log tables (not implemented yet).

approvals: PK approval_id; GSI by_status (status, created_at) for the pending queue.
audit_log: PK run_id, SK "<ts>#<event_id>"; sparse GSI by_object (object_ref, sk).
See docs/specs/week0-scaffold.md for the full key design.
"""
