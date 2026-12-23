import type { Approval } from "./types";

/** A pending deal update, as the API returns it. Tests only. */
export function approval(changes: Partial<Approval> = {}): Approval {
  return {
    approval_id: "A1",
    status: "pending",
    created_at: "2026-12-22T10:05:06.789Z",
    tool: "propose_deal_update",
    payload: { deal_id: "1014", proposed: { amount: "0" }, current: { amount: "22400" } },
    object_ref: "deal#1014",
    run_id: "run#R1",
    requested_by: "agent:cli",
    decided_by: null,
    decided_at: null,
    version: 1,
    reason: null,
    result: null,
    transition_id: null,
    ...changes,
  };
}

export const note = (changes: Partial<Approval> = {}) =>
  approval({ tool: "propose_note", payload: { body: "Call Hank.", deal_id: "1014" }, ...changes });

export const email = (changes: Partial<Approval> = {}) =>
  approval({
    tool: "draft_email",
    object_ref: "contact#2010",
    payload: {
      contact_id: "2010",
      to: "hank.morrison@northfork.example",
      subject: "Dock parts",
      body: "Hello Hank",
    },
    ...changes,
  });
