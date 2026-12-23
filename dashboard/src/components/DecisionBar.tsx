import { useId, useState } from "react";
import type { Approval, Decision } from "../types";

const MAX_REASON = 500; // agent/models.py DecisionReason

interface Props {
  approval: Approval;
  busy: boolean;
  onDecide(decision: Decision, reason: string | null): void;
}

/** Give it `key={approval_id}`, so a typed reason never moves to another item. */
export function DecisionBar({ approval, busy, onDecide }: Props) {
  const [reason, setReason] = useState("");
  const reasonId = useId();
  if (approval.status !== "pending") return null;
  const decide = (decision: Decision) => onDecide(decision, reason.trim() || null);
  return (
    <div className="decision">
      <label htmlFor={reasonId}>Reason (optional)</label>
      <textarea
        id={reasonId}
        rows={2}
        maxLength={MAX_REASON}
        value={reason}
        onChange={(event) => setReason(event.target.value)}
      />
      <div className="buttons">
        <button type="button" className="primary" disabled={busy} onClick={() => decide("approved")}>
          Approve
        </button>
        <button type="button" disabled={busy} onClick={() => decide("rejected")}>
          Reject
        </button>
      </div>
    </div>
  );
}
