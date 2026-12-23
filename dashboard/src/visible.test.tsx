import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { Visible } from "./visible";

afterEach(cleanup);

const show = (text: string) => render(<Visible text={text} />).container;

test("plain text is unchanged, with its newlines and tabs", () => {
  expect(show("a\n\tb  é 日本").textContent).toBe("a\n\tb  é 日本");
});

test("empty text renders nothing", () => {
  expect(show("").textContent).toBe("");
});

test("HTML is shown, not interpreted", () => {
  const html = '<img src=x onerror="alert(1)"><b>x</b>';
  const container = show(html);
  expect(container.textContent).toBe(html);
  expect(container.querySelector("img, b")).toBeNull();
});

test("links and markdown stay text", () => {
  const container = show("[x](javascript:alert(1)) https://evil.example **b**");
  expect(container.querySelector("a, strong")).toBeNull();
});

test.each([
  ["right-to-left override", "\u202e", "U+202E"],
  ["zero-width space", "\u200b", "U+200B"],
  ["escape", "\u001b", "U+001B"],
  ["carriage return", "\r", "U+000D"],
  ["null", "\u0000", "U+0000"],
  ["lone surrogate", "\ud800", "U+D800"],
  ["tag character outside the BMP", "\u{e0041}", "U+E0041"],
])("%s shows as a marker", (_, char, marker) => {
  const container = show(`a${char}b`);
  expect(container.textContent).toBe(`a${marker}b`);
  expect(container.querySelectorAll(".hidden-char")).toHaveLength(1);
});

test("each hidden character in a row gets its own marker", () => {
  expect(show("\u200b\u200b").querySelectorAll(".hidden-char")).toHaveLength(2);
});

test("an ordinary emoji is not marked", () => {
  expect(show("👍").textContent).toBe("👍");
});
