import type { Approval } from "../types";
import { Visible } from "../visible";
import { formatTime, summarize, toolLabel } from "./text";

interface Props {
  items: Approval[];
  selectedId: string | null;
  onSelect(id: string): void;
}

export function QueueList({ items, selectedId, onSelect }: Props) {
  if (items.length === 0) return <p className="empty">Nothing is waiting for approval.</p>;
  return (
    <ul className="queue">
      {items.map((item) => (
        <li key={item.approval_id}>
          <button
            type="button"
            aria-current={item.approval_id === selectedId ? "true" : undefined}
            onClick={() => onSelect(item.approval_id)}
          >
            <span className="queue-what">
              <Visible text={toolLabel(item.tool)} />
            </span>{" "}
            <span className="queue-target">
              <Visible text={item.object_ref ?? "no target"} />
            </span>{" "}
            <time dateTime={item.created_at}>
              <Visible text={formatTime(item.created_at)} />
            </time>{" "}
            <span className="queue-summary">
              <Visible text={summarize(item)} />
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}
