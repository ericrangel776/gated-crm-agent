const TOOL_LABELS: Record<string, string> = {
  propose_note: "Add note",
  propose_deal_update: "Update deal",
  draft_email: "Draft email",
};

/** A short name for a gated tool. An unknown tool keeps its own name. */
export function toolLabel(tool: string): string {
  return Object.hasOwn(TOOL_LABELS, tool) ? TOOL_LABELS[tool]! : tool;
}

/** "2026-12-22 10:05 UTC". Text that is not a date comes back unchanged. */
export function formatTime(iso: string): string {
  const time = Date.parse(iso);
  if (Number.isNaN(time)) return iso;
  return `${new Date(time).toISOString().slice(0, 16).replace("T", " ")} UTC`;
}
