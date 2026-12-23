import type { ReactNode } from "react";
import type { Approval } from "../types";
import { Visible } from "../visible";
import { StatusTag } from "./StatusTag";
import { formatTime, toolLabel } from "./text";

/** Everything a reviewer needs to decide. A payload is never shortened. */
export function ProposalDetail({ approval }: { approval: Approval }) {
  return (
    <article className="proposal">
      <header className="proposal-head">
        <h3>
          <Visible text={toolLabel(approval.tool)} />
        </h3>
        <StatusTag status={approval.status} />
      </header>
      <Payload approval={approval} />
      <dl className="meta">
        <Item name="Target" value={approval.object_ref ?? "none"} />
        <Item name="Run" value={approval.run_id} />
        <Item name="Requested by" value={approval.requested_by} />
        <Item name="Time" value={formatTime(approval.created_at)} />
      </dl>
      {approval.status !== "pending" && <Outcome approval={approval} />}
    </article>
  );
}

function Item({ name, value }: { name: string; value: string }) {
  return (
    <div>
      <dt>{name}</dt>
      <dd>
        <Visible text={value} />
      </dd>
    </div>
  );
}

// ------------------------------------------------------------ payloads

type Fields = Record<string, unknown>;

/** The view for this tool, or the raw JSON if anything about the payload is unexpected: a view
 * that skipped an unknown key would hide it from the reviewer. */
function Payload({ approval }: { approval: Approval }) {
  return knownPayload(approval) ?? <RawJson value={approval.payload} />;
}

function knownPayload({ tool, payload, object_ref, status }: Approval): ReactNode | null {
  if (!isFields(payload)) return null;
  switch (tool) {
    case "propose_deal_update": {
      const { deal_id, proposed, current } = payload;
      if (!hasOnly(payload, ["deal_id", "proposed", "current"])) return null;
      if (object_ref !== `deal#${String(deal_id)}`) return null;
      if (!isTextFields(proposed) || !isTextFields(current)) return null;
      if (!sameKeys(proposed, current) || Object.keys(proposed).length === 0) return null;
      return (
        <ValueTable
          caption="Proposed change"
          columns={[status === "pending" ? "Current value" : "Value when proposed", "Proposed value"]}
          before={current}
          after={proposed}
        />
      );
    }
    case "propose_note": {
      const { body, deal_id, contact_id } = payload;
      if (!hasOnly(payload, ["body"], ["deal_id", "contact_id"]) || !isText(body)) return null;
      const targets = [
        ...(deal_id === undefined ? [] : [`deal#${String(deal_id)}`]),
        ...(contact_id === undefined ? [] : [`contact#${String(contact_id)}`]),
      ];
      if (object_ref !== targets[0]) return null;
      return (
        <>
          <dl className="letter">
            <Item name="Note on" value={targets.join(" and ")} />
          </dl>
          <Body text={body} />
        </>
      );
    }
    case "draft_email": {
      const { contact_id, to, subject, body } = payload;
      if (!hasOnly(payload, ["contact_id", "to", "subject", "body"])) return null;
      if (object_ref !== `contact#${String(contact_id)}`) return null;
      if (!isText(to) || !isText(subject) || !isText(body)) return null;
      return (
        <>
          <dl className="letter">
            <Item name="To" value={to} />
            <Item name="Subject" value={subject} />
          </dl>
          <Body text={body} />
          <p className="hint">Approving does not send this email.</p>
        </>
      );
    }
    default:
      return null;
  }
}

function Body({ text }: { text: string }) {
  return (
    <div className="body">
      <Visible text={text} />
    </div>
  );
}

function RawJson({ value }: { value: unknown }) {
  return (
    <pre className="raw" tabIndex={0} aria-label="Raw payload">
      <Visible text={JSON.stringify(value, null, 2) ?? "undefined"} />
    </pre>
  );
}

interface TableProps {
  caption: string;
  columns: [string] | [string, string];
  before: Record<string, string | null>;
  after?: Record<string, string | null>; // goes with the second column
}

export function ValueTable({ caption, columns, before, after }: TableProps) {
  return (
    <table className="values">
      <caption>{caption}</caption>
      <thead>
        <tr>
          <th scope="col">Field</th>
          {columns.map((name) => (
            <th key={name} scope="col">
              {name}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {Object.keys(before).map((field) => (
          <tr key={field} className={after && before[field] !== after[field] ? "changed" : undefined}>
            <th scope="row">
              <Visible text={field} />
            </th>
            <td>
              <Value value={before[field]} />
            </td>
            {after && (
              <td>
                <Value value={after[field]} />
              </td>
            )}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Value({ value }: { value: string | null | undefined }) {
  return value == null || value === "" ? (
    <span className="none">(empty)</span>
  ) : (
    <Visible text={value} />
  );
}

// ------------------------------------------------------------ outcome

function Outcome({ approval }: { approval: Approval }) {
  const { status, reason, result, decided_by, decided_at } = approval;
  const then = result?.current_then;
  const now = result?.current_now;
  return (
    <section className="outcome">
      <h4>Outcome</h4>
      <p>{OUTCOMES[status] ?? "This status is not known to this page."}</p>
      {status === "executed" && approval.tool === "draft_email" && (
        <p>The draft was stored for a person to send. Nothing was sent.</p>
      )}
      {isTextFields(then) && isTextFields(now) && (
        <ValueTable
          caption="The deal changed since the proposal"
          columns={["When proposed", "When approved"]}
          before={then}
          after={now}
        />
      )}
      <dl className="meta">
        {reason && <Item name="Reason" value={reason} />}
        {decided_by && <Item name="Decided by" value={decided_by} />}
        {decided_at && <Item name="Decided at" value={formatTime(decided_at)} />}
      </dl>
    </section>
  );
}

const UNCONFIRMED = "Decided, but not confirmed as written. Check HubSpot before proposing again.";

const OUTCOMES: Partial<Record<string, string>> = {
  rejected: "Rejected. Nothing was written.",
  executed: "Approved and carried out.",
  failed: "Approved, but it did not complete.",
  approved: UNCONFIRMED,
  executing: UNCONFIRMED,
};

// ------------------------------------------------------------ shape checks

function isText(value: unknown): value is string {
  return typeof value === "string";
}

function isFields(value: unknown): value is Fields {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isTextFields(value: unknown): value is Record<string, string | null> {
  return isFields(value) && Object.values(value).every((v) => v === null || isText(v));
}

function hasOnly(value: Fields, required: string[], optional: string[] = []): boolean {
  const known = [...required, ...optional];
  return (
    required.every((key) => Object.hasOwn(value, key)) &&
    Object.keys(value).every((key) => known.includes(key))
  );
}

function sameKeys(a: Fields, b: Fields): boolean {
  return hasOnly(a, Object.keys(b));
}
