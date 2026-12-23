import { ValueTable } from "../components/ProposalDetail";
import type { Decision, Recording } from "../types";
import { Visible } from "../visible";

/** The target's fields before and after the visitor's decision, from the recorded changes. */
export function CrmPanel({
  recording,
  decision,
}: {
  recording: Recording;
  decision: Decision | null;
}) {
  const { subject, changes } = recording;
  const { hs_lastmodifieddate: _, ...before } = subject.properties; // moves with every write
  const applied = decision === "approved" ? changes : [];
  const onSubject = applied.filter((c) => c.object_ref === subject.object_ref);
  const elsewhere = applied.filter((c) => c.object_ref !== subject.object_ref);
  const after = { ...before, ...Object.fromEntries(onSubject.map((c) => [c.field, c.after])) };
  return (
    <section aria-labelledby="crm-heading">
      <h2 id="crm-heading">The CRM record</h2>
      <p role="status">{summary(decision, changes.length)}</p>
      <ValueTable
        caption={subject.object_ref}
        columns={["Before", decision === null ? "Now" : "After"]}
        before={before}
        after={after}
      />
      {elsewhere.map((change) => (
        <div key={change.object_ref + change.field} className="body">
          <strong>
            New: <Visible text={change.object_ref} />
          </strong>
          <br />
          <Visible text={change.after ?? "(empty)"} />
        </div>
      ))}
    </section>
  );
}

function summary(decision: Decision | null, changes: number): string {
  if (decision === null) return "Nothing has changed. Only an approval can change it.";
  if (decision === "rejected" || changes === 0) return "The CRM did not change.";
  return changes === 1 ? "1 field changed." : `${changes} fields changed.`;
}
