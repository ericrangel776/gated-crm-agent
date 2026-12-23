import type { ReactNode } from "react";
import { Visible } from "../visible";

/** An agent's answer. Only `**bold**` and lines starting with `- ` become elements; everything
 * else, HTML and links included, stays text. */
export function FormattedText({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  let paragraph: string[] = [];
  let list: string[] = [];

  const flush = () => {
    if (paragraph.length > 0) {
      blocks.push(<p key={blocks.length}>{inline(paragraph.join("\n"))}</p>);
      paragraph = [];
    }
    if (list.length > 0) {
      blocks.push(
        <ul key={blocks.length}>
          {list.map((item, i) => (
            <li key={i}>{inline(item)}</li>
          ))}
        </ul>,
      );
      list = [];
    }
  };

  for (const line of text.split("\n")) {
    if (line.startsWith("- ")) {
      if (paragraph.length > 0) flush();
      list.push(line.slice(2));
    } else if (line.trim() === "") {
      flush();
    } else {
      if (list.length > 0) flush();
      paragraph.push(line);
    }
  }
  flush();
  return <div className="formatted">{blocks}</div>;
}

function inline(text: string): ReactNode[] {
  // split() with one capture group: odd entries are the bold parts.
  return text
    .split(/\*\*([^*\n]+)\*\*/)
    .map((part, i) =>
      i % 2 === 0 ? (
        <Visible key={i} text={part} />
      ) : (
        <strong key={i}>
          <Visible text={part} />
        </strong>
      ),
    );
}
