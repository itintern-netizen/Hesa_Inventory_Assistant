// The one place that chooses the voice engine. To use another engine later (for example Gemini
// Live), return its SpeechInput / SpeechOutput here; the chat screen does not change.
import { createSpeechInput, createSpeechOutput, type VoiceEnv } from "./webSpeech.ts";
import type { SpeechInput, SpeechOutput } from "./types";

export * from "./types";
export { ERROR_TEXT } from "./state.ts";

let engine: { input: SpeechInput; output: SpeechOutput } | null = null;

export function voiceEngine(): { input: SpeechInput; output: SpeechOutput } {
  if (!engine) {
    const env = (typeof window === "undefined" ? {} : window) as unknown as VoiceEnv;
    engine = { input: createSpeechInput(env), output: createSpeechOutput(env) };
  }
  return engine;
}
