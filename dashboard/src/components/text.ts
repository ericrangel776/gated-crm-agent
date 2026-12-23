import type { Approval } from "../types";

const TOOL_LABELS: Record<string, string> = {
  propose_note: "Add note",
  propose_deal_update: "Update deal",
  draft_email: "Draft email",
};

/** A short name for a gated tool. An unknown tool keeps its own name. */
export function toolLabel(tool: string): string {
  return Object.hasOwn(TOOL_LABELS, tool) ? TOOL_LABELS[tool]! : tool;
}

/** One line that tells queue items apart. The list may cut it; the detail view never does. */
export function summarize({ payload, run_id }: Approval): string {
  const { proposed, current, subject, body } = payload ?? {};
  if (isObject(proposed) && isObject(current)) {
    const changes = Object.keys(proposed).map(
      (field) => `${field}: ${shown(current[field])} → ${shown(proposed[field])}`,
    );
    if (changes.length > 0) return changes.join(", ");
  }
  if (typeof subject === "string") return subject;
  if (typeof body === "string") return body;
  return run_id;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function shown(value: unknown): string {
  if (value == null || value === "") return "(empty)";
  return typeof value === "string" ? value : JSON.stringify(value);
}

/** "2026-12-22 10:05 UTC". Text that is not a date comes back unchanged. */
export function formatTime(iso: string): string {
  const time = Date.parse(iso);
  if (Number.isNaN(time)) return iso;
  return `${new Date(time).toISOString().slice(0, 16).replace("T", " ")} UTC`;
}
