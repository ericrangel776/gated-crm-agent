import { expect, test } from "vitest";
import { replay, START, type ReplayAction, type ReplayState } from "./replay";

const COUNT = 4;
const state = (changes: Partial<ReplayState> = {}): ReplayState => ({ ...START, ...changes });
const run = (from: ReplayState, ...actions: ReplayAction[]) =>
  actions.reduce((s, a) => replay(s, a, COUNT), from);

test("starts playing with nothing shown", () => {
  expect(START).toEqual({ shown: 0, playing: true, decision: null });
});

test("a tick shows one more step", () => {
  expect(run(state(), { type: "tick" }).shown).toBe(1);
});

test("a tick while paused changes nothing", () => {
  const paused = state({ shown: 2, playing: false });
  expect(run(paused, { type: "tick" })).toBe(paused);
});

test("the last tick stops playback", () => {
  expect(run(state({ shown: 3 }), { type: "tick" })).toEqual(state({ shown: 4, playing: false }));
});

test("ticks never pass the end", () => {
  const ticks = Array.from({ length: 10 }, () => ({ type: "tick" }) as const);
  expect(run(state(), ...ticks).shown).toBe(COUNT);
});

test("next shows one step and pauses", () => {
  expect(run(state({ shown: 1 }), { type: "next" })).toEqual(state({ shown: 2, playing: false }));
});

test("next at the end stays at the end", () => {
  expect(run(state({ shown: 4, playing: false }), { type: "next" }).shown).toBe(4);
});

test("pause then play resumes where it was", () => {
  expect(run(state({ shown: 2 }), { type: "pause" }, { type: "play" })).toEqual(
    state({ shown: 2 }),
  );
});

test("play at the end does not start", () => {
  expect(run(state({ shown: 4, playing: false }), { type: "play" }).playing).toBe(false);
});

test("show all shows every step and stops", () => {
  expect(run(state(), { type: "showAll" })).toEqual(state({ shown: 4, playing: false }));
});

test("deciding keeps playing", () => {
  expect(run(state({ shown: 3 }), { type: "decide", decision: "approved" })).toEqual(
    state({ shown: 3, decision: "approved" }),
  );
});

test("the first decision stands", () => {
  const decided = state({ shown: 3, decision: "rejected" });
  expect(run(decided, { type: "decide", decision: "approved" }).decision).toBe("rejected");
});

test("restart clears the decision and starts at step 0", () => {
  const done = state({ shown: 4, playing: false, decision: "approved" });
  expect(run(done, { type: "restart" })).toEqual(START);
});

test("a run without steps never plays", () => {
  expect(replay(START, { type: "tick" }, 0)).toEqual(state({ playing: false }));
});
