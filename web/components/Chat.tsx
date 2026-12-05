"use client";
// Chat screen. Every message goes to FastAPI /api/chat (Supervisor agent); replies come back with
// fixed-wording text and a structured card. The conversation is kept for this browser tab only.
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import type { Card, ChatReply, Link as LinkT, Notice } from "@/lib/types";
import CardView from "./ChatCards";
import { useSession } from "./Shell";
import { mightConfirm, spokenFor, spokenNotice } from "@/lib/spoken";
import { MicButton, useVoice, VoiceBar } from "./Voice";
import { Button } from "./ui";

type Msg = { id: number; role: "officer" | "assistant"; text: string; card?: Card | null; links?: LinkT[]; failed?: boolean; viaVoice?: boolean; notice?: Notice | null };

const STORE = "hesa.chat.v1";
const EXAMPLES = ["20 boxes Lifebuoy Soap Rs. 40", "teen bori atta", "my orders"];

export default function Chat() {
  const { me, signedOut } = useSession();
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const loaded = useRef(false);
  const fromVoice = useRef(false); // the text box holds a voice transcript
  const voice = useVoice((text) => {
    setInput(text);
    fromVoice.current = true;
    requestAnimationFrame(() => inputRef.current?.focus());
  });

  useEffect(() => {
    try {
      const saved = sessionStorage.getItem(STORE);
      if (saved) setMsgs(JSON.parse(saved));
    } catch {
      /* ignore */
    }
    loaded.current = true;
  }, []);

  useEffect(() => {
    if (loaded.current) sessionStorage.setItem(STORE, JSON.stringify(msgs.slice(-60)));
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [msgs]);

  const lastAssistant = useMemo(() => [...msgs].reverse().find((m) => m.role === "assistant")?.id, [msgs]);
  const latestQuote = useMemo(() => {
    for (let i = msgs.length - 1; i >= 0; i--) {
      const c = msgs[i].card;
      if (c?.type === "quote") return c;
    }
    return null;
  }, [msgs]);

  const send = useCallback(
    async (message: string, shown?: string, viaVoice = false) => {
      const text = message.trim();
      if (!text || busy) return;
      setBusy(true);
      setMsgs((m) => [...m, { id: Date.now(), role: "officer", text: shown ?? text, viaVoice }]);
      try {
        const r = await api<ChatReply>("/api/chat", { body: { message: text } });
        if (r.status === 401) {
          signedOut();
          return;
        }
        if (!r.ok) throw new Error("bad status");
        setMsgs((m) => [
          ...m,
          { id: Date.now() + 1, role: "assistant", text: r.data.reply, card: r.data.card, notice: r.data.notice, links: r.data.links.filter((l) => l.href.startsWith("/invoice/")) },
        ]);
        // built from the card's fields and fixed notice sentences, never from the reply text
        const spoken = [spokenNotice(r.data.notice?.code), spokenFor(r.data.card)].filter(Boolean).join(" ");
        voice.say(spoken || null);
      } catch {
        setMsgs((m) => [...m, { id: Date.now() + 1, role: "assistant", text: "Sorry, the server could not be reached. Nothing was booked. Please try again.", failed: true }]);
      } finally {
        setBusy(false);
      }
    },
    [busy, signedOut, voice],
  );

  function submit(e?: FormEvent) {
    e?.preventDefault();
    const t = input;
    const viaVoice = fromVoice.current;
    if (viaVoice && mightConfirm(t)) {
      // Safety: voice never says yes to anything. Bookings, cancels and "Did you mean" need a tap.
      voice.setNotice("Voice can't confirm anything. Tap the Yes or No button on the card instead.");
      setInput("");
      fromVoice.current = false;
      return;
    }
    setInput("");
    fromVoice.current = false;
    voice.setNotice("");
    send(t, undefined, viaVoice);
  }

  function change(text: string) {
    setInput(text);
    requestAnimationFrame(() => {
      inputRef.current?.focus();
      inputRef.current?.select();
    });
  }

  return (
    <div className="flex flex-1 flex-col">
      <div className="flex-1 space-y-4 px-3 pb-44 pt-4 sm:px-4">
        {msgs.length === 0 && (
          <div className="rounded-md border border-line bg-white p-4">
            <p className="font-semibold">Hello {me.name?.split(" ")[0]}.</p>
            <p className="mt-1 text-sm text-ink-muted">
              Tell me the product and how many you need. Prices are checked against your home warehouse, {me.home}, and nearby warehouses.
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              {EXAMPLES.map((x) => (
                <Button key={x} variant="secondary" className="min-h-9 text-xs" onClick={() => send(x)}>
                  {x}
                </Button>
              ))}
            </div>
          </div>
        )}
        {msgs.map((m) =>
          m.role === "officer" ? (
            <div key={m.id} className="flex flex-col items-end">
              {m.viaVoice && <span className="mb-0.5 text-xs font-semibold text-ink-muted">You said</span>}
              <p className="max-w-[85%] whitespace-pre-line rounded-md bg-charcoal px-3 py-2 text-sm text-white">{m.text}</p>
            </div>
          ) : (
            <div key={m.id} className="max-w-full">
              <div className={`rounded-md border bg-white/95 p-3 sm:p-4 ${m.failed ? "border-red-300" : "border-line"}`}>
                {m.card && m.notice && (
                  <p role="status" className="mb-3 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm font-semibold">
                    {m.notice.text}
                  </p>
                )}
                {m.card ? (
                  <CardView
                    card={m.card}
                    text={m.text}
                    live={m.card.type === "quote" ? m.card.quote_id === latestQuote?.quote_id : m.id === lastAssistant}
                    busy={busy}
                    send={send}
                    change={change}
                    refreshMessage={latestQuote?.refresh_message ?? null}
                  />
                ) : (
                  <p className="whitespace-pre-line text-sm">{m.text}</p>
                )}
                {!m.card && m.links?.map((l) => (
                  <a key={l.href} href={l.href} target="_blank" rel="noopener" className="mt-2 block text-sm font-semibold underline underline-offset-4">
                    {l.text}
                  </a>
                ))}
              </div>
            </div>
          ),
        )}
        {busy && <p className="text-sm text-ink-muted" role="status">Checking…</p>}
        <div ref={endRef} />
      </div>

      <form onSubmit={submit} className="fixed inset-x-0 bottom-14 z-10 border-t border-line bg-white">
        <VoiceBar voice={voice} />
        <div className="mx-auto flex max-w-3xl items-end gap-2 px-3 py-2">
          <textarea
            ref={inputRef}
            rows={1}
            maxLength={500}
            value={input}
            onChange={(e) => {
              setInput(e.target.value);
              if (!e.target.value) fromVoice.current = false;
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                submit();
              }
            }}
            placeholder="Product and quantity…"
            aria-label="Message"
            className="max-h-32 min-h-11 flex-1 resize-none rounded-md border border-neutral-400 px-3 py-2.5 text-base"
          />
          <MicButton voice={voice} disabled={busy} />
          <Button type="submit" disabled={busy || !input.trim()}>
            Send
          </Button>
        </div>
      </form>
    </div>
  );
}
