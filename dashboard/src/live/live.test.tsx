import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { approval, email, note } from "../testing";
import type { Approval } from "../types";
import { decide, getApproval, listPending } from "./api";
import { LiveApp, REFRESH_MS } from "./LiveApp";

type Reply = { status?: number; body?: unknown } | Error | Promise<Response>;

const http = (status: number, body?: unknown) =>
  new Response(body === undefined ? "" : JSON.stringify(body), { status });

/** A fake approvals API. Each route plays its replies in order and then repeats the last one. */
class FakeApi {
  requests: { method: string; url: string; headers: Record<string, string>; body: unknown }[] = [];
  list: Reply[] = [{ body: { results: [approval()] } }];
  get: Reply[] = [];
  post: Reply[] = [];

  fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    this.requests.push({
      method,
      url,
      headers: (init.headers ?? {}) as Record<string, string>,
      body: init.body ? JSON.parse(init.body as string) : undefined,
    });
    const route = method === "POST" ? this.post : url.includes("?") ? this.list : this.get;
    const reply = route.length > 1 ? route.shift()! : route[0];
    if (!reply) throw new Error(`no reply for ${method} ${url}`);
    if (reply instanceof Error) throw reply;
    if (reply instanceof Promise) return reply;
    return http(reply.status ?? 200, reply.body);
  });

  posts = () => this.requests.filter((r) => r.method === "POST");
}

let api: FakeApi;

beforeEach(() => {
  vi.useFakeTimers();
  api = new FakeApi();
  vi.stubGlobal("fetch", api.fetch);
  localStorage.clear();
  localStorage.setItem("approver", "Eric");
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const wait = (ms = 0) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const press = async (name: string | RegExp) => {
  fireEvent.click(screen.getByRole("button", { name }));
  await wait();
};
const button = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name });
const text = () => document.body.textContent;
const status = () => document.querySelector(".status")?.textContent;

async function start() {
  render(<LiveApp />);
  await wait();
}

async function openFirst() {
  await start();
  await press(/Update deal/);
}

const executed = (changes: Partial<Approval> = {}) =>
  approval({ status: "executed", version: 4, decided_by: "Eric", ...changes });

describe("api", () => {
  test("listPending asks for the API's maximum", async () => {
    await listPending();
    expect(api.requests[0]!.url).toBe("/api/approvals?status=pending&limit=100");
  });

  test("decide sends the version, the reason and the approver", async () => {
    api.post = [{ body: executed() }];
    await decide("A1", "approved", { expected_version: 1, reason: "ok" }, "Eric");
    expect(api.posts()).toMatchObject([
      {
        url: "/api/approvals/A1/approve",
        headers: { "X-Approver": "Eric" },
        body: { expected_version: 1, reason: "ok" },
      },
    ]);
  });

  test("an id cannot change the path", async () => {
    api.get = [{ body: approval() }];
    await getApproval("../x?y");
    expect(api.requests[0]!.url).toBe("/api/approvals/..%2Fx%3Fy");
  });

  test.each([{ body: { odd: true } }, { body: { results: [{}] } }, { body: undefined }])(
    "an unexpected list is an error: %o",
    async (reply) => {
      api.list = [reply];
      await expect(listPending()).rejects.toThrow("unexpected reply");
    },
  );
});

describe("queue", () => {
  test("empty queue says so", async () => {
    api.list = [{ body: { results: [] } }];
    await start();
    expect(text()).toContain("Nothing is waiting for approval.");
  });

  test("refreshes every 5 seconds", async () => {
    await start();
    await wait(REFRESH_MS);
    await wait(REFRESH_MS);
    expect(api.requests).toHaveLength(3);
  });

  test("refresh button reloads now", async () => {
    await start();
    await press("Refresh");
    expect(api.requests).toHaveLength(2);
  });

  test("a refresh keeps the open item and the typed reason", async () => {
    api.list = [{ body: { results: [approval()] } }, { body: { results: [] } }];
    await openFirst();
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "because" } });
    await wait(REFRESH_MS);
    expect(text()).toContain("Nothing is waiting for approval.");
    expect(text()).toContain("run#R1");
    expect(screen.getByLabelText<HTMLTextAreaElement>(/Reason/).value).toBe("because");
  });

  test("a full page says it is only the oldest 100", async () => {
    const results = Array.from({ length: 100 }, (_, i) => approval({ approval_id: `A${i}` }));
    api.list = [{ body: { results } }];
    await start();
    expect(text()).toContain("Showing the oldest 100.");
  });

  test("API down: reason shown, old list kept, decisions off until a refresh works", async () => {
    const list = { body: { results: [approval()] } };
    api.list = [
      list,
      { status: 503, body: { detail: "approval store unavailable" } },
      new TypeError("Failed to fetch"),
      list,
    ];
    await openFirst();
    expect(button("Approve").disabled).toBe(false);
    await wait(REFRESH_MS);
    expect(text()).toContain("approval store unavailable");
    expect(text()).toContain("This list is old");
    expect(screen.getByRole("button", { name: /Update deal/ })).toBeTruthy();
    expect(button("Approve").disabled).toBe(true);
    await wait(REFRESH_MS);
    expect(text()).toContain("could not be reached");
    await wait(REFRESH_MS);
    expect(text()).not.toContain("Could not refresh");
    expect(button("Approve").disabled).toBe(false);
  });

  test("an error without a reason points at the stack", async () => {
    api.list = [{ status: 502 }];
    await start();
    expect(text()).toContain("HTTP 502. Is the Docker stack running?");
  });

  test("API down from the start does not claim the queue is empty", async () => {
    api.list = [new TypeError("Failed to fetch")];
    await start();
    expect(text()).toContain("The queue has not loaded.");
    expect(text()).not.toContain("Nothing is waiting");
  });
});

describe("name", () => {
  test.each(["", "   ", "José"])("%j cannot decide", async (name) => {
    localStorage.setItem("approver", name);
    await openFirst();
    expect(button("Approve").disabled).toBe(true);
    expect(text()).toContain("Enter your name to decide");
  });

  test("a new name is saved and sent trimmed", async () => {
    localStorage.clear();
    api.post = [{ body: executed() }];
    await openFirst();
    fireEvent.change(screen.getByLabelText("Your name"), { target: { value: " Ana " } });
    await press("Approve");
    expect(api.posts()[0]!.headers["X-Approver"]).toBe("Ana");
    expect(localStorage.getItem("approver")).toBe(" Ana ");
  });
});

describe("deciding", () => {
  test("approve shows the outcome and refreshes the queue", async () => {
    api.list = [{ body: { results: [approval()] } }, { body: { results: [] } }];
    api.post = [{ body: executed() }];
    await openFirst();
    await press("Approve");
    expect(status()).toBe("Executed");
    expect(text()).toContain("Nothing is waiting for approval.");
  });

  test("reject uses the reject route", async () => {
    api.post = [{ body: approval({ status: "rejected", version: 2 }) }];
    await openFirst();
    await press("Reject");
    expect(api.posts()[0]!.url).toBe("/api/approvals/A1/reject");
    expect(status()).toBe("Rejected");
  });

  test("a double click sends one request, and buttons are off while it runs", async () => {
    let answer!: (r: Response) => void;
    api.post = [new Promise<Response>((resolve) => (answer = resolve))];
    await openFirst();
    fireEvent.click(button("Approve"));
    fireEvent.click(button("Approve"));
    await wait();
    expect(button("Approve").disabled && button("Reject").disabled).toBe(true);
    answer(http(200, executed()));
    await wait();
    expect(api.posts()).toHaveLength(1);
    expect(status()).toBe("Executed");
  });

  test("a refresh sent before the decision cannot bring the item back", async () => {
    let answer!: (r: Response) => void;
    api.list = [
      { body: { results: [approval()] } },
      new Promise<Response>((resolve) => (answer = resolve)),
      { body: { results: [] } },
    ];
    api.post = [{ body: executed() }];
    await openFirst();
    fireEvent.click(button("Refresh"));
    await press("Approve");
    answer(http(200, { results: [approval()] }));
    await wait();
    expect(text()).toContain("Nothing is waiting for approval.");
  });

  test("409 shows the current item and does not retry", async () => {
    api.post = [
      { status: 409, body: { approval: approval({ status: "rejected", decided_by: "Ana" }) } },
    ];
    await openFirst();
    await press("Approve");
    expect(text()).toContain("Someone else decided this, or it changed.");
    expect(status()).toBe("Rejected");
    expect(text()).toContain("Ana");
    expect(api.posts()).toHaveLength(1);
  });

  test("409 for an item that is gone goes back to the queue", async () => {
    api.post = [{ status: 409, body: { approval: null } }];
    await openFirst();
    await press("Approve");
    expect(text()).toContain("This item no longer exists.");
    expect(status()).toBeUndefined();
  });

  test("404 goes back to the queue", async () => {
    api.post = [{ status: 404, body: { detail: "approval not found" } }];
    await openFirst();
    await press("Approve");
    expect(text()).toContain("This item no longer exists.");
    expect(status()).toBeUndefined();
  });

  test("a refused request says it was not decided", async () => {
    api.post = [{ status: 422, body: { detail: [{ msg: "bad" }] } }];
    await openFirst();
    await press("Approve");
    expect(text()).toContain("Not decided. HTTP 422");
    expect(status()).toBe("Pending");
  });

  test.each<[string, Reply]>([
    ["a lost connection", new TypeError("Failed to fetch")],
    ["a timeout", new DOMException("timed out", "TimeoutError")],
    ["503", { status: 503, body: { detail: "approval store unavailable" } }],
    ["an unreadable reply", { status: 200 }],
  ])("%s after Approve shows the item's real status, without a retry", async (_, reply) => {
    api.post = [reply];
    api.get = [{ body: executed() }];
    await openFirst();
    await press("Approve");
    expect(text()).toContain("the item was decided");
    expect(status()).toBe("Executed");
    expect(api.posts()).toHaveLength(1);
  });

  test("a failed request on a still pending item says it was not recorded", async () => {
    api.post = [new TypeError("Failed to fetch")];
    api.get = [{ body: approval() }];
    await openFirst();
    await press("Approve");
    expect(text()).toContain("still pending");
    expect(button("Approve").disabled).toBe(false);
  });

  test("while the result is unknown, decisions stay off until a check works", async () => {
    api.post = [new TypeError("Failed to fetch")];
    api.get = [new TypeError("Failed to fetch"), { body: executed() }];
    await openFirst();
    await press("Approve");
    expect(text()).toContain("The result is unknown");
    expect(button("Approve").disabled).toBe(true);
    await press("Check again");
    expect(status()).toBe("Executed");
    expect(api.posts()).toHaveLength(1);
  });

  test("a decision that is not confirmed as written says so", async () => {
    api.post = [{ status: 503 }];
    api.get = [{ body: approval({ status: "executing" }) }];
    await openFirst();
    await press("Approve");
    expect(text()).toContain("Decided, but not confirmed as written.");
  });

  test("a stale deal shows what changed", async () => {
    api.post = [
      {
        body: approval({
          status: "failed",
          reason: "stale: deal changed since proposal",
          result: { current_then: { amount: "22400" }, current_now: { amount: "9999" } },
        }),
      },
    ];
    await openFirst();
    await press("Approve");
    expect(text()).toContain("stale: deal changed since proposal");
    expect(text()).toContain("9999");
  });

  test("back to list returns to the open row, then to the next one once it is decided", async () => {
    const rows = [approval(), note({ approval_id: "A2" }), email({ approval_id: "A3" })];
    api.list = [{ body: { results: rows } }, { body: { results: [rows[0], rows[2]] } }];
    api.post = [{ body: note({ approval_id: "A2", status: "rejected" }) }];
    await start();
    await press(/Add note/);
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Open item");
    await press("Back to list");
    expect(document.activeElement?.textContent).toContain("Add note");
    await press("Reject");
    await press("Back to list");
    expect(document.activeElement?.textContent).toContain("Draft email");
  });

  test("a typed reason does not move to another item", async () => {
    api.list = [{ body: { results: [approval(), email({ approval_id: "A2" })] } }];
    await openFirst();
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "for the deal" } });
    await press(/Draft email/);
    expect(screen.getByLabelText<HTMLTextAreaElement>(/Reason/).value).toBe("");
  });
});
