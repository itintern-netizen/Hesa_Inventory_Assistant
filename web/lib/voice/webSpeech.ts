// Web Speech API implementation of SpeechInput / SpeechOutput.
// Note: in Chrome, SpeechRecognition sends the audio to Google's speech service; it needs internet.
import { errorCode, IDLE, next, type VoiceEvent } from "./state.ts";
import type { SpeakResult, SpeechInput, SpeechOutput, VoiceState } from "./types";

// Minimal shapes of the browser objects we use (so tests can pass fakes).
type RecognitionResult = { isFinal: boolean; 0: { transcript: string } };
type RecognitionEvent = { resultIndex: number; results: ArrayLike<RecognitionResult> };
export type Recognition = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  maxAlternatives: number;
  onstart: (() => void) | null;
  onresult: ((e: RecognitionEvent) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
};
export type VoiceEnv = {
  SpeechRecognition?: new () => Recognition;
  webkitSpeechRecognition?: new () => Recognition;
  speechSynthesis?: {
    getVoices(): { lang: string; name: string; default?: boolean; localService?: boolean }[];
    speak(u: unknown): void;
    cancel(): void;
  };
  SpeechSynthesisUtterance?: new (text: string) => { lang: string; voice: unknown; rate: number };
  navigator?: { onLine?: boolean };
};

export function createSpeechInput(env: VoiceEnv): SpeechInput {
  const Ctor = env.SpeechRecognition ?? env.webkitSpeechRecognition;
  let state: VoiceState = Ctor ? IDLE : { status: "unsupported", transcript: "", error: "unsupported" };
  const listeners = new Set<(s: VoiceState) => void>();
  const finals = new Set<(t: string) => void>();
  let rec: Recognition | null = null;
  let discard = false;

  function emit(e: VoiceEvent) {
    const before = state;
    state = next(state, e);
    if (state !== before) listeners.forEach((l) => l(state));
  }

  return {
    supported: Boolean(Ctor),
    start(lang) {
      if (!Ctor) return emit({ type: "error", code: "unsupported" });
      if (env.navigator && env.navigator.onLine === false) return emit({ type: "error", code: "network" });
      rec?.abort();
      const r = new Ctor();
      rec = r;
      discard = false;
      r.lang = lang;
      r.interimResults = true;
      r.continuous = false;
      r.maxAlternatives = 1;
      r.onresult = (ev) => {
        if (rec !== r) return;
        let text = "";
        for (let i = 0; i < ev.results.length; i++) text += ev.results[i][0].transcript;
        emit({ type: "heard", text: text.trim() });
      };
      r.onerror = (ev) => {
        if (rec !== r) return;
        const code = errorCode(ev.error);
        if (code) {
          discard = true;
          emit({ type: "error", code });
        }
      };
      r.onend = () => {
        if (rec !== r) return;
        rec = null;
        const text = state.transcript;
        const heard = !discard && (state.status === "listening" || state.status === "processing") && text !== "";
        if (!discard && text === "" && state.status === "listening") {
          emit({ type: "error", code: "no-speech" });
          return;
        }
        emit({ type: "end" });
        if (heard) finals.forEach((f) => f(text));
      };
      emit({ type: "start" });
      try {
        r.start();
      } catch {
        rec = null;
        emit({ type: "error", code: "other" });
      }
    },
    stop() {
      if (!rec) return;
      emit({ type: "stop" });
      rec.stop();
    },
    cancel() {
      discard = true;
      const r = rec;
      rec = null;
      r?.abort();
      emit({ type: "cancel" });
    },
    subscribe(l) {
      listeners.add(l);
      l(state);
      return () => listeners.delete(l);
    },
    onFinal(f) {
      finals.add(f);
      return () => finals.delete(f);
    },
  };
}

/** Pick a voice for lang: exact match, then same language, else null. */
export function pickVoice<V extends { lang: string }>(voices: V[], lang: string): V | null {
  const norm = (x: string) => x.replace("_", "-").toLowerCase();
  const want = norm(lang);
  return voices.find((v) => norm(v.lang) === want) ?? voices.find((v) => norm(v.lang).split("-")[0] === want.split("-")[0]) ?? null;
}

export function createSpeechOutput(env: VoiceEnv): SpeechOutput {
  const synth = env.speechSynthesis;
  const Utt = env.SpeechSynthesisUtterance;
  const supported = Boolean(synth && Utt);
  return {
    supported,
    hasVoice(lang) {
      return Boolean(synth && pickVoice(synth.getVoices(), lang));
    },
    speak(text, lang): SpeakResult {
      if (!synth || !Utt || !text) return { spoken: false, lang: null, fellBack: false };
      const voices = synth.getVoices();
      let voice = pickVoice(voices, lang);
      let used = lang;
      let fellBack = false;
      if (!voice && voices.length > 0) {
        voice = pickVoice(voices, "en-IN") ?? pickVoice(voices, "en-US");
        used = voice?.lang ?? "en-IN";
        fellBack = true;
      }
      synth.cancel();
      const u = new Utt(text);
      u.lang = used;
      u.voice = voice;
      u.rate = 1;
      synth.speak(u);
      return { spoken: true, lang: used, fellBack };
    },
    stop() {
      synth?.cancel();
    },
  };
}
