// Mirrors agent/models.py (Approval) and scripts/demo_recording.py (the rest).

export type ApprovalStatus =
  | "pending"
  | "approved"
  | "rejected"
  | "executing"
  | "executed"
  | "failed";

export type Decision = "approved" | "rejected";

export interface Approval {
  approval_id: string;
  status: ApprovalStatus;
  created_at: string;
  tool: string; // a GatedTool today; an unknown one must still render
  payload: Record<string, unknown>;
  object_ref: string | null;
  run_id: string;
  requested_by: string;
  decided_by: string | null;
  decided_at: string | null;
  version: number;
  reason: string | null;
  result: Record<string, unknown> | null;
  transition_id: string | null;
}

export interface TextStep {
  kind: "text";
  text: string;
}

export interface ToolStep {
  kind: "tool_call";
  tool: string;
  input: Record<string, unknown>;
  outcome: "read" | "queued" | "refused";
  data: Record<string, unknown> | null;
  error: string | null;
}

export interface AnswerStep {
  kind: "answer";
  text: string;
}

export type Step = TextStep | ToolStep | AnswerStep;

export interface CrmChange {
  object_ref: string;
  field: string;
  before: string | null;
  after: string | null;
}

export interface Recording {
  schema_version: 1;
  id: string;
  source: "claude" | "simulated";
  task: string;
  recorded_at: string;
  commit: string;
  model: string;
  prompt_hash: string;
  steps: Step[];
  injected_note_id: string | null;
  proposal: Approval;
  approved: Approval;
  subject: { object_ref: string; properties: Record<string, string | null> };
  changes: CrmChange[];
  usage: { input: number; output: number; cache_read: number; cache_write: number } | null;
  cost_usd: number | null;
}
