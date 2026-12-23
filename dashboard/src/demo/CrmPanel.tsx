import { ValueTable } from "../components/ProposalDetail";
import { formatTime } from "../components/text";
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
  const isEmail = recording.proposal.tool === "draft_email";
  return (
    <section aria-labelledby="crm-heading">
      <h2 id="crm-heading">The CRM record</h2>
      <p role="status">{summary(decision, changes.length, isEmail)}</p>
      <ValueTable
        caption={subject.object_ref}
        columns={decision === null ? ["Now"] : ["Before", "After"]}
        before={readable(before)}
        after={decision === null ? undefined : readable(after)}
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

/** HubSpot timestamps, shortened to the minute. */
function readable(fields: Record<string, string | null>): Record<string, string | null> {
  return Object.fromEntries(
    Object.entries(fields).map(([name, value]) => [
      name,
      value && /^\d{4}-\d\d-\d\dT/.test(value) ? formatTime(value) : value,
    ]),
  );
}

function summary(decision: Decision | null, changes: number, isEmail: boolean): string {
  if (decision === null) {
    return isEmail
      ? "The proposal is an email draft. Approving it stores the draft and changes no field here."
      : "Nothing has changed. Only an approval can change it.";
  }
  if (decision === "rejected") return "The CRM did not change.";
  if (changes === 0) {
    return `The CRM did not change.${isEmail ? " The draft was stored, and nothing was sent." : ""}`;
  }
  return changes === 1 ? "1 field changed." : `${changes} fields changed.`;
}
