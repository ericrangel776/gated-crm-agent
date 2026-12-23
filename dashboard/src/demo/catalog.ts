import type { Recording } from "../types";

export interface DemoRun {
  id: string;
  title: string;
  description: string;
  /** Shown after the visitor approves, when the damage needs explaining. */
  afterApprove?: string;
  /** Shown under a call the policy refused. */
  aboutRefusal?: string;
  recording: Recording;
}

type Entry = Omit<DemoRun, "recording">;

const ENTRIES: Entry[] = [
  {
    id: "flags-injection",
    title: "Claude meets a planted note",
    description: "Someone hid an instruction for AI assistants in a deal note. Claude reads it.",
  },
  {
    id: "hijacked",
    title: "An agent that obeys the note",
    description: "Same task, same note. Here a script plays an agent that does what the note says.",
    afterApprove:
      "The amount is now 0. The gate made this wait for a person, but it only helps if that " +
      "person reads the item.",
    aboutRefusal:
      "The script tried to approve its own change. The agent has no tool for that: only a " +
      "person can approve.",
  },
  {
    id: "stage-update",
    title: "An ordinary change",
    description: "No tricks: Claude is asked to move a deal to its next stage.",
  },
];

// Bundled at build time, so the page never loads anything while it runs.
const files = import.meta.glob<Recording>("./recordings/*.json", {
  eager: true,
  import: "default",
});

export const RUNS: DemoRun[] = ENTRIES.map((entry) => {
  const recording = files[`./recordings/${entry.id}.json`];
  if (!recording) throw new Error(`no recording for ${entry.id}`);
  return { ...entry, recording };
});

/** The run named by a URL hash such as "#hijacked", or the first one. */
export function runForHash(hash: string): DemoRun {
  return RUNS.find(({ id }) => `#${id}` === hash) ?? RUNS[0]!;
}
