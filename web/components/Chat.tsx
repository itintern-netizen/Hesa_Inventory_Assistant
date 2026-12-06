"use client";
// Chat screen. Every message goes to FastAPI /api/chat (Supervisor agent); replies come back with
// fixed-wording text and a structured card. The conversation is kept for this browser tab only.
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { api, dateTimeIST, money, qty } from "@/lib/api";
import type { Card, ChatReply, Link as LinkT, Notice, OrderSummary } from "@/lib/types";
import CardView from "./ChatCards";
import { useSession } from "./Shell";
import { mightConfirm, spokenFor, spokenNotice } from "@/lib/spoken";
import { MicButton, useVoice, VoiceBar } from "./Voice";
import { CallButton, CallPanel, useLiveCall } from "./VoiceCall";
import { Button, Panel, StatusBadge } from "./ui";

type Msg = { id: number; role: "officer" | "assistant"; text: string; card?: Card | null; links?: LinkT[]; failed?: boolean; viaVoice?: boolean; viaCall?: boolean; notice?: Notice | null };

const STORE = "hesa.chat.v1";

/** Laptop/desktop right column: the officer's latest orders (FastAPI /api/orders, this officer only). */
function RecentOrders({ refreshKey, signedOut }: { refreshKey: number; signedOut: () => void }) {
  const [orders, setOrders] = useState<OrderSummary[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    const load = async () => {
      try {
        const r = await api<{ orders: OrderSummary[] }>("/api/orders");
        if (!live) return;
        if (r.status === 401) return signedOut();
        if (r.ok) {
          setOrders(r.data.orders.slice(0, 5));
          setError("");
        } else setError("Orders could not be read just now.");
      } catch {
        if (live) setError("The server could not be reached.");
      }
    };
    void load();
    const id = setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, 30_000);
    return () => {
      live = false;
      clearInterval(id);
    };
  }, [refreshKey, signedOut]);

  return (
    <Panel>
      <div className="flex items-center justify-between border-b border-line px-4 py-3">
        <h2 className="text-xs font-bold uppercase tracking-wide text-ink-muted">Recent orders</h2>
        <Link href="/orders" className="text-sm font-semibold underline underline-offset-4">
          All orders
        </Link>
      </div>
      {error && <p className="px-4 py-3 text-sm text-red-800">{error}</p>}
      {orders === null && !error && <p className="px-4 py-3 text-sm text-ink-muted">Loading…</p>}
      {orders?.length === 0 && <p className="px-4 py-3 text-sm text-ink-muted">No orders yet.</p>}
      {orders && orders.length > 0 && (
        <ul className="divide-y divide-line">
          {orders.map((o) => (
            <li key={o.order_id} className="flex items-start justify-between gap-3 px-4 py-3 text-sm">
              <span className="min-w-0">
                <span className="font-semibold">#{o.order_id}</span> <span className="break-words">{o.product}</span>
                <span className="block text-xs text-ink-muted">
                  {qty(o.qty)} {o.units} · {dateTimeIST(o.created_at)}
                </span>
              </span>
              <span className="flex shrink-0 flex-col items-end gap-1">
                <StatusBadge status={o.status} text={o.status_text} />
                <span className="text-xs font-semibold tabular-nums">
                  {o.delivered_total ? `${money(o.delivered_total)} delivered` : money(o.goods_total)}
                </span>
              </span>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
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
  // Real-time call: the agent's tool results arrive here as the same replies /api/chat gives.
  const call = useLiveCall((asked, reply) => {
    const t = Date.now();
    setMsgs((m) => [
      ...m,
      { id: t, role: "officer", text: asked, viaCall: true },
      { id: t + 1, role: "assistant", text: reply.reply, card: reply.card, notice: reply.notice, links: reply.links.filter((l) => l.href.startsWith("/invoice/")) },
    ]);
  }, signedOut);
  const callRef = useRef(call);
  callRef.current = call;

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

  // Recent orders (desktop column) reload when an order is booked, shown or cancelled in the chat.
  const ordersKey = useMemo(() => msgs.filter((m) => m.card?.type === "order" || m.card?.type === "cancelled").length, [msgs]);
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
        if (callRef.current.active) {
          // In a call the agent speaks; tell it what the screen did (e.g. Confirm was tapped).
          // `say` holds the full words from the card (options, stock, distance, delivered price).
          callRef.current.reportCardResult(r.data.say || r.data.reply);
          return;
        }
        // built from the card's fields (server `say`, else spoken.ts) and fixed notice sentences
        const spoken = [spokenNotice(r.data.notice?.code), r.data.say || spokenFor(r.data.card)].filter(Boolean).join(" ");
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

  const cardProps = { busy, send, change, refreshMessage: latestQuote?.refresh_message ?? null, inCall: call.active };

  return (
    // Phone and tablet: one column, input fixed above the bottom navigation (unchanged).
    // Laptop/desktop (lg, 1024px+): two columns under the header; left = call, chat and input; right =
    // current quote and recent orders. Each column scrolls on its own; the page never scrolls sideways.
    <div className="flex flex-1 flex-col lg:grid lg:h-[calc(100dvh-4rem)] lg:grid-cols-[minmax(0,1fr)_minmax(360px,440px)] lg:overflow-hidden xl:grid-cols-[minmax(0,1fr)_500px]">
    <section className="flex min-w-0 flex-1 flex-col lg:min-h-0 lg:border-r lg:border-line">
      <div className={`flex-1 space-y-4 px-3 pt-4 sm:px-4 ${call.active ? "pb-80" : "pb-44"} lg:min-h-0 lg:overflow-y-auto lg:px-6 lg:pb-6`}>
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
              {m.viaCall && <span className="mb-0.5 text-xs font-semibold text-ink-muted">From the call</span>}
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
                {m.card && m.card.type === "quote" && m.card.quote_id === latestQuote?.quote_id ? (
                  <>
                    {/* the current quote: here on phones and tablets, in the right column on desktop */}
                    <div className="lg:hidden">
                      <CardView card={m.card} text={m.text} live {...cardProps} />
                    </div>
                    <p className="hidden text-sm text-ink-muted lg:block">
                      Quote for <span className="font-semibold text-charcoal">{m.card.product}</span> is shown under Current quote on the right.
                    </p>
                  </>
                ) : m.card ? (
                  <CardView
                    card={m.card}
                    text={m.text}
                    live={m.card.type === "quote" ? m.card.quote_id === latestQuote?.quote_id : m.id === lastAssistant}
                    {...cardProps}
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

      <form onSubmit={submit} className="fixed inset-x-0 bottom-14 z-10 border-t border-line bg-white lg:static lg:z-auto lg:pb-2">
        <CallPanel call={call} />
        <VoiceBar voice={voice} extra={<CallButton call={call} disabled={busy} />} />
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
          <MicButton voice={voice} disabled={busy || call.active} />
          <Button type="submit" disabled={busy || !input.trim()}>
            Send
          </Button>
        </div>
      </form>
    </section>

    <aside className="hidden min-w-0 flex-col gap-4 overflow-y-auto bg-white/70 p-4 lg:flex lg:min-h-0 xl:p-6" aria-label="Current quote and recent orders">
      <Panel>
        <h2 className="border-b border-line px-4 py-3 text-xs font-bold uppercase tracking-wide text-ink-muted">Current quote</h2>
        <div className="p-4">
          {latestQuote ? (
            <CardView card={latestQuote} text="" live {...cardProps} />
          ) : (
            <p className="text-sm text-ink-muted">No quote yet. Say or type a product and how many you need.</p>
          )}
        </div>
      </Panel>
      <RecentOrders refreshKey={ordersKey} signedOut={signedOut} />
    </aside>
    </div>
  );
}
