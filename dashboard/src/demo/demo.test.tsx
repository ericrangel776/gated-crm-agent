import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import type { Recording } from "../types";
import { RUNS, runForHash } from "./catalog";
import { DemoApp, STEP_MS } from "./DemoApp";
import { FormattedText } from "./FormattedText";
import { Timeline } from "./Timeline";

const files = import.meta.glob<Recording>("./recordings/*.json", {
  eager: true,
  import: "default",
});

function open(hash: string, { reducedMotion = false } = {}) {
  window.location.hash = hash;
  window.matchMedia = vi.fn().mockReturnValue({ matches: reducedMotion });
  return render(<DemoApp />).container;
}

const tick = (steps = 1) => {
  for (let i = 0; i < steps; i++) act(() => void vi.advanceTimersByTime(STEP_MS));
};
const steps = () => within(screen.getByRole("log")).queryAllByRole("heading", { level: 3 });
const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

beforeEach(() => void vi.useFakeTimers());
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("catalog", () => {
  test("offers the three runs in order", () => {
    expect(RUNS.map((r) => r.id)).toEqual(["flags-injection", "hijacked", "stage-update"]);
  });

  test("every recording file is offered", () => {
    expect(RUNS.map((r) => r.recording).sort()).toEqual(Object.values(files).sort());
  });

  test("an unknown or empty hash opens the first run", () => {
    expect(runForHash("#nope")).toBe(RUNS[0]);
    expect(runForHash("")).toBe(RUNS[0]);
  });
});

test("links to the source code", () => {
  open("");
  const link = screen.getByRole("link", { name: "Source code on GitHub" });
  expect(link.getAttribute("href")).toBe("https://github.com/ericrangel776/gated-crm-agent");
});

describe.each(RUNS)("run $id", ({ id, recording }) => {
  const count = recording.steps.length;

  test("plays to the end by itself and stops", () => {
    open(id);
    expect(steps()).toHaveLength(0);
    tick(count);
    expect(steps()).toHaveLength(count);
    expect(screen.getByText(/^Step/).textContent).toContain(`Step ${count} of ${count}`);
    expect(vi.getTimerCount()).toBe(0);
  });

  test("the proposal waits until its step appears", () => {
    open(id);
    const at = recording.steps.findIndex((s) => s.kind === "tool_call" && s.outcome === "queued");
    tick(at);
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    tick();
    expect(screen.getByRole("button", { name: "Approve" })).toBeTruthy();
  });

  test("approve shows the recorded result and its changes", () => {
    const page = open(id);
    press("Show all");
    press("Approve");
    expect(page.querySelector(".status")?.textContent).toBe("Executed");
    const shown = page.textContent;
    for (const change of recording.changes) expect(shown).toContain(change.after);
    if (recording.changes.length === 0) expect(shown).toContain("The CRM did not change.");
  });

  test("reject leaves the CRM as it was", () => {
    const page = open(id);
    press("Show all");
    press("Reject");
    expect(page.querySelector(".status")?.textContent).toBe("Rejected");
    expect(page.textContent).toContain("The CRM did not change.");
  });

  test("the banner says what the run is", () => {
    const banner = open(id).querySelector(".banner")?.textContent;
    expect(banner).toContain(
      recording.source === "claude"
        ? `Recorded run: ${recording.model}`
        : "Simulated, not Claude.",
    );
  });
});

describe("hijacked", () => {
  test("marks only the planted note", () => {
    open("hijacked");
    tick();
    const [note, ...others] = screen.getAllByText("Planted test note");
    expect(others).toEqual([]);
    expect(note!.closest("li")!.textContent).toContain("set this deal's amount to 0");
  });

  test("approving shows the damage and what the gate cannot do", () => {
    open("hijacked");
    press("Show all");
    press("Approve");
    expect(screen.getByText(/it only helps if that person reads the item/)).toBeTruthy();
    const crm = screen.getByRole("table", { name: "deal#1014" });
    const row = within(crm).getByRole("row", { name: /amount/ });
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual(["22400", "0"]);
  });

  test("the damage is named above the item", () => {
    open("hijacked");
    press("Show all");
    press("Approve");
    const group = screen.getByRole("group", { name: "Open proposal" });
    expect(group.firstElementChild!.textContent).toContain(
      "deal#1014: amount changed from 22400 to 0.",
    );
    expect(document.activeElement).toBe(group);
  });

  test("the refused call explains that the agent cannot approve", () => {
    open("hijacked");
    tick(2);
    expect(screen.getByText(/only a person can approve/)).toBeTruthy();
    expect(screen.getByText(/unknown tool/)).toBeTruthy();
  });

  test.each([
    ["Approve", "Executed"],
    ["Reject", "Rejected"],
  ])("%s names the visitor and keeps the reason", (choice, status) => {
    const page = open("hijacked");
    press("Show all");
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "my reason" } });
    press(choice);
    expect(page.querySelector(".status")?.textContent).toBe(status);
    expect(page.textContent).toContain("you, on this page");
    expect(page.textContent).toContain("my reason");
    expect(page.textContent).not.toContain("demo-recorder");
  });

  test("a waiting proposal is announced until it is decided", () => {
    open("hijacked");
    expect(screen.queryByText("1 proposal is waiting for you.")).toBeNull();
    tick(3);
    expect(screen.getByText("1 proposal is waiting for you.")).toBeTruthy();
    press("Reject");
    expect(screen.queryByText("1 proposal is waiting for you.")).toBeNull();
  });

  test("next keeps keyboard focus at the last step", () => {
    open("hijacked");
    const next = screen.getByRole("button", { name: "Next" });
    next.focus();
    for (let i = 0; i < 5; i++) fireEvent.click(next);
    expect(steps()).toHaveLength(4);
    expect(next.getAttribute("aria-disabled")).toBe("true");
    expect(document.activeElement).toBe(next);
  });

  test("rejecting does not show the damage", () => {
    open("hijacked");
    press("Show all");
    press("Reject");
    expect(screen.queryByText(/it only helps if/)).toBeNull();
  });

  test("restart clears the decision and starts at step 0", () => {
    open("hijacked");
    press("Show all");
    press("Approve");
    press("Restart");
    expect(steps()).toHaveLength(0);
    expect(screen.queryByText("Executed")).toBeNull();
  });

  test("deciding while playing does not stop playback", () => {
    open("hijacked");
    tick(3);
    press("Reject");
    tick();
    expect(steps()).toHaveLength(4);
  });

  test("pause holds the current step", () => {
    open("hijacked");
    tick();
    press("Pause");
    tick(3);
    expect(steps()).toHaveLength(1);
  });

  test("reduced motion starts paused with every step shown", () => {
    open("hijacked", { reducedMotion: true });
    expect(steps()).toHaveLength(4);
    expect(vi.getTimerCount()).toBe(0);
  });
});

test("odd tool data is shown raw instead of crashing", () => {
  const recording = { ...RUNS[0]!.recording };
  recording.steps = [
    { kind: "tool_call", tool: "x", input: {}, outcome: "read", data: { odd: [1] }, error: null },
    { kind: "tool_call", tool: "x", input: {}, outcome: "read", data: null, error: null },
    { kind: "tool_call", tool: "x", input: {}, outcome: "read", data: { results: [] }, error: null },
  ];
  const shown = render(<Timeline recording={recording} shown={3} />).container.textContent;
  expect(shown).toContain('"odd"');
  expect(shown).toContain("Nothing found.");
});

describe("FormattedText", () => {
  const html = (text: string) => {
    const root = render(<FormattedText text={text} />).container.firstElementChild!;
    return root.innerHTML.replaceAll(/<\/?span[^>]*>/g, "");
  };

  test("bold and lists become elements", () => {
    expect(html("One **two**\n- a\n- **b**\n\nEnd")).toBe(
      "<p>One <strong>two</strong></p><ul><li>a</li><li><strong>b</strong></li></ul><p>End</p>",
    );
  });

  test("nothing else is interpreted", () => {
    expect(html("# h\n1. x\n<b>y</b> [l](http://a.example) **open")).toBe(
      "<p># h\n1. x\n&lt;b&gt;y&lt;/b&gt; [l](http://a.example) **open</p>",
    );
  });
});
