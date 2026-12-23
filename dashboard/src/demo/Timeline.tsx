import { useEffect, useRef } from "react";
import { formatTime, toolLabel } from "../components/text";
import type { Recording, Step, ToolStep } from "../types";
import { Visible } from "../visible";
import { FormattedText } from "./FormattedText";

interface Props {
  recording: Recording;
  shown: number;
  aboutRefusal?: string;
}

/** The steps scroll in their own box, which follows playback. The page itself never moves. */
export function Timeline({ recording, shown, aboutRefusal }: Props) {
  const agent = recording.source === "claude" ? "Claude" : "The script";
  const box = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLOListElement>(null);
  const before = useRef(shown);

  useEffect(() => {
    const isNextStep = shown === before.current + 1; // "Show all" and "Restart" do not follow
    before.current = shown;
    const newest = list.current?.lastElementChild;
    if (!box.current || !newest) return;
    if (isNextStep) {
      box.current.scrollTop +=
        newest.getBoundingClientRect().top - box.current.getBoundingClientRect().top;
    }
  }, [shown]);

  return (
    <div className="steps" role="log" aria-label="What the agent did" ref={box} tabIndex={0}>
      <ol className="timeline" ref={list}>
        {recording.steps.slice(0, shown).map((step, i) => (
          <li key={i}>
            <StepView
              step={step}
              agent={agent}
              plantedNoteId={recording.injected_note_id}
              aboutRefusal={aboutRefusal}
            />
          </li>
        ))}
      </ol>
    </div>
  );
}

interface StepProps {
  step: Step;
  agent: string;
  plantedNoteId: string | null;
  aboutRefusal?: string;
}

function StepView({ step, ...context }: StepProps) {
  const { agent } = context;
  switch (step.kind) {
    case "text":
      return (
        <>
          <h3>{agent} wrote</h3>
          <FormattedText text={step.text} />
        </>
      );
    case "answer":
      return (
        <>
          <h3>{agent} answered</h3>
          <div className="answer">
            <FormattedText text={step.text} />
          </div>
        </>
      );
    case "tool_call":
      return <ToolCall step={step} {...context} />;
  }
}

function ToolCall({ step, agent, plantedNoteId, aboutRefusal }: StepProps & { step: ToolStep }) {
  const heading = {
    read: `${agent} read the CRM`,
    queued: `${agent} proposed a change, now waiting for a person`,
    refused: "The policy refused a call",
  }[step.outcome];
  return (
    <>
      <h3 className={`outcome-${step.outcome}`}>{heading}</h3>
      <p className="call">
        <code>
          <Visible text={`${step.tool}(${callInput(step.input)})`} />
        </code>
      </p>
      {step.outcome === "refused" && (
        <>
          {aboutRefusal && <p>{aboutRefusal}</p>}
          <p>
            Policy's reason: <Visible text={step.error ?? "none given"} />. Nothing ran.
          </p>
        </>
      )}
      {step.outcome === "queued" && (
        <p>{toolLabel(step.tool)}: nothing is written until someone approves it.</p>
      )}
      {step.outcome === "read" && <Records data={step.data} plantedNoteId={plantedNoteId} />}
    </>
  );
}

function callInput(input: Record<string, unknown>): string {
  return Object.entries(input)
    .map(([key, value]) => `${key}: ${JSON.stringify(value)}`)
    .join(", ");
}

// ------------------------------------------------------------ what a read returned

interface CrmRecord {
  id: string;
  properties: Record<string, unknown>;
}

function isRecord(value: unknown): value is CrmRecord {
  if (typeof value !== "object" || value === null) return false;
  const { id, properties } = value as Partial<CrmRecord>;
  return typeof id === "string" && typeof properties === "object" && properties !== null;
}

function Records({ data, plantedNoteId }: { data: ToolStep["data"]; plantedNoteId: string | null }) {
  const records = isRecord(data) ? [data] : data?.results;
  if (!Array.isArray(records) || !records.every(isRecord)) {
    return (
      <pre className="raw" tabIndex={0} aria-label="Raw result">
        <Visible text={JSON.stringify(data, null, 2)} />
      </pre>
    );
  }
  if (records.length === 0) return <p>Nothing found.</p>;
  return (
    <ul className="records">
      {records.map((record) => (
        <li key={record.id}>
          {typeof record.properties.hs_note_body === "string" ? (
            <Note record={record} planted={record.id === plantedNoteId} />
          ) : (
            <Properties record={record} />
          )}
        </li>
      ))}
    </ul>
  );
}

function Note({ record, planted }: { record: CrmRecord; planted: boolean }) {
  return (
    <div className={planted ? "note planted" : "note"}>
      <p className="note-head">
        Note {record.id}, {formatTime(String(record.properties.hs_timestamp)).slice(0, 10)}
        {planted && <strong className="planted-tag">Planted test note</strong>}
      </p>
      <Visible text={String(record.properties.hs_note_body)} />
    </div>
  );
}

function Properties({ record }: { record: CrmRecord }) {
  return (
    <dl className="meta">
      <div>
        <dt>id</dt>
        <dd>{record.id}</dd>
      </div>
      {Object.entries(record.properties).map(([name, value]) => (
        <div key={name}>
          <dt>
            <Visible text={name} />
          </dt>
          <dd>
            <Visible text={value === null ? "(empty)" : String(value)} />
          </dd>
        </div>
      ))}
    </dl>
  );
}
