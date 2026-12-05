// The voice interface the chat screen uses. Today it is backed by the browser's Web Speech API
// (webSpeech.ts); a different engine (for example Gemini Live) only has to implement these two
// interfaces and be returned from lib/voice/index.ts.

export type VoiceStatus = "idle" | "listening" | "processing" | "error" | "unsupported";

export type VoiceErrorCode =
  | "unsupported"
  | "permission"
  | "no-speech"
  | "network"
  | "no-mic"
  | "language"
  | "other";

export type VoiceState = {
  status: VoiceStatus;
  transcript: string; // live (interim) text while listening, the final text afterwards
  error: VoiceErrorCode | null;
};

export interface SpeechInput {
  readonly supported: boolean;
  /** Start listening in a BCP-47 language such as "en-IN". */
  start(lang: string): void;
  /** Stop listening and keep what was heard (status goes to "processing", then "idle"). */
  stop(): void;
  /** Stop and throw away what was heard. */
  cancel(): void;
  /** Called on every state change. Returns an unsubscribe function. */
  subscribe(listener: (state: VoiceState) => void): () => void;
  /** Called once per listening session with the final transcript (only when something was heard). */
  onFinal(listener: (text: string) => void): () => void;
}

export type SpeakResult = { spoken: boolean; lang: string | null; fellBack: boolean };

export interface SpeechOutput {
  readonly supported: boolean;
  /** Speak text with a voice for lang; falls back to an English voice when the device has none. */
  speak(text: string, lang: string): SpeakResult;
  /** Stop speaking now. */
  stop(): void;
  /** Whether the device has a voice for lang. */
  hasVoice(lang: string): boolean;
}

export const LANGUAGES = [
  { code: "en-IN", label: "English (India)" },
  { code: "hi-IN", label: "Hindi" },
  { code: "gu-IN", label: "Gujarati" },
  { code: "te-IN", label: "Telugu" },
] as const;

export const DEFAULT_LANG = "en-IN";
