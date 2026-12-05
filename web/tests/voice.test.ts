// Voice input states and spoken output with fake browser APIs (no real microphone or speaker).
import { test } from "node:test";
import assert from "node:assert/strict";
import { ERROR_TEXT, IDLE, next } from "../lib/voice/state.ts";
import { createSpeechInput, createSpeechOutput, pickVoice, type Recognition, type VoiceEnv } from "../lib/voice/webSpeech.ts";
import type { VoiceState } from "../lib/voice/types";

class FakeRecognition implements Recognition {
  static last: FakeRecognition | null = null;
  lang = ""; interimResults = false; continuous = true; maxAlternatives = 0;
  onstart: (() => void) | null = null;
  onresult: Recognition["onresult"] = null;
  onerror: Recognition["onerror"] = null;
  onend: (() => void) | null = null;
  started = false; stopped = false; aborted = false;
  constructor() { FakeRecognition.last = this; }
  start() { this.started = true; }
  stop() { this.stopped = true; }
  abort() { this.aborted = true; }
  hear(...parts: [string, boolean][]) {
    this.onresult?.({ resultIndex: 0, results: parts.map(([t, f]) => ({ isFinal: f, 0: { transcript: t } })) });
  }
}

function setup(env: Partial<VoiceEnv> = {}) {
  const input = createSpeechInput({ webkitSpeechRecognition: FakeRecognition, navigator: { onLine: true }, ...env });
  const states: VoiceState[] = [];
  const finals: string[] = [];
  input.subscribe((s) => states.push(s));
  input.onFinal((t) => finals.push(t));
  return { input, states, finals, rec: () => FakeRecognition.last! };
}

test("idle -> listening with a live transcript -> idle with the final text", () => {
  const { input, states, finals, rec } = setup();
  assert.equal(states.at(-1)!.status, "idle");
  input.start("hi-IN");
  assert.equal(rec().lang, "hi-IN");
  assert.equal(rec().interimResults, true);
  assert.equal(states.at(-1)!.status, "listening");
  rec().hear(["20 boxes", false]);
  assert.deepEqual(states.at(-1), { status: "listening", transcript: "20 boxes", error: null });
  rec().hear(["20 boxes Lifebuoy soap", true]);
  rec().onend!();
  assert.deepEqual(states.at(-1), { status: "idle", transcript: "20 boxes Lifebuoy soap", error: null });
  assert.deepEqual(finals, ["20 boxes Lifebuoy soap"]);
});

test("tap again to stop: listening -> processing -> idle, keeping what was heard", () => {
  const { input, states, finals, rec } = setup();
  input.start("en-IN");
  rec().hear(["teen bori atta", false]);
  input.stop();
  assert.equal(rec().stopped, true);
  assert.equal(states.at(-1)!.status, "processing");
  rec().hear(["teen bori atta", true]);
  rec().onend!();
  assert.equal(states.at(-1)!.status, "idle");
  assert.deepEqual(finals, ["teen bori atta"]);
});

test("errors: permission denied, no speech, no internet, no microphone, language", () => {
  const cases: [string, string][] = [["not-allowed", "permission"], ["service-not-allowed", "permission"], ["no-speech", "no-speech"],
    ["network", "network"], ["audio-capture", "no-mic"], ["language-not-supported", "language"], ["bad-grammar", "other"]];
  for (const [browser, ours] of cases) {
    const { input, states, finals, rec } = setup();
    input.start("en-IN");
    rec().onerror!({ error: browser });
    rec().onend!();
    assert.equal(states.at(-1)!.status, "error", browser);
    assert.equal(states.at(-1)!.error, ours, browser);
    assert.deepEqual(finals, [], browser);
    assert.ok(ERROR_TEXT[states.at(-1)!.error!].length > 10);
  }
});

test("silence until the engine ends counts as no speech heard", () => {
  const { input, states, rec } = setup();
  input.start("en-IN");
  rec().onend!();
  assert.equal(states.at(-1)!.error, "no-speech");
});

test("offline: no internet error without starting the microphone", () => {
  FakeRecognition.last = null;
  const { input, states } = setup({ navigator: { onLine: false } });
  input.start("en-IN");
  assert.equal(states.at(-1)!.error, "network");
  assert.equal(FakeRecognition.last, null);
});

test("unsupported browser: no SpeechRecognition at all", () => {
  const input = createSpeechInput({});
  const states: VoiceState[] = [];
  input.subscribe((s) => states.push(s));
  assert.equal(input.supported, false);
  input.start("en-IN");
  assert.deepEqual(states.at(-1), { status: "unsupported", transcript: "", error: "unsupported" });
});

test("cancel throws away the transcript; a stale engine cannot change the new state", () => {
  const { input, states, finals, rec } = setup();
  input.start("en-IN");
  const first = rec();
  first.hear(["yes", false]);
  input.cancel();
  assert.equal(first.aborted, true);
  assert.deepEqual(states.at(-1), IDLE);
  first.onend!();
  assert.deepEqual(finals, []);
  input.start("en-IN");
  first.hear(["old words", true]);
  assert.equal(states.at(-1)!.transcript, "");
});

test("state machine ignores events that don't apply", () => {
  assert.equal(next(IDLE, { type: "stop" }), IDLE);
  assert.equal(next(IDLE, { type: "end" }), IDLE);
  assert.equal(next(IDLE, { type: "heard", text: "x" }), IDLE);
});

// ---- output

function fakeSynth(voices: { lang: string; name: string }[]) {
  const spoken: { text: string; lang: string; voice: unknown }[] = [];
  let cancelled = 0;
  class Utt { lang = ""; voice: unknown = null; rate = 1; text: string; constructor(text: string) { this.text = text; } }
  const env: VoiceEnv = {
    speechSynthesis: { getVoices: () => voices, speak: (u) => spoken.push(u as never), cancel: () => { cancelled++; } },
    SpeechSynthesisUtterance: Utt as never,
  };
  return { out: createSpeechOutput(env), spoken, cancels: () => cancelled };
}

test("speaks with a voice for the chosen language", () => {
  const { out, spoken } = fakeSynth([{ lang: "en-IN", name: "Rishi" }, { lang: "hi-IN", name: "Lekha" }]);
  assert.deepEqual(out.speak("Namaste", "hi-IN"), { spoken: true, lang: "hi-IN", fellBack: false });
  assert.equal((spoken[0].voice as { name: string }).name, "Lekha");
});

test("no voice for the language: falls back to English and says so", () => {
  const { out, spoken } = fakeSynth([{ lang: "en-IN", name: "Rishi" }, { lang: "en-US", name: "Samantha" }]);
  assert.equal(out.hasVoice("te-IN"), false);
  assert.deepEqual(out.speak("Order 43 is booked.", "te-IN"), { spoken: true, lang: "en-IN", fellBack: true });
  assert.equal(spoken[0].lang, "en-IN");
});

test("stop() cancels speech; speaking again replaces the current sentence", () => {
  const { out, cancels } = fakeSynth([{ lang: "en-IN", name: "Rishi" }]);
  out.speak("one", "en-IN");
  out.speak("two", "en-IN");
  out.stop();
  assert.equal(cancels(), 3);
});

test("pickVoice matches en_IN style tags and same-language voices", () => {
  assert.equal(pickVoice([{ lang: "gu_IN" }], "gu-IN")?.lang, "gu_IN");
  assert.equal(pickVoice([{ lang: "hi" }], "hi-IN")?.lang, "hi");
  assert.equal(pickVoice([{ lang: "en-GB" }], "te-IN"), null);
});
