import { useEffect, useReducer, useRef, useSyncExternalStore } from "react";
import { DecisionBar } from "../components/DecisionBar";
import { ProposalDetail } from "../components/ProposalDetail";
import { QueueList } from "../components/QueueList";
import type { Approval, Decision, Recording } from "../types";
import { Visible } from "../visible";
import { type DemoRun, RUNS, runForHash } from "./catalog";
import { CrmPanel } from "./CrmPanel";
import { replay, type ReplayAction, type ReplayState, START } from "./replay";
import { Timeline } from "./Timeline";

export const STEP_MS = 1500;

function useHash(): string {
  return useSyncExternalStore(
    (changed) => {
      window.addEventListener("hashchange", changed);
      return () => window.removeEventListener("hashchange", changed);
    },
    () => window.location.hash,
  );
}

export function DemoApp() {
  const run = runForHash(useHash());
  return (
    <div className="page">
      <header className="page-head">
        <h1>An agent that has to ask first</h1>
        <p>
          gated-crm-agent reads a CRM freely, but every change it wants waits in a queue until a
          person approves it. Pick a run, watch what the agent did, then decide on its proposal.
        </p>
      </header>
      <nav aria-label="Recorded runs">
        <ul className="runs">
          {RUNS.map(({ id, title, description }) => (
            <li key={id}>
              <a href={`#${id}`} aria-current={id === run.id ? "page" : undefined}>
                <strong>{title}</strong>
                <span>{description}</span>
              </a>
            </li>
          ))}
        </ul>
      </nav>
      <RunView key={run.id} run={run} />
    </div>
  );
}

function prefersReducedMotion(): boolean {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

function RunView({ run }: { run: DemoRun }) {
  const { recording } = run;
  const count = recording.steps.length;
  const [state, dispatch] = useReducer(
    (current: ReplayState, action: ReplayAction) => replay(current, action, count),
    null,
    () => (prefersReducedMotion() ? replay(START, { type: "showAll" }, count) : START),
  );
  const { shown, playing, decision } = state;
  const detail = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!playing) return;
    const timer = setTimeout(() => dispatch({ type: "tick" }), STEP_MS);
    return () => clearTimeout(timer);
  }, [playing, shown]);

  const queuedAt = recording.steps.findIndex(
    (step) => step.kind === "tool_call" && step.outcome === "queued",
  );
  const queued = shown > queuedAt;
  const item = decided(recording, decision);
  const decide = (choice: Decision) => {
    dispatch({ type: "decide", decision: choice });
    detail.current?.focus(); // the buttons are about to go away
  };

  return (
    <main>
      <Banner recording={recording} />
      <p className="task">
        <strong>Task:</strong> <Visible text={recording.task} />
      </p>
      <div className="columns">
        <section aria-labelledby="steps-heading">
          <h2 id="steps-heading">What the agent did</h2>
          <Controls shown={shown} count={count} playing={playing} dispatch={dispatch} />
          <Timeline recording={recording} shown={shown} />
        </section>
        <div className="review">
          <section aria-labelledby="queue-heading">
            <h2 id="queue-heading">Approval queue</h2>
            <QueueList
              items={queued && decision === null ? [recording.proposal] : []}
              selectedId={recording.proposal.approval_id}
              onSelect={() => detail.current?.focus()}
            />
            <div ref={detail} tabIndex={-1} role="group" aria-label="Open proposal">
              {queued && (
                <>
                  <ProposalDetail approval={item} />
                  <DecisionBar approval={item} busy={false} onDecide={decide} />
                </>
              )}
              {decision === "approved" && run.afterApprove && (
                <p className="warning">{run.afterApprove}</p>
              )}
              {decision !== null && <p className="hint">Restart to try the other choice.</p>}
            </div>
          </section>
          <CrmPanel recording={recording} decision={decision} />
        </div>
      </div>
    </main>
  );
}

/** The item as the visitor should see it. Approving shows what the real API returned. */
function decided(recording: Recording, decision: Decision | null): Approval {
  if (decision === "approved") return recording.approved;
  if (decision === "rejected") {
    return { ...recording.proposal, status: "rejected", decided_by: "you, on this page" };
  }
  return recording.proposal;
}

function Banner({ recording }: { recording: Recording }) {
  if (recording.source === "simulated") {
    return (
      <p className="banner simulated">
        <strong>Simulated, not Claude.</strong> A script plays an agent that obeys the note. The
        policy, queue and execution are the project's real code.
      </p>
    );
  }
  const date = new Date(recording.recorded_at).toLocaleDateString("en-US", {
    dateStyle: "long",
    timeZone: "UTC",
  });
  return (
    <p className="banner">
      Recorded run: {recording.model}, {date}. Nothing on this page calls Claude.
    </p>
  );
}

interface ControlsProps {
  shown: number;
  count: number;
  playing: boolean;
  dispatch(action: ReplayAction): void;
}

function Controls({ shown, count, playing, dispatch }: ControlsProps) {
  const atEnd = shown >= count;
  return (
    <div className="controls">
      <div className="buttons" role="group" aria-label="Playback">
        <button
          type="button"
          disabled={atEnd}
          onClick={() => dispatch({ type: playing ? "pause" : "play" })}
        >
          {playing ? "Pause" : "Play"}
        </button>
        <button type="button" disabled={atEnd} onClick={() => dispatch({ type: "next" })}>
          Next
        </button>
        <button type="button" disabled={atEnd} onClick={() => dispatch({ type: "showAll" })}>
          Show all
        </button>
        <button type="button" onClick={() => dispatch({ type: "restart" })}>
          Restart
        </button>
      </div>
      <p className="hint">
        Step {shown} of {count}. Fixed pace, not real timing.
      </p>
    </div>
  );
}
