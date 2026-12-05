// Voice input state machine. Pure: no browser objects, so it can be unit-tested directly.
import type { VoiceErrorCode, VoiceState } from "./types";

export type VoiceEvent =
  | { type: "start" }
  | { type: "heard"; text: string } // interim or final text so far
  | { type: "stop" } // the officer tapped the mic again
  | { type: "end" } // the engine finished
  | { type: "cancel" }
  | { type: "error"; code: VoiceErrorCode };

export const IDLE: VoiceState = { status: "idle", transcript: "", error: null };

export function next(state: VoiceState, e: VoiceEvent): VoiceState {
  switch (e.type) {
    case "start":
      return state.status === "unsupported" ? state : { status: "listening", transcript: "", error: null };
    case "heard":
      return state.status === "listening" || state.status === "processing" ? { ...state, transcript: e.text } : state;
    case "stop":
      return state.status === "listening" ? { ...state, status: "processing" } : state;
    case "end":
      return state.status === "listening" || state.status === "processing" ? { ...state, status: "idle" } : state;
    case "cancel":
      return state.status === "unsupported" ? state : IDLE;
    case "error":
      return { status: e.code === "unsupported" ? "unsupported" : "error", transcript: "", error: e.code };
  }
}

/** Web Speech API error names -> our codes. */
export function errorCode(name: string): VoiceErrorCode | null {
  switch (name) {
    case "not-allowed":
    case "service-not-allowed":
      return "permission";
    case "no-speech":
      return "no-speech";
    case "network":
      return "network";
    case "audio-capture":
      return "no-mic";
    case "language-not-supported":
      return "language";
    case "aborted":
      return null; // we stopped it ourselves
    default:
      return "other";
  }
}

export const ERROR_TEXT: Record<VoiceErrorCode, string> = {
  unsupported: "Voice input is not supported in this browser. Use Chrome or Edge, or type your message.",
  permission: "Microphone permission was denied. Allow the microphone for this site in the browser settings, or type your message.",
  "no-speech": "No speech was heard. Tap the mic and speak again.",
  network: "Voice input needs an internet connection. Check the connection, or type your message.",
  "no-mic": "No microphone was found. Connect one, or type your message.",
  language: "Voice input is not available for this language here. Try English (India), or type your message.",
  other: "Voice input stopped. Tap the mic to try again, or type your message.",
};
