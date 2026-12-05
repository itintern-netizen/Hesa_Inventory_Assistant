"use client";
// Real-time voice call on the chat screen: Start call / End call, timer, mute, listening and
// speaking states, live transcript. The engine is lib/voice/liveCall.ts. Cards the agent produces
// arrive through onReply and are shown in the chat like typed replies; booking still needs a tap.
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { ChatReply } from "@/lib/types";
import { CALL_LANGUAGES, LiveCall, type CallLanguage, type CallStatus, type TranscriptLine } from "@/lib/voice/liveCall";
import { Button } from "./ui";

export type Call = ReturnType<typeof useLiveCall>;

const ACTIVE: CallStatus[] = ["connecting", "listening", "speaking"];
const LANG_KEY = "wh_call_lang";

function savedLanguage(): CallLanguage {
  try {
    const v = localStorage.getItem(LANG_KEY);
    if (v && CALL_LANGUAGES.some((l) => l.code === v)) return v as CallLanguage;
  } catch {
    /* storage blocked */
  }
  return "auto";
}

export function useLiveCall(onReply: (asked: string, reply: ChatReply) => void, onSignedOut: () => void) {
  const [status, setStatus] = useState<CallStatus>("idle");
  const [lines, setLines] = useState<TranscriptLine[]>([]);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [muted, setMutedState] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const [available, setAvailable] = useState<boolean | null>(null);
  const [unavailableText, setUnavailableText] = useState("");
  const [language, setLanguageState] = useState<CallLanguage>("auto");
  useEffect(() => {
    setLanguageState(savedLanguage());
  }, []);
  const setLanguage = useCallback((l: CallLanguage) => {
    setLanguageState(l);
    try {
      localStorage.setItem(LANG_KEY, l);
    } catch {
      /* storage blocked */
    }
  }, []);
  const call = useRef<LiveCall | null>(null);
  const replyCb = useRef(onReply);
  replyCb.current = onReply;
  const signedOutCb = useRef(onSignedOut);
  signedOutCb.current = onSignedOut;

  useEffect(() => {
    let live = true;
    api<{ available: boolean; message: string | null }>("/api/voice/status").then((r) => {
      if (!live) return;
      setAvailable(r.ok && r.data.available);
      setUnavailableText(r.ok ? r.data.message ?? "" : "Voice calls are not available right now. Please type.");
    });
    return () => {
      live = false;
      call.current?.end();
    };
  }, []);

  const active = ACTIVE.includes(status);

  useEffect(() => {
    if (!active) return;
    const t0 = Date.now();
    setSeconds(0);
    const id = setInterval(() => setSeconds(Math.floor((Date.now() - t0) / 1000)), 1000);
    return () => clearInterval(id);
  }, [active]);

  const start = useCallback(() => {
    if (call.current && ACTIVE.includes(status)) return;
    setError("");
    setNote("");
    setLines([]);
    setMutedState(false);
    const c = new LiveCall(language, {
      onStatus: setStatus,
      onTranscript: setLines,
      onReply: (asked, reply) => replyCb.current(asked, reply),
      onError: (code, message) => {
        setError(message);
        if (code === "session_timeout" || code === "signed_out") signedOutCb.current();
      },
      onNote: setNote,
    });
    call.current = c;
    void c.start();
  }, [status, language]);

  const end = useCallback(() => {
    call.current?.end();
    call.current = null;
  }, []);

  const setMuted = useCallback((on: boolean) => {
    call.current?.setMuted(on);
    setMutedState(on);
  }, []);

  const reportCardResult = useCallback((text: string) => call.current?.reportCardResult(text), []);

  return { status, active, lines, error, note, muted, seconds, available, unavailableText, language, setLanguage, start, end, setMuted, reportCardResult };
}

function clock(s: number) {
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function PhoneIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1.9.4 1.8.7 2.7a2 2 0 0 1-.5 2.1L8 9.8a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.5c.9.3 1.8.6 2.7.7a2 2 0 0 1 1.7 2z" />
    </svg>
  );
}

/** Call language and Start call button, shown in the voice bar above the text box. The language is
 *  fixed when the call starts and used for the whole call (Auto: the assistant follows the officer). */
export function CallButton({ call, disabled }: { call: Call; disabled?: boolean }) {
  if (call.active) return null;
  const off = call.available === false;
  return (
    <span className="flex items-center gap-1">
    <label className="flex items-center gap-1">
      <span className="sr-only sm:not-sr-only">Call language</span>
      <select
        value={call.language}
        onChange={(e) => call.setLanguage(e.target.value as CallLanguage)}
        className="min-h-9 rounded-md border border-neutral-400 bg-white px-2 text-xs"
        aria-label="Call language"
        title="Language the assistant speaks for the whole call"
      >
        {CALL_LANGUAGES.map((l) => (
          <option key={l.code} value={l.code}>
            {l.label}
          </option>
        ))}
      </select>
    </label>
    <Button
      variant="secondary"
      className="min-h-9 gap-1.5 px-3 text-xs"
      onClick={call.start}
      disabled={disabled || off || call.available === null}
      title={off ? call.unavailableText : "Talk to the assistant like a phone call"}
    >
      <PhoneIcon /> Start call
    </Button>
    </span>
  );
}

/** The call panel: status, timer, mute, end, live transcript. Also shows the last call error. */
export function CallPanel({ call }: { call: Call }) {
  const endRef = useRef<HTMLDivElement>(null);
  // Braces: an effect may return only a cleanup function (scrollIntoView can return a Promise).
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [call.lines]);

  if (!call.active) {
    if (call.error)
      return (
        <p role="alert" className="mx-auto mt-1 max-w-3xl px-3 text-xs text-red-800">
          {call.error}
        </p>
      );
    if (call.available === false && call.unavailableText)
      return <p className="mx-auto mt-1 max-w-3xl px-3 text-xs text-ink-muted">{call.unavailableText}</p>;
    return null;
  }

  const label =
    call.status === "connecting" ? "Connecting…" : call.muted ? "Muted" : call.status === "speaking" ? "Speaking…" : "Listening…";
  return (
    <div className="mx-auto max-w-3xl px-3 pt-2">
      <div className="rounded-md border border-charcoal bg-hesa-soft p-2">
        <div className="flex flex-wrap items-center gap-2">
          <span
            aria-hidden
            className={`h-3 w-3 rounded-full ${call.status === "speaking" ? "bg-charcoal animate-pulse" : call.muted ? "bg-neutral-400" : "bg-emerald-600 animate-pulse"}`}
          />
          <span role="status" aria-live="polite" className="text-sm font-semibold">
            {label}
          </span>
          <span className="font-mono text-sm tabular-nums" aria-label="Call time">
            {clock(call.seconds)}
          </span>
          {call.note && <span className="text-xs text-ink-muted">{call.note}</span>}
          <span className="flex-1" />
          <Button variant="secondary" className="min-h-9 px-3 text-xs" aria-pressed={call.muted} onClick={() => call.setMuted(!call.muted)} disabled={call.status === "connecting"}>
            {call.muted ? "Unmute" : "Mute"}
          </Button>
          <Button variant="danger" className="min-h-9 px-3 text-xs" onClick={call.end}>
            End call
          </Button>
        </div>
        <div className="mt-2 max-h-28 overflow-y-auto text-sm" aria-label="Live transcript">
          {call.lines.length === 0 ? (
            <p className="text-xs text-ink-muted">Speak now. Say the product and how many you need. Booking needs a tap on Confirm.</p>
          ) : (
            call.lines.map((l) => (
              <p key={l.id}>
                <span className="font-semibold">{l.role === "officer" ? "You: " : "Assistant: "}</span>
                {l.text}
              </p>
            ))
          )}
          <div ref={endRef} />
        </div>
      </div>
    </div>
  );
}
