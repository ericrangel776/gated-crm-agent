import type { ApprovalStatus } from "../types";
import { Visible } from "../visible";

const LABELS: Record<ApprovalStatus, string> = {
  pending: "Pending",
  approved: "Approved",
  rejected: "Rejected",
  executing: "Executing",
  executed: "Executed",
  failed: "Failed",
};

export function StatusTag({ status }: { status: ApprovalStatus }) {
  return (
    <span className={`status status-${status}`}>
      <Visible text={LABELS[status] ?? String(status)} />
    </span>
  );
}
