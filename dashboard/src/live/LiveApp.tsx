import { useCallback, useEffect, useRef, useState } from "react";
import { DecisionBar } from "../components/DecisionBar";
import { ProposalDetail } from "../components/ProposalDetail";
import { QueueList } from "../components/QueueList";
import { reveal } from "../components/reveal";
import type { Approval, Decision } from "../types";
import { Visible } from "../visible";
import { ApiError, decide, getApproval, listPending, PAGE_LIMIT } from "./api";

export const REFRESH_MS = 5000;
const NAME_KEY = "approver";
const NAME_RULE = /^[\x20-\x7e]{1,64}$/; // agent/api.py _APPROVER

interface Queue {
  items: Approval[] | null; // null until the first load works
  loadedAt: string;
  error: string | null; // why the last refresh failed
}

function useQueue() {
  const [queue, setQueue] = useState<Queue>({ items: null, loadedAt: "", error: null });
  const latest = useRef(0);

  const refresh = useCallback(async () => {
    const request = ++latest.current;
    let update: Partial<Queue>;
    try {
      const items = await listPending();
      update = { items, loadedAt: new Date().toLocaleTimeString("en-US"), error: null };
    } catch (error) {
      update = { error: describe(error) };
    }
    // An older reply must not replace a newer one, or bring back an item just decided.
    if (request === latest.current) setQueue((queue) => ({ ...queue, ...update }));
  }, []);

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    // The wait starts after a reply, so a slow API never gets overlapping polls.
    const poll = async () => {
      await refresh();
      if (!stopped) timer = setTimeout(() => void poll(), REFRESH_MS);
    };
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [refresh]);

  return { queue, refresh };
}

function describe(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  return "The approvals API could not be reached.";
}

export function LiveApp() {
  const { queue, refresh } = useQueue();
  const [name, setName] = useState(() => localStorage.getItem(NAME_KEY) ?? "");
  const [open, setOpen] = useState<Approval | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // True while nobody knows whether the last decision went through.
  const [unknown, setUnknown] = useState(false);
  const detail = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLElement>(null);
  const openIndex = useRef(0);
  // Counts the times the detail must come into view, after it has been drawn.
  const [reveals, setReveals] = useState(0);
  useEffect(() => {
    if (reveals > 0) reveal(detail.current);
  }, [reveals]);

  const approver = name.trim();
  const nameOk = NAME_RULE.test(approver);

  const select = (id: string) => {
    const index = queue.items?.findIndex((i) => i.approval_id === id) ?? -1;
    const item = queue.items?.[index];
    if (busy || !item) return;
    openIndex.current = index;
    setOpen(item);
    setNotice(null);
    setUnknown(false);
    setReveals((n) => n + 1);
  };

  /** To the open item's row. Once it is decided and gone, that place holds the next item. */
  const backToList = () => {
    const rows = list.current?.querySelectorAll<HTMLButtonElement>(".queue button") ?? [];
    const current = list.current?.querySelector<HTMLButtonElement>('[aria-current="true"]');
    (current ?? rows[Math.min(openIndex.current, rows.length - 1)])?.focus();
  };

  const gone = () => {
    setOpen(null);
    setUnknown(false);
    setNotice("This item no longer exists.");
  };

  /** After a request that may or may not have worked: show what the item really is now. */
  const recheck = async (id: string) => {
    setBusy(true);
    setUnknown(true);
    setNotice("The request failed, so its result is unknown. Checking the item now.");
    try {
      const current = await getApproval(id);
      setOpen(current);
      setUnknown(false);
      setNotice(
        current.status === "pending"
          ? "The request failed and the item is still pending. Your decision was not recorded."
          : "The request failed, but the item was decided. This is its status now.",
      );
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) gone();
      else setNotice(`The result is unknown, and the item could not be checked. ${describe(error)}`);
    } finally {
      setBusy(false);
    }
  };

  const onDecide = async (item: Approval, decision: Decision, reason: string | null) => {
    setBusy(true);
    setNotice("Sending your decision.");
    try {
      const body = { expected_version: item.version, reason };
      const result = await decide(item.approval_id, decision, body, approver);
      if (result.approval === null) {
        gone();
      } else {
        setOpen(result.approval);
        setNotice(
          result.kind === "conflict" ? "Someone else decided this, or it changed." : null,
        );
      }
    } catch (error) {
      if (!(error instanceof ApiError && error.refused)) await recheck(item.approval_id);
      else if (error.status === 404) gone();
      else setNotice(`Not decided. ${error.message}`);
    } finally {
      setBusy(false);
      setReveals((n) => n + 1);
      void refresh();
    }
  };

  const items = queue.items ?? [];
  return (
    <div className="page">
      <header className="page-head">
        <h1>Approval queue</h1>
        <p>Changes the agent proposed. Nothing is written to the CRM until you approve it.</p>
      </header>
      <div className="toolbar">
        <div>
          <label htmlFor="approver">Your name</label>
          <input
            id="approver"
            value={name}
            maxLength={64}
            autoComplete="name"
            aria-describedby="approver-hint"
            aria-invalid={!nameOk}
            onChange={(event) => {
              setName(event.target.value);
              localStorage.setItem(NAME_KEY, event.target.value);
            }}
          />
          <p id="approver-hint" className="hint">
            Recorded in the audit log. This is not a login.
          </p>
        </div>
        <button type="button" onClick={() => void refresh()}>
          Refresh
        </button>
      </div>
      <main>
        <div role="alert">
          {queue.error && (
            <p className="notice bad">
              Could not refresh the queue. <Visible text={queue.error} />{" "}
              {queue.items && `This list is old, from ${queue.loadedAt}. `}
              Decisions are off until a refresh works.
            </p>
          )}
        </div>
        <div className="queue-side">
          <section aria-labelledby="queue-heading" ref={list}>
            <h2 id="queue-heading">Waiting for approval</h2>
            {queue.items ? (
              <QueueList items={items} selectedId={open?.approval_id ?? null} onSelect={select} />
            ) : (
              <p className="empty">{queue.error ? "The queue has not loaded." : "Loading."}</p>
            )}
            {items.length >= PAGE_LIMIT && (
              <p className="hint">Showing the oldest {PAGE_LIMIT}.</p>
            )}
          </section>
          <section aria-label="Open item" ref={detail} tabIndex={-1}>
            <div role="status">
              {notice && (
                <p className="notice">
                  <Visible text={notice} />
                </p>
              )}
            </div>
            {open ? (
              <>
                <ProposalDetail approval={open} />
                {unknown && !busy && (
                  <button type="button" onClick={() => void recheck(open.approval_id)}>
                    Check again
                  </button>
                )}
                <DecisionBar
                  key={open.approval_id}
                  approval={open}
                  busy={busy || unknown || !nameOk || queue.error !== null}
                  onDecide={(decision, reason) => void onDecide(open, decision, reason)}
                />
                {items.length > 0 && (
                  <button type="button" className="quiet" onClick={backToList}>
                    Back to list
                  </button>
                )}
                {open.status === "pending" && !nameOk && (
                  <p className="hint">
                    Enter your name to decide: 1 to 64 letters, digits or symbols, without accents.
                  </p>
                )}
              </>
            ) : (
              items.length > 0 && <p className="empty">Choose an item to read it.</p>
            )}
          </section>
        </div>
      </main>
    </div>
  );
}
