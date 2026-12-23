import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { approval, email, note } from "../testing";
import type { Approval, ApprovalStatus } from "../types";
import { DecisionBar } from "./DecisionBar";
import { ProposalDetail } from "./ProposalDetail";
import { QueueList } from "./QueueList";

afterEach(cleanup);

describe("QueueList", () => {
  test("an empty queue says so", () => {
    render(<QueueList items={[]} selectedId={null} onSelect={() => {}} />);
    expect(screen.getByText("Nothing is waiting for approval.")).toBeTruthy();
  });

  test("choosing an item reports its id", () => {
    const onSelect = vi.fn();
    const items = [approval(), email({ approval_id: "A2" })];
    render(<QueueList items={items} selectedId={null} onSelect={onSelect} />);
    fireEvent.click(screen.getByRole("button", { name: /Draft email.*contact#2010/ }));
    expect(onSelect).toHaveBeenCalledWith("A2");
  });

  test.each<[string, Approval, string]>([
    ["a deal update", approval(), "amount: 22400 → 0"],
    ["an email", email(), "Dock parts"],
    ["a note", note(), "Call Hank."],
    ["an unknown payload", approval({ tool: "x", payload: { odd: 1 } }), "run#R1"],
    ["a null payload", approval({ payload: null as never }), "run#R1"],
    ["hidden characters", note({ payload: { body: "a\u202eb" } }), "aU+202Eb"],
  ])("the row tells %s apart", (_, item, summary) => {
    render(<QueueList items={[item]} selectedId={null} onSelect={() => {}} />);
    expect(screen.getByRole("button").textContent).toContain(summary);
  });

  test("the open item is marked for screen readers", () => {
    render(<QueueList items={[approval()]} selectedId="A1" onSelect={() => {}} />);
    expect(screen.getByRole("button").getAttribute("aria-current")).toBe("true");
  });
});

describe("ProposalDetail", () => {
  const show = (item: Approval) => render(<ProposalDetail approval={item} />).container;

  test("always shows target, run, requester and time", () => {
    const shown = show(approval()).textContent;
    for (const part of ["deal#1014", "run#R1", "agent:cli", "2026-12-22 10:05 UTC"]) {
      expect(shown).toContain(part);
    }
  });

  test("a deal update shows field, current and proposed value", () => {
    show(approval());
    const row = screen.getByRole("row", { name: /amount/ });
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual(["22400", "0"]);
  });

  test("an empty current value is named", () => {
    show(
      approval({
        payload: { deal_id: "1014", proposed: { amount: "5" }, current: { amount: null } },
      }),
    );
    expect(screen.getByText("(empty)")).toBeTruthy();
  });

  test("a long note is shown whole", () => {
    const body = "word ".repeat(1000).trim();
    expect(show(note({ payload: { body, deal_id: "1014" } })).textContent).toContain(body);
  });

  test("a note on a deal and a contact shows both", () => {
    const shown = show(note({ payload: { body: "x", deal_id: "1014", contact_id: "2010" } }));
    expect(shown.textContent).toContain("deal#1014");
    expect(shown.textContent).toContain("contact#2010");
  });

  test("an email shows recipient, subject, body and that it is not sent", () => {
    const shown = show(email()).textContent;
    for (const part of [
      "hank.morrison@northfork.example",
      "Dock parts",
      "Hello Hank",
      "Approving does not send this email.",
    ]) {
      expect(shown).toContain(part);
    }
  });

  test.each<[string, Partial<Approval>]>([
    ["an unknown tool", { tool: "merge_deals", payload: { surprise: "SEEN" } }],
    ["a missing key", { payload: { deal_id: "1014", surprise: "SEEN" } }],
    [
      "an extra key",
      { payload: { deal_id: "1014", proposed: {}, current: {}, surprise: "SEEN" } },
    ],
    [
      "different proposed and current keys",
      { payload: { deal_id: "1014", proposed: { SEEN: "1" }, current: { amount: "1" } } },
    ],
    [
      "a value of the wrong type",
      { payload: { deal_id: "1014", proposed: { a: { SEEN: 1 } }, current: { a: "1" } } },
    ],
    [
      "an update that changes nothing",
      { payload: { deal_id: "1014", proposed: {}, current: {} }, run_id: "SEEN" },
    ],
    ["a payload for another deal", { payload: { ...approval().payload, deal_id: "SEEN" } }],
    ["a null payload", { payload: null as never, run_id: "SEEN" }],
  ])("%s shows the raw payload", (_, changes) => {
    const shown = show(approval(changes));
    expect(shown.querySelector("pre")).toBeTruthy();
    expect(shown.textContent).toContain("SEEN");
  });

  test("hidden characters in a payload are marked", () => {
    const shown = show(email({ payload: { ...email().payload, subject: "a\u202eb" } }));
    expect(shown.textContent).toContain("aU+202Eb");
  });

  test("hidden characters in raw JSON are marked", () => {
    const shown = show(approval({ tool: "new", payload: { x: "a\u202eb" } }));
    expect(shown.textContent).toContain("aU+202Eb");
  });

  test("a pending item shows no outcome", () => {
    show(approval());
    expect(screen.queryByText("Outcome")).toBeNull();
  });

  test("a rejected item shows who decided and why", () => {
    const shown = show(
      approval({
        status: "rejected",
        decided_by: "Eric",
        decided_at: "2026-12-22T11:00:00.000Z",
        reason: "Wrong deal",
      }),
    ).textContent;
    for (const part of ["Rejected", "Eric", "2026-12-22 11:00 UTC", "Wrong deal"]) {
      expect(shown).toContain(part);
    }
  });

  test("a failed item shows its reason", () => {
    const failed = approval({ status: "failed", reason: "hubspot: RATE_LIMITS" });
    expect(show(failed).textContent).toContain("hubspot: RATE_LIMITS");
  });

  test("a stale deal shows the value then and now", () => {
    show(
      approval({
        status: "failed",
        reason: "stale: deal changed since proposal",
        result: { current_then: { amount: "22400" }, current_now: { amount: "9999" } },
      }),
    );
    const table = screen.getByRole("table", { name: /changed since/i });
    const row = within(table).getByRole("row", { name: /amount/ });
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual(["22400", "9999"]);
  });

  test.each<ApprovalStatus>(["approved", "executing"])("%s is reported as unconfirmed", (status) => {
    show(approval({ status }));
    expect(
      screen.getByText(
        "Decided, but not confirmed as written. Check HubSpot before proposing again.",
      ),
    ).toBeTruthy();
  });

  test("an executed email says nothing was sent", () => {
    expect(show(email({ status: "executed" })).textContent).toContain("Nothing was sent");
  });
});

describe("DecisionBar", () => {
  const bar = (item = approval(), busy = false) => {
    const onDecide = vi.fn();
    render(<DecisionBar approval={item} busy={busy} onDecide={onDecide} />);
    return onDecide;
  };

  test("approve without a reason sends null", () => {
    const onDecide = bar();
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(onDecide).toHaveBeenCalledExactlyOnceWith("approved", null);
  });

  test("reject sends the trimmed reason", () => {
    const onDecide = bar();
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "  no " } });
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(onDecide).toHaveBeenCalledExactlyOnceWith("rejected", "no");
  });

  test("both buttons are off while busy", () => {
    const onDecide = bar(approval(), true);
    for (const button of screen.getAllByRole("button")) fireEvent.click(button);
    expect(onDecide).not.toHaveBeenCalled();
  });

  test("a decided item cannot be decided again", () => {
    bar(approval({ status: "executed" }));
    expect(screen.queryByRole("button")).toBeNull();
  });
});
