"use client";
// Renders the structured cards FastAPI returns with each chat reply (app/cards.py). Buttons send
// the card's own action messages back to the chat; nothing here builds agent wording or parses text.
import Link from "next/link";
import { useEffect, useState } from "react";
import { dateTimeIST, money, plural, qty, timeIST, UNIT_NAMES } from "@/lib/api";
import type { Card, ConfirmCard, ErrorCard, OrderCard, QuestionCard, QuoteCard, QuoteOption } from "@/lib/types";
import { Button, Note, StatusBadge } from "./ui";

export type Send = (message: string, shown?: string) => void;

type Props = {
  card: Card;
  text: string;
  live: boolean; // buttons work only on the latest question / confirmation, and the latest quote
  busy: boolean;
  send: Send;
  change: (text: string) => void;
  refreshMessage: string | null; // the latest quote's request, for "Get a fresh quote"
  inCall?: boolean; // a live call is on: bookings are confirmed by voice, so no Yes/No buttons for them
};

function useNow(active: boolean) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [active]);
  return now;
}

function Validity({ expiresAt, onExpired }: { expiresAt: string | null; onExpired?: (expired: boolean) => void }) {
  const end = expiresAt ? new Date(expiresAt).getTime() : 0;
  const now = useNow(Boolean(expiresAt) && Date.now() < end);
  const left = Math.max(0, Math.floor((end - now) / 1000));
  const expired = Boolean(expiresAt) && left === 0;
  useEffect(() => {
    onExpired?.(expired);
  }, [expired, onExpired]);
  if (!expiresAt) return null;
  if (expired)
    return (
      <p className="text-sm font-semibold text-red-800">
        Quote expired at {timeIST(expiresAt)}. Prices and stock must be checked again.
      </p>
    );
  const mm = Math.floor(left / 60);
  const ss = String(left % 60).padStart(2, "0");
  return (
    <p className="text-sm text-ink-muted">
      Price valid until <span className="font-semibold text-charcoal">{timeIST(expiresAt)}</span> ({mm}:{ss} left)
    </p>
  );
}

function Title({ children }: { children: React.ReactNode }) {
  return <h3 className="text-xs font-bold uppercase tracking-wide text-ink-muted">{children}</h3>;
}

// ---------------------------------------------------------------- prices

const isSet = (x: string | null | undefined) => x !== null && x !== undefined;

/** Goods and delivery in small text: "Goods ₹176.20 + delivery ₹265.00". */
export function Breakdown({ goods, delivery, home }: { goods: string; delivery: string | null | undefined; home?: boolean }) {
  return (
    <span className="text-xs text-ink-muted tabular-nums">
      Goods {money(goods)} +{" "}
      {isSet(delivery) ? (Number(delivery) === 0 && home ? "no delivery charge (home)" : `delivery ${money(delivery)}`) : "delivery not available"}
    </span>
  );
}

/** The one final price: delivered (goods + delivery) when set; else the goods total with "not set". */
function FinalPrice({ goods, delivery, delivered, set, big, home }: {
  goods: string; delivery?: string | null; delivered?: string | null; set: boolean; big?: boolean; home?: boolean;
}) {
  if (!set)
    return (
      <span className="flex flex-col items-end">
        <span className={`${big ? "text-xl" : "text-base"} font-bold tabular-nums whitespace-nowrap`}>{money(goods)}</span>
        <span className="text-xs text-ink-muted">goods only · delivery charge not set</span>
      </span>
    );
  return (
    <span className="flex flex-col items-end text-right">
      <span className={`${big ? "text-xl" : "text-base"} font-bold tabular-nums whitespace-nowrap`}>
        {isSet(delivered) ? money(delivered) : "not available"}
      </span>
      <span className="text-xs font-semibold text-ink-muted">delivered</span>
      <Breakdown goods={goods} delivery={delivery} home={home} />
    </span>
  );
}

// ---------------------------------------------------------------- quote

function versusHome(o: QuoteOption, unit: string, set: boolean) {
  if (set) {
    if (!isSet(o.vs_home_delivered)) return null;
    const d = Number(o.vs_home_delivered);
    if (d === 0) return "Same delivered price as home";
    return `${money(Math.abs(d))} ${d > 0 ? "more" : "less"} than home, delivered`;
  }
  if (o.vs_home_per_unit === null) return null;
  const d = Number(o.vs_home_per_unit);
  if (d === 0) return "Same price as home";
  return `${money(Math.abs(d))} per ${unit} ${d > 0 ? "more" : "less"} than home`;
}

function OptionRow({ o, q, live, busy, send, expired, home }: {
  o: QuoteOption; q: QuoteCard; live: boolean; busy: boolean; send: Send; expired: boolean; home?: boolean;
}) {
  const set = q.delivery_charge_status === "set";
  const vs = versusHome(o, q.unit, set);
  return (
    <div className={`flex flex-col gap-3 p-4 ${home ? "border-l-4 border-hesa" : ""}`}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="font-semibold break-words">{o.warehouse}</p>
          <p className="text-xs text-ink-muted">
            {home ? "Your home warehouse" : [o.district, o.state].filter(Boolean).join(", ")}
            {!home && o.distance_km !== null && <> · about {Number(o.distance_km).toLocaleString("en-IN", { maximumFractionDigits: 1 })} km (straight line)</>}
          </p>
          <p className="text-xs text-ink-muted tabular-nums">
            {money(o.unit_price)} per {q.unit}
          </p>
        </div>
        <FinalPrice goods={o.goods_total} delivery={o.delivery_rs} delivered={o.delivered_total} set={set} big={home} home={o.is_home} />
      </div>
      <div className="flex items-end justify-between gap-3">
        <div className="text-sm">{vs && <p className="text-xs text-ink-muted">{vs}</p>}</div>
        {o.actions.map((a) => (
          <Button
            key={a.message}
            variant={home ? "primary" : "secondary"}
            disabled={!live || busy || expired}
            onClick={() => send(a.message, `Book ${o.warehouse}`)}
          >
            {a.label}
          </Button>
        ))}
      </div>
    </div>
  );
}

const NOT_QUOTED: Record<string, (q: QuoteCard) => string> = {
  no_single_warehouse: (q) =>
    `No single warehouse within your allowed area has ${qty(q.qty)} ${q.units}. Sellable across all warehouses: ${qty(q.total_sellable_qty)}.`,
  outside_policy: () => "Only warehouses outside your allowed area (enabled states and distance limit) hold the full quantity.",
  unavailable: (q) =>
    `Not enough stock. Sellable across all warehouses: ${qty(q.total_sellable_qty)}, short by ${qty(q.short_qty)}. Recorded as unmet demand.`,
  needs_manual_price: () => "A warehouse holds this, but its price needs to be set by hand, so it can't be quoted now.",
};

function QuoteView({ q, live, busy, send, change }: { q: QuoteCard; live: boolean; busy: boolean; send: Send; change: (t: string) => void }) {
  const [expired, setExpired] = useState(false);
  const quoted = q.status === "quoted";
  return (
    <div className="flex flex-col gap-3">
      {q.match && (
        <div className="flex items-start justify-between gap-3 rounded-md border border-line bg-white p-4">
          <div>
            <Title>Matched product</Title>
            <p className="mt-1 font-semibold">{q.match.product}</p>
            <p className="text-sm text-ink-muted">
              SKU {q.match.sku} · {q.match.pack}
            </p>
            <p className="mt-1 text-sm">
              Quantity <span className="font-semibold">{qty(q.match.qty)} {q.match.units}</span>
              {q.total_pieces && <span className="text-ink-muted"> · {qty(q.total_pieces)} pieces in all</span>}
            </p>
          </div>
          <Button variant="secondary" disabled={busy} onClick={() => change(q.match!.change_text)}>
            Change
          </Button>
        </div>
      )}

      <Validity expiresAt={q.expires_at} onExpired={setExpired} />
      {expired && live && q.refresh_message && (
        <Button disabled={busy} onClick={() => send(q.refresh_message!, "Get a fresh quote")}>
          Get a fresh quote
        </Button>
      )}

      {quoted && (
        <>
          {q.home ? (
            <div className="overflow-hidden rounded-md border border-line bg-white">
              <OptionRow o={q.home} q={q} live={live} busy={busy} send={send} expired={expired} home />
            </div>
          ) : (
            <Note tone="warn">
              {q.home_ref
                ? `Your home warehouse ${q.home_warehouse ?? ""} has only ${qty(q.home_ref.qty)} ${plural(q.unit, q.home_ref.qty)}, at ${money(q.home_ref.unit_price)} per ${q.unit}.`
                : `Your home warehouse ${q.home_warehouse ?? ""} has no priced stock of this.`}
            </Note>
          )}
          {q.nearby.length > 0 ? (
            <div className="flex flex-col gap-2">
              <Title>{q.home ? "Nearby warehouses" : "Nearest warehouses with the full quantity"}</Title>
              <div className="divide-y divide-line overflow-hidden rounded-md border border-line bg-white">
                {q.nearby.map((o) => (
                  <OptionRow key={o.option_no} o={o} q={q} live={live} busy={busy} send={send} expired={expired} />
                ))}
              </div>
            </div>
          ) : null}
        </>
      )}

      {q.status === "split_plan" && q.split && (() => {
        const home = q.split!.parts.find((p) => p.is_home);
        const others = q.split!.parts.filter((p) => !p.is_home);
        return (
          <Note tone="warn">
            {home
              ? `Your home warehouse ${q.home_warehouse ?? ""} has ${qty(home.qty)} ${plural(q.unit, home.qty)}; the rest comes from ${others.length === 1 ? "another warehouse" : "other warehouses"}.`
              : `Your home warehouse ${q.home_warehouse ?? ""} does not have it; ${others.map((p) => p.warehouse).join(" and ")} will send it.`}
          </Note>
        );
      })()}

      {!quoted && NOT_QUOTED[q.status] && <Note tone="warn">{NOT_QUOTED[q.status](q)}</Note>}

      {q.split && (
        <div className="flex flex-col gap-2">
          <Title>
            {q.status === "unavailable"
              ? "Where the stock is (within your allowed area)"
              : q.split.parts.length > 1
                ? "Home first, then the nearest warehouses (all parts or none)"
                : "Supplying warehouse"}
          </Title>
          <div className="rounded-md border border-line bg-white">
            <ul className="divide-y divide-line">
              {q.split.parts.map((p) => (
                <li key={p.part_no} className="flex items-start justify-between gap-3 px-4 py-3 text-sm">
                  <span className="min-w-0">
                    <span className="font-semibold break-words">{p.warehouse}</span>
                    {p.is_home && <span className="text-ink-muted"> (home)</span>}
                    <span className="block text-xs text-ink-muted">
                      {qty(p.qty)} {plural(q.unit, p.qty)} at {money(p.unit_price)} per {q.unit}
                      {!p.is_home && p.distance_km && <> · about {Number(p.distance_km).toLocaleString("en-IN", { maximumFractionDigits: 1 })} km</>}
                    </span>
                  </span>
                  <FinalPrice goods={p.goods_total} delivery={p.delivery_rs} delivered={p.delivered_total} set={q.delivery_charge_status === "set"} home={p.is_home} />
                </li>
              ))}
            </ul>
            <div className="flex items-end justify-between gap-3 border-t border-line p-4">
              <div className="text-sm">
                {q.delivery_charge_status === "set" ? (
                  <>
                    <p>
                      All parts, delivered{" "}
                      <span className="font-bold tabular-nums whitespace-nowrap">
                        {isSet(q.split.delivered_total) ? money(q.split.delivered_total) : "not available"}
                      </span>
                    </p>
                    <Breakdown goods={q.split.goods_total} delivery={q.split.delivery_rs} />
                    {q.split.parts.length > 1 && (
                      <p className="text-xs text-ink-muted">Every supplying warehouse must approve its part. If one rejects, the whole order is cancelled.</p>
                    )}
                  </>
                ) : (
                  <>
                    <p>
                      Combined goods total <span className="font-semibold tabular-nums whitespace-nowrap">{money(q.split.goods_total)}</span>
                    </p>
                    <p className="text-xs text-ink-muted">Delivery charge not set · every supplying manager must approve</p>
                  </>
                )}
                {!q.split.complete && (
                  <p className="text-xs text-red-800">
                    {q.status === "unavailable"
                      ? `Together ${qty(q.split.covered_qty)} of ${qty(q.qty)} ${q.units}. Ask for a new quote for what is available; nothing is booked until you say yes.`
                      : `Covers only ${qty(q.split.covered_qty)} of ${qty(q.qty)} ${q.units}; it can't be booked.`}
                  </p>
                )}
              </div>
              {q.split.actions.map((a) => (
                <Button key={a.message} disabled={!live || busy || expired} onClick={() => send(a.message, a.label)}>
                  {a.label}
                </Button>
              ))}
            </div>
          </div>
        </div>
      )}

      {(quoted || q.split?.complete) && (
      <p className="text-xs text-ink-muted">
        {q.delivery_charge_status === "set"
          ? `Prices are delivered to your home warehouse${q.deliver_to ? `, ${q.deliver_to}` : ""}: goods plus delivery from each other warehouse (placeholder rate). Nothing is booked until you confirm.`
          : "Goods price only. Delivery charge not set. Nothing is booked until you confirm."}
      </p>
      )}
      {q.policy_text && (
        <details className="text-xs text-ink-muted">
          <summary className="cursor-pointer">Policy</summary>
          <p className="mt-1">{q.policy_text}</p>
        </details>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- questions

function QuestionView({ c, text, live, busy, send }: { c: QuestionCard; text: string; live: boolean; busy: boolean; send: Send }) {
  const [n, setN] = useState("");
  if (c.ask === "no_stock")
    return (
      <Note tone="warn">
        {c.where === "outside"
          ? `${c.product} is available only in warehouses outside your area, so it can't be booked from here. It is in ${(c.regions ?? []).join(", ")}. Ask your manager or head office. Tell me another product.`
          : `${c.product} is finished in all your warehouses. Tell me another product.`}
      </Note>
    );
  if (c.ask === "product")
    return (
      <div className="flex flex-col gap-2">
        {c.unavailable && (
          <Note tone="warn">
            {c.unavailable.where === "outside"
              ? `${c.unavailable.product} is available only in warehouses outside your area, so it can't be booked from here. It is in ${c.unavailable.regions.join(", ")}. Ask your manager or head office.`
              : `${c.unavailable.product} is finished in all your warehouses.`}
          </Note>
        )}
        <p className="text-sm font-semibold">
          {c.unavailable ? "Similar products in stock. Which one do you want?" : (c.items?.some((i) => i.stock) ? "These products in stock match. Which one do you mean?" : "These products match. Which one do you mean?")}
        </p>
        <ul className="divide-y divide-line overflow-hidden rounded-md border border-line bg-white">
          {c.items?.map((i) => (
            <li key={i.n}>
              <button
                type="button"
                disabled={!live || busy}
                onClick={() => send(i.actions[0].message, i.product)}
                className="flex min-h-12 w-full items-center justify-between gap-3 px-4 py-2 text-left text-sm hover:bg-hesa-soft disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:bg-white"
              >
                <span>
                  <span className="font-semibold">{i.product}</span>
                  <span className="block text-xs text-ink-muted">SKU {i.sku}</span>
                  {i.stock && <span className="block text-xs font-semibold text-green-800">{i.stock}</span>}
                </span>
                <span aria-hidden className="text-ink-muted">›</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    );
  if (c.ask === "pack")
    return (
      <div className="flex flex-col gap-2">
        {c.note && <Note tone="warn">{c.note}</Note>}
        <p className="text-sm font-semibold">
          {(c.items?.length ?? 0) > 1 ? `${c.product} comes in more than one pack. Which one?` : `${c.product} comes in this pack. Choose it, then say how many.`}
        </p>
        <ul className="divide-y divide-line overflow-hidden rounded-md border border-line bg-white">
          {c.items?.map((i) => (
            <li key={i.n}>
              <button
                type="button"
                disabled={!live || busy}
                onClick={() => send(i.actions[0].message, i.pack)}
                className="flex min-h-12 w-full items-center justify-between gap-3 px-4 py-2 text-left text-sm hover:bg-hesa-soft disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:bg-white"
              >
                <span>
                  <span className="font-semibold">{i.pack}</span>
                  <span className="block text-xs text-ink-muted">
                    {qty(i.home_qty)} at your home warehouse · {qty(i.total_qty)} {c.in_area ? "in your area" : "across all warehouses"}
                  </span>
                </span>
                <span aria-hidden className="text-ink-muted">›</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    );
  if (c.ask === "confirm")
    return (
      <div className="flex flex-col gap-3">
        <p className="text-sm">
          Did you mean <span className="font-semibold">{c.product}</span> <span className="text-ink-muted">(SKU {c.sku})</span>?
        </p>
        <div className="flex gap-2">
          {c.actions?.map((a) => (
            <Button key={a.message} variant={a.message === "yes" ? "primary" : "secondary"} disabled={!live || busy} onClick={() => send(a.message, a.label)}>
              {a.label}
            </Button>
          ))}
        </div>
      </div>
    );
  // quantity
  const unit = c.unit ?? "unit";
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (/^\d{1,7}$/.test(n)) send(n, `${n} ${plural(unit, n)}`);
      }}
    >
      <p className="text-sm">
        <span className="font-semibold">{c.product}</span>, {c.pack}. How many {plural(unit, 2)} do you need?
      </p>
      <div className="flex gap-2">
        <input
          className="min-h-11 w-32 rounded-md border border-neutral-400 px-3 text-base"
          inputMode="numeric"
          pattern="[0-9]*"
          aria-label={`Number of ${plural(unit, 2)}`}
          value={n}
          disabled={!live || busy}
          onChange={(e) => setN(e.target.value.replace(/\D/g, ""))}
        />
        <Button type="submit" disabled={!live || busy || !n}>
          Get price
        </Button>
      </div>
    </form>
  );
}

// ---------------------------------------------------------------- confirmation

function ConfirmView({ c, live, busy, send, inCall }: { c: ConfirmCard; live: boolean; busy: boolean; send: Send; inCall?: boolean }) {
  const [expired, setExpired] = useState(false);
  if (c.action === "cancel") {
    const unit = UNIT_NAMES[c.uom_code ?? ""] ?? c.uom_code ?? "";
    return (
      <div className="flex flex-col gap-3">
        <p className="font-semibold">Cancel order #{c.order_id}?</p>
        <p className="text-sm">
          {qty(c.qty)} {plural(unit, c.qty ?? 0)} of {c.product} · {c.status_text}
        </p>
        <p className="text-sm text-ink-muted">The held stock will be released.</p>
        <div className="flex gap-2">
          <Button variant="danger" disabled={!live || busy} onClick={() => send("yes", "Yes, cancel")}>
            Yes, cancel
          </Button>
          <Button variant="secondary" disabled={!live || busy} onClick={() => send("no", "No")}>
            No
          </Button>
        </div>
      </div>
    );
  }
  const unit = UNIT_NAMES[c.uom_code ?? ""] ?? c.uom_code ?? "";
  const delivered = c.delivered_total !== undefined || c.delivery_rs !== undefined;
  return (
    <div className="flex flex-col gap-3">
      <p className="font-semibold">Confirm booking</p>
      <p className="text-sm">
        {qty(c.qty)} {plural(unit, c.qty ?? 0)} of <span className="font-semibold">{c.product}</span>{" "}
        <span className="text-ink-muted">(SKU {c.sku})</span>
        {c.order_type === "split" && " as a split order (all parts or none)"}
      </p>
      <ul className="divide-y divide-line rounded-md border border-line bg-white text-sm">
        {c.parts?.map((p, i) => (
          <li key={i} className="flex items-start justify-between gap-3 px-4 py-3">
            <span className="min-w-0">
              <span className="font-semibold break-words">{p.warehouse}</span>
              {p.is_home && <span className="text-ink-muted"> (home)</span>}
              <span className="block text-xs text-ink-muted">
                {qty(p.qty)} {plural(unit, p.qty)} at {money(p.unit_price)} per {unit}
              </span>
            </span>
            {delivered ? (
              <Breakdown goods={p.goods_total} delivery={p.delivery_rs} home={p.is_home} />
            ) : (
              <span className="font-semibold tabular-nums whitespace-nowrap">{money(p.goods_total)}</span>
            )}
          </li>
        ))}
        {delivered ? (
          <li className="flex items-start justify-between gap-3 px-4 py-3">
            <span>
              Delivered to {c.deliver_to ?? "your home warehouse"}
              <span className="block">
                <Breakdown goods={c.goods_total ?? "0"} delivery={c.delivery_rs} />
              </span>
            </span>
            <span className="text-lg font-bold tabular-nums whitespace-nowrap">
              {isSet(c.delivered_total) ? money(c.delivered_total) : "not available"}
            </span>
          </li>
        ) : (
          <>
            <li className="flex justify-between px-4 py-3">
              <span>Goods total</span>
              <span className="font-bold tabular-nums whitespace-nowrap">{money(c.goods_total)}</span>
            </li>
            <li className="flex justify-between px-4 py-3 text-ink-muted">
              <span>Delivery charge</span>
              <span>not set</span>
            </li>
          </>
        )}
      </ul>
      <p className="text-sm text-ink-muted">
        {c.hold_hours ? `The stock will be held for ${c.hold_hours} hours` : "The stock will be held"} for the warehouse
        manager&apos;s approval{c.order_type === "split" ? "; every supplying warehouse's manager must approve" : ""}.
      </p>
      <Validity expiresAt={c.expires_at ?? null} onExpired={setExpired} />
      {inCall && live ? (
        // During a call the booking is confirmed by voice: the assistant reads it back and books only on a
        // clear spoken yes (checked on the server). No Confirm button here.
        <Note tone="warn">On the call: listen to the read-back, then say yes to book or no to stop.</Note>
      ) : (
        <div className="flex gap-2">
          <Button disabled={!live || busy || expired} onClick={() => send("yes", "Yes, book")}>
            Yes, book
          </Button>
          <Button variant="secondary" disabled={!live || busy} onClick={() => send("no", "No")}>
            No
          </Button>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- order

export function OrderParts({ o }: { o: OrderCard["order"] }) {
  const unit = UNIT_NAMES[o.uom_code] ?? o.uom_code;
  return (
    <ul className="divide-y divide-line rounded-md border border-line bg-white text-sm">
      {o.parts.map((p) => {
        const state =
          ["dispatched", "delivered", "released"].includes(p.part_status)
            ? p.part_status
            : ({ pending: "waiting for approval", approved: "approved", rejected: "rejected" } as Record<string, string>)[p.decision ?? ""] ?? p.decision;
        return (
          <li key={p.part_no} className="flex items-start justify-between gap-3 px-4 py-3">
            <span>
              <span className="font-semibold">{p.warehouse}</span>
              <span className="block text-xs text-ink-muted">
                {qty(p.qty)} {plural(unit, p.qty)} at {money(p.unit_price)} · {state}
                {p.approver ? ` · ${p.approver}` : ""}
              </span>
              {p.reason && <span className="block text-xs text-red-800">{p.reason}</span>}
            </span>
            <span className="flex flex-col items-end">
              {isSet(p.delivery_rs) ? (
                <>
                  {/* One delivered total per warehouse: goods + that warehouse's delivery charge (paise, no float drift). */}
                  <span className="font-semibold tabular-nums whitespace-nowrap">
                    {money((Math.round(Number(p.line_total) * 100) + Math.round(Number(p.delivery_rs) * 100)) / 100)}
                  </span>
                  <span className="text-xs text-ink-muted tabular-nums whitespace-nowrap">
                    goods {money(p.line_total)} + delivery {money(p.delivery_rs)}
                  </span>
                </>
              ) : (
                <span className="font-semibold tabular-nums whitespace-nowrap">{money(p.line_total)}</span>
              )}
            </span>
          </li>
        );
      })}
      {o.parts.length > 1 && (
        <li className="px-4 py-2 text-xs text-ink-muted">
          Split order: every warehouse must approve its part. If one rejects, or nobody decides before the hold ends, the
          whole order is closed and all held stock is released.
        </li>
      )}
    </ul>
  );
}

function OrderView({ c }: { c: OrderCard }) {
  const o = c.order;
  const unit = UNIT_NAMES[o.uom_code] ?? o.uom_code;
  const head =
    c.event === "booked" ? `Booked order #${o.order_id}` : c.event === "already_booked" ? `Order #${o.order_id} is already booked` : `Order #${o.order_id}`;
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="font-semibold">{head}</p>
        <StatusBadge status={o.status} text={o.status_text} />
      </div>
      {c.event === "already_booked" && <Note>Nothing new was booked.</Note>}
      <p className="text-sm">
        {qty(o.qty)} {plural(unit, o.qty)} of <span className="font-semibold">{o.product}</span>
        {isSet(o.delivered_total) ? (
          <>
            {" "}· delivered to {o.home_warehouse}{" "}
            <span className="font-bold tabular-nums whitespace-nowrap">{money(o.delivered_total)}</span>
            <span className="block">
              <Breakdown goods={o.goods_total} delivery={o.delivery_total} />
            </span>
          </>
        ) : (
          <>
            {" "}· goods total <span className="font-semibold tabular-nums whitespace-nowrap">{money(o.goods_total)}</span> · delivery
            charge not set
          </>
        )}
      </p>
      <OrderParts o={o} />
      {o.status === "pending_approval" && o.hold_until && (
        <p className="text-sm text-ink-muted">
          Stock is held until {dateTimeIST(o.hold_until)}; without approval by then it is released.
        </p>
      )}
      {o.closed_reason && <Note>{o.closed_reason}</Note>}
      <div className="flex flex-wrap gap-4 text-sm font-semibold">
        <a href={o.invoice_href} target="_blank" rel="noopener" className="underline underline-offset-4">
          Proforma invoice {o.invoice_no}
        </a>
        <Link href="/orders" className="underline underline-offset-4">
          My Orders
        </Link>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- errors and small cards

const ERROR_TITLE: Record<string, string> = {
  quote_expired: "Quote expired",
  quote_changed: "Prices or allowed area changed",
  not_enough_stock: "Not enough stock now",
  already_booked: "Already booked",
  booking_failed: "Booking failed",
  no_quote: "No quote yet",
  nothing_pending: "Nothing to confirm",
  order_not_found: "Order not found",
  cannot_cancel: "Can't cancel",
  nothing_to_cancel: "Nothing to cancel",
  cancel_failed: "Cancel failed",
  quote_failed: "No quote",
};
const NEEDS_FRESH_QUOTE = new Set(["quote_expired", "quote_changed", "not_enough_stock"]);

function ErrorView({ c, text, live, busy, send, refreshMessage }: { c: ErrorCard; text: string; live: boolean; busy: boolean; send: Send; refreshMessage: string | null }) {
  return (
    <div className="flex flex-col gap-3">
      <p className="font-semibold text-red-800">{ERROR_TITLE[c.code] ?? "Could not complete"}</p>
      <p className="whitespace-pre-line text-sm">{text}</p>
      {NEEDS_FRESH_QUOTE.has(c.code) && live && refreshMessage && (
        <Button disabled={busy} onClick={() => send(refreshMessage, "Get a fresh quote")}>
          Get a fresh quote
        </Button>
      )}
    </div>
  );
}

export default function CardView({ card, text, live, busy, send, change, refreshMessage, inCall }: Props) {
  switch (card.type) {
    case "quote":
      return <QuoteView q={card} live={live} busy={busy} send={send} change={change} />;
    case "question":
      return <QuestionView c={card} text={text} live={live} busy={busy} send={send} />;
    case "confirm":
      return <ConfirmView c={card} live={live} busy={busy} send={send} inCall={inCall} />;
    case "order":
      return <OrderView c={card} />;
    case "error":
      return <ErrorView c={card} text={text} live={live} busy={busy} send={send} refreshMessage={refreshMessage} />;
    case "cancelled":
      return (
        <div className="flex flex-col gap-2">
          <p className="text-sm">{text}</p>
          <Link href="/orders" className="text-sm font-semibold underline underline-offset-4">
            My Orders
          </Link>
        </div>
      );
    case "orders_link":
      return (
        <div className="flex flex-col gap-2">
          <p className="text-sm">Your orders, with status, invoices and cancel, are on the My Orders screen.</p>
          <Link href="/orders" className="text-sm font-semibold underline underline-offset-4">
            Open My Orders
          </Link>
        </div>
      );
    default:
      return <p className="whitespace-pre-line text-sm">{text}</p>;
  }
}
