import type { Decision } from "../types";

export type ReplayState = { shown: number; playing: boolean; decision: Decision | null };

export type ReplayAction =
  | { type: "tick" | "next" | "play" | "pause" | "showAll" | "restart" }
  | { type: "decide"; decision: Decision };

export const START: ReplayState = { shown: 0, playing: true, decision: null };

/** The whole replay as one pure function. `stepCount` is the length of the recording. */
export function replay(state: ReplayState, action: ReplayAction, stepCount: number): ReplayState {
  switch (action.type) {
    case "tick": {
      if (!state.playing) return state; // a timer that fired just after a pause
      const shown = Math.min(state.shown + 1, stepCount);
      return { ...state, shown, playing: shown < stepCount };
    }
    case "next":
      return { ...state, shown: Math.min(state.shown + 1, stepCount), playing: false };
    case "play":
      return { ...state, playing: state.shown < stepCount };
    case "pause":
      return { ...state, playing: false };
    case "showAll":
      return { ...state, shown: stepCount, playing: false };
    case "restart":
      return START;
    case "decide":
      return state.decision === null ? { ...state, decision: action.decision } : state;
  }
}
