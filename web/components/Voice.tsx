"use client";
// Voice controls for the chat screen: mic button (beside the text box), language, speaker on/off,
// replay. The engine comes from lib/voice (Web Speech API today).
import { useCallback, useEffect, useRef, useState } from "react";
import { DEFAULT_LANG, ERROR_TEXT, LANGUAGES, voiceEngine, type VoiceState } from "@/lib/voice";

const LANG_KEY = "hesa.voice.lang";
const SPEAKER_KEY = "hesa.voice.speaker";

export type Voice = ReturnType<typeof useVoice>;

/** Voice state for the chat screen. onTranscript gets the final text of each listening session. */
export function useVoice(onTranscript: (text: string) => void) {
  const [state, setState] = useState<VoiceState>({ status: "idle", transcript: "", error: null });
  const [lang, setLangState] = useState<string>(DEFAULT_LANG);
  const [speakerOn, setSpeakerState] = useState(true);
  const [notice, setNotice] = useState("");
  const lastSpoken = useRef<string | null>(null);
  const cb = useRef(onTranscript);
  cb.current = onTranscript;

  useEffect(() => {
    const saved = localStorage.getItem(LANG_KEY);
    if (saved && LANGUAGES.some((l) => l.code === saved)) setLangState(saved);
    setSpeakerState(localStorage.getItem(SPEAKER_KEY) !== "off");
    const { input } = voiceEngine();
    const un1 = input.subscribe(setState);
    const un2 = input.onFinal((t) => cb.current(t));
    return () => {
      un1();
      un2();
      input.cancel();
      voiceEngine().output.stop();
    };
  }, []);

  const setLang = useCallback((code: string) => {
    setLangState(code);
    localStorage.setItem(LANG_KEY, code);
    setNotice("");
  }, []);

  const setSpeaker = useCallback((on: boolean) => {
    setSpeakerState(on);
    localStorage.setItem(SPEAKER_KEY, on ? "on" : "off");
    if (!on) voiceEngine().output.stop();
  }, []);

  const toggleMic = useCallback(() => {
    const { input, output } = voiceEngine();
    if (state.status === "listening") return input.stop();
    if (state.status === "processing") return;
    output.stop(); // stop speaking when the mic starts
    input.start(lang);
  }, [state.status, lang]);

  /** Speak a sentence (if the speaker is on). Remembers it for replay. */
  const say = useCallback(
    (sentence: string | null, force = false) => {
      if (!sentence) return;
      lastSpoken.current = sentence;
      if (!speakerOn && !force) return;
      const { output, input } = voiceEngine();
      if (!output.supported) return setNotice("Spoken replies are not supported in this browser.");
      input.cancel(); // never listen to ourselves
      const r = output.speak(sentence, lang);
      const label = LANGUAGES.find((l) => l.code === lang)?.label ?? lang;
      if (r.fellBack) setNotice(`No ${label} voice on this device, so replies are spoken in English.`);
    },
    [speakerOn, lang],
  );

  const replay = useCallback(() => say(lastSpoken.current, true), [say]);

  return { state, lang, setLang, speakerOn, setSpeaker, toggleMic, say, replay, notice, setNotice, hasSpoken: () => lastSpoken.current !== null };
}

function MicIcon({ off }: { off?: boolean }) {
  return (
    <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      {off ? <rect x="7" y="7" width="10" height="10" rx="1" fill="currentColor" /> : (
        <>
          <rect x="9" y="3" width="6" height="11" rx="3" />
          <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
        </>
      )}
    </svg>
  );
}

/** The mic button, beside the text box. Charcoal with a yellow icon, 48px. */
export function MicButton({ voice, disabled }: { voice: Voice; disabled?: boolean }) {
  const s = voice.state.status;
  const listening = s === "listening";
  const label = listening ? "Stop listening" : s === "processing" ? "Processing speech" : "Speak your message";
  return (
    <button
      type="button"
      onClick={voice.toggleMic}
      disabled={disabled || s === "processing"}
      aria-label={label}
      aria-pressed={listening}
      title={label}
      className={`flex h-12 w-12 shrink-0 items-center justify-center rounded-md bg-charcoal text-hesa disabled:cursor-not-allowed disabled:opacity-50 ${
        listening ? "outline-3 outline-offset-2 outline-hesa animate-pulse" : "hover:bg-black"
      }`}
    >
      <MicIcon off={listening} />
    </button>
  );
}

/** Status line + language, speaker and replay, shown above the text box. */
export function VoiceBar({ voice, extra }: { voice: Voice; extra?: React.ReactNode }) {
  const { state } = voice;
  let status: React.ReactNode = null;
  if (state.status === "listening")
    status = (
      <span>
        <span className="font-semibold">Listening…</span> {state.transcript || "speak now; tap the mic again to stop"}
      </span>
    );
  else if (state.status === "processing") status = <span className="font-semibold">Processing…</span>;
  else if ((state.status === "error" || state.status === "unsupported") && state.error)
    status = <span className="text-red-800">{ERROR_TEXT[state.error]}</span>;

  return (
    <div className="mx-auto max-w-3xl px-3 pt-2 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1">
          <span className="sr-only sm:not-sr-only">Language</span>
          <select
            value={voice.lang}
            onChange={(e) => voice.setLang(e.target.value)}
            className="min-h-9 rounded-md border border-neutral-400 bg-white px-2 text-xs"
            aria-label="Voice language"
          >
            {LANGUAGES.map((l) => (
              <option key={l.code} value={l.code}>
                {l.label}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          onClick={() => voice.setSpeaker(!voice.speakerOn)}
          aria-pressed={voice.speakerOn}
          className="min-h-9 rounded-md border border-neutral-400 px-2 font-semibold"
        >
          Speaker {voice.speakerOn ? "on" : "off"}
        </button>
        <button type="button" onClick={voice.replay} className="min-h-9 rounded-md border border-neutral-400 px-2 font-semibold">
          Replay
        </button>
        {extra}
      </div>
      {(status || voice.notice) && (
        <p className="mt-1" role="status" aria-live="polite">
          {status}
          {status && voice.notice ? " " : ""}
          {voice.notice && <span className="text-ink-muted">{voice.notice}</span>}
        </p>
      )}
    </div>
  );
}
