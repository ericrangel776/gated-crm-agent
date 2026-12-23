import { Fragment } from "react";

// Control (Cc, except newline and tab), format (Cf) and lone surrogate (Cs) characters: they can
// hide text or reverse the order in which it is shown.
const HIDDEN = /((?![\n\t])[\p{Cc}\p{Cf}\p{Cs}])/u;

/**
 * Untrusted text, shown as text. No HTML, markdown or links. Invisible characters become a
 * marker such as U+202E, so a proposal cannot hide or reorder what the reviewer reads.
 */
export function Visible({ text }: { text: string }) {
  // split() with one capture group: even entries are plain text, odd ones hidden characters.
  return (
    <span className="visible">
      {text.split(HIDDEN).map((part, i) =>
        i % 2 === 0 ? (
          <Fragment key={i}>{part}</Fragment>
        ) : (
          <span key={i} className="hidden-char" title="Invisible character">
            {codePoint(part)}
          </span>
        ),
      )}
    </span>
  );
}

function codePoint(char: string): string {
  return `U+${char.codePointAt(0)!.toString(16).toUpperCase().padStart(4, "0")}`;
}
