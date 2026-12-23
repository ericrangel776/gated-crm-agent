import type { Approval, Decision } from "../types";

// The Vite dev server passes /api on to the approvals API (vite.config.ts).
const BASE = "/api/approvals";
export const PAGE_LIMIT = 100; // the API's maximum; it has no paging
const READ_TIMEOUT_MS = 10_000;
const DECIDE_TIMEOUT_MS = 30_000; // approving writes to HubSpot before it answers

export type DecideResult =
  | { kind: "done"; approval: Approval }
  | { kind: "conflict"; approval: Approval | null };

/** The API answered, but not with what was asked for. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }

  /** A 4xx refuses the request before anything happens. After any other failure the decision may
   * or may not have been carried out. */
  get refused(): boolean {
    return this.status >= 400 && this.status < 500;
  }
}

export async function listPending(): Promise<Approval[]> {
  const response = await fetch(`${BASE}?status=pending&limit=${PAGE_LIMIT}`, {
    signal: AbortSignal.timeout(READ_TIMEOUT_MS),
  });
  const body = await success(response);
  if (!isObject(body) || !Array.isArray(body.results) || !body.results.every(isApproval)) {
    throw new ApiError(response.status, "The approvals API sent an unexpected reply.");
  }
  return body.results;
}

export async function getApproval(id: string): Promise<Approval> {
  const response = await fetch(`${BASE}/${encodeURIComponent(id)}`, {
    signal: AbortSignal.timeout(READ_TIMEOUT_MS),
  });
  return approvalFrom(response, await success(response));
}

/** Never retried here or by any caller: the first request may have worked. */
export async function decide(
  id: string,
  decision: Decision,
  body: { expected_version: number; reason: string | null },
  approver: string,
): Promise<DecideResult> {
  const action = decision === "approved" ? "approve" : "reject";
  const response = await fetch(`${BASE}/${encodeURIComponent(id)}/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Approver": approver },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(DECIDE_TIMEOUT_MS),
  });
  if (response.status === 409) {
    const reply = await json(response);
    const current = isObject(reply) ? reply.approval : null;
    return { kind: "conflict", approval: isApproval(current) ? current : null };
  }
  return { kind: "done", approval: approvalFrom(response, await success(response)) };
}

// ------------------------------------------------------------ helpers

async function json(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    return undefined;
  }
}

async function success(response: Response): Promise<unknown> {
  const body = await json(response);
  if (response.ok) return body;
  if (isObject(body) && typeof body.detail === "string") {
    throw new ApiError(response.status, `HTTP ${response.status}: ${body.detail}.`);
  }
  // The dev server answers like this when nothing listens on port 8080.
  const hint = response.status >= 500 ? " Is the Docker stack running?" : "";
  throw new ApiError(response.status, `HTTP ${response.status}.${hint}`);
}

function approvalFrom(response: Response, body: unknown): Approval {
  if (!isApproval(body)) {
    throw new ApiError(response.status, "The approvals API sent an unexpected reply.");
  }
  return body;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isApproval(value: unknown): value is Approval {
  return (
    isObject(value) &&
    typeof value.approval_id === "string" &&
    typeof value.status === "string" &&
    typeof value.version === "number" &&
    typeof value.tool === "string"
  );
}
