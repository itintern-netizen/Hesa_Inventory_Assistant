"use client";
// Warehouse manager app: orders that need this manager's warehouse, by tab, with Approve, Reject,
// Dispatch and Mark delivered; plus stock transfers (Outgoing: Dispatch, Incoming: Receive). Everything goes to the existing FastAPI /api/manager/* endpoints,
// which take the manager and warehouse from the session cookie. Each action needs a confirm tap;
// the procedures check every rule again.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import {
  ACTION_LABEL,
  actionsFor,
  confirmText,
  requestFor,
  tabOf,
  TABS,
  type Action,
  type ManagerMe,
  type ManagerOrder,
  type Tab,
} from "@/lib/manager";
import SignIn from "./SignIn";
import { ManagerTransfers, useManagerTransfers, waitingCount } from "./Transfers";
import { Button, Note, Panel, StatusBadge } from "./ui";

type Flash = { ok: boolean; text: string } | null;

function OrderCard({ o, busy, run }: { o: ManagerOrder; busy: boolean; run: (a: Action, o: ManagerOrder, reason?: string) => Promise<void> }) {
  const [asking, setAsking] = useState<Action | null>(null);
  const [reason, setReason] = useState("");
  const actions = actionsFor(o);
  const c = asking ? confirmText(asking, o) : null;

  return (
    <li className="p-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="font-semibold">
            #{o.order_id} <span className="font-normal text-ink-muted">· {o.invoice_no}</span>
          </p>
          <p className="text-xs text-ink-muted">{o.created}</p>
        </div>
        <StatusBadge status={o.status} text={o.status_text} />
      </div>
      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-sm">
        <dt className="text-ink-muted">Officer</dt>
        <dd>
          {o.officer} <span className="text-ink-muted">· deliver to {o.deliver_to}</span>
        </dd>
        <dt className="text-ink-muted">Product</dt>
        <dd className="font-semibold">{o.product}</dd>
        <dt className="text-ink-muted">Quantity</dt>
        <dd>
          {o.qty} <span className="text-ink-muted">from {o.warehouse}</span>
        </dd>
        <dt className="text-ink-muted">Total</dt>
        <dd>
          {o.delivered ? (
            <>
              <span className="font-semibold tabular-nums whitespace-nowrap">{o.delivered}</span> <span className="text-ink-muted">delivered</span>
              <span className="block text-xs text-ink-muted">
                Goods {o.amount} ({o.price}) + delivery from this warehouse {o.delivery}
              </span>
            </>
          ) : (
            <>
              <span className="font-semibold tabular-nums whitespace-nowrap">{o.amount}</span> <span className="text-ink-muted">({o.price}, goods)</span>
              <span className="block text-xs text-ink-muted">Delivery from this warehouse: {o.delivery ?? "not set"}</span>
            </>
          )}
        </dd>
      </dl>
      {o.split && (
        <p className="mt-1 text-xs text-ink-muted">
          Split order from {o.parts} warehouses; shown here is only your part. It is ready for delivery only when every warehouse
          approves. If any warehouse rejects, or nobody decides before the hold ends, the whole order is closed and all held stock
          is released.
        </p>
      )}
      {o.status === "pending_approval" && o.decision === "approved" && <p className="mt-1 text-xs text-ink-muted">You approved. Waiting for the other warehouses.</p>}
      {o.hold_until && o.status === "pending_approval" && <p className="mt-1 text-xs text-ink-muted">Stock held until {o.hold_until}.</p>}
      <a href={`/invoice/${o.order_id}`} target="_blank" rel="noopener" className="mt-2 inline-block text-sm font-semibold underline underline-offset-4">
        Proforma invoice {o.invoice_no}
      </a>

      {c && asking ? (
        <div className="mt-3 flex flex-col gap-2 rounded-md border border-charcoal bg-neutral-50 p-3">
          <p className="text-sm font-semibold">{c.text}</p>
          {c.warn && <Note tone="warn">{c.warn}</Note>}
          {asking === "reject" && (
            <label className="flex flex-col gap-1 text-sm">
              Reason (optional, the officer sees it)
              <input
                className="min-h-11 rounded-md border border-neutral-400 px-3 text-base"
                maxLength={300}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              variant={asking === "reject" ? "danger" : "primary"}
              disabled={busy}
              onClick={async () => {
                await run(asking, o, reason);
                setAsking(null);
                setReason("");
              }}
            >
              {busy ? "Working…" : c.yes}
            </Button>
            <Button variant="secondary" disabled={busy} onClick={() => setAsking(null)}>
              No
            </Button>
          </div>
        </div>
      ) : (
        actions.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {actions.map((a) => (
              <Button key={a} variant={a === "reject" ? "danger" : a === "approve" || a === "deliver" ? "primary" : "secondary"} disabled={busy} onClick={() => setAsking(a)}>
                {ACTION_LABEL[a]}
              </Button>
            ))}
          </div>
        )
      )}
    </li>
  );
}

export default function ManagerApp() {
  const [me, setMe] = useState<ManagerMe | null>(null);
  const [orders, setOrders] = useState<ManagerOrder[] | null>(null);
  const [tab, setTab] = useState<Tab | "outgoing" | "incoming">("pending");
  const [busy, setBusy] = useState(false);
  const [flash, setFlash] = useState<Flash>(null);
  const [loadError, setLoadError] = useState("");
  const [newCount, setNewCount] = useState(0);
  const seen = useRef<Set<number> | null>(null); // pending order ids already shown
  const busyRef = useRef(false);
  busyRef.current = busy;

  const signedOut = useCallback(() => {
    setOrders(null);
    setMe({ signed_in: false });
  }, []);

  const loadOrders = useCallback(async () => {
    const r = await api<{ orders: ManagerOrder[]; message?: string }>("/api/manager/orders").catch(() => null);
    if (!r) return setLoadError("The server could not be reached. Is the FastAPI app running?");
    if (r.status === 401) return signedOut();
    if (!r.ok) return setLoadError(r.data.message ?? "Orders could not be read just now.");
    setLoadError("");
    const pending = r.data.orders.filter((o) => tabOf(o) === "pending").map((o) => o.order_id);
    if (seen.current) {
      const fresh = pending.filter((id) => !seen.current!.has(id)).length;
      if (fresh) setNewCount((n) => n + fresh);
    }
    seen.current = new Set([...(seen.current ?? []), ...pending]);
    setOrders(r.data.orders);
  }, [signedOut]);

  // Updates by itself: new orders appear without Refresh (every 5 s while the page is visible,
  // and at once when the tab comes back into view). Skipped while an action is running.
  useEffect(() => {
    if (!me?.signed_in) return;
    const tick = () => {
      if (document.visibilityState === "visible" && !busyRef.current) void loadOrders();
    };
    const id = setInterval(tick, 5_000);
    document.addEventListener("visibilitychange", tick);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [me?.signed_in, loadOrders]);

  const loadMe = useCallback(async () => {
    const r = await api<ManagerMe>("/api/manager/me").catch(() => null);
    const m = r?.ok ? r.data : { signed_in: false };
    setMe(m);
    if (m.signed_in) loadOrders();
  }, [loadOrders]);

  useEffect(() => {
    loadMe();
  }, [loadMe]);

  const transfers = useManagerTransfers(Boolean(me?.signed_in), signedOut);

  async function signOut() {
    await api("/api/manager/logout", { body: {} }).catch(() => undefined);
    signedOut();
  }

  async function run(a: Action, o: ManagerOrder, reason?: string) {
    setBusy(true);
    setFlash(null);
    const req = requestFor(a, o.order_id, reason);
    const r = await api<{ ok: boolean; message: string }>(req.path, { body: req.body }).catch(() => null);
    setBusy(false);
    if (!r) return setFlash({ ok: false, text: "The server could not be reached. Nothing changed." });
    if (r.status === 401) return signedOut();
    setFlash({ ok: r.ok, text: r.data.message });
    await loadOrders();
  }

  const byTab = useMemo(() => {
    const m: Record<Tab, ManagerOrder[]> = { pending: [], ready: [], dispatched: [], delivered: [] };
    for (const o of orders ?? []) {
      const t = tabOf(o);
      if (t) m[t].push(o);
    }
    return m;
  }, [orders]);

  return (
    <div className="mx-auto flex min-h-dvh w-full max-w-5xl flex-col lg:max-w-none">
      <header className="sticky top-0 z-20 flex items-center justify-between border-b-4 border-hesa bg-charcoal px-4 py-3 text-white lg:px-6">
        <span className="text-lg font-bold tracking-tight">
          Hesa Stock <span className="ml-1 text-sm font-semibold text-neutral-300">Approvals</span>
        </span>
        {me?.signed_in && (
          <div className="flex items-center gap-3 text-right text-xs">
            <span className="leading-tight">
              <span className="block font-semibold">{me.name}</span>
              <span className="block text-neutral-300">{me.warehouse}</span>
            </span>
            <button type="button" onClick={signOut} className="min-h-9 rounded-md border border-neutral-500 px-2 text-xs hover:border-white">
              Sign out
            </button>
          </div>
        )}
      </header>

      {me === null ? (
        <p className="p-6 text-sm text-ink-muted">Loading…</p>
      ) : !me.signed_in ? (
        <SignIn onSignedIn={loadMe} endpoint="/api/manager/login" hint="Warehouse managers: your phone number and password." />
      ) : (
        <main className="flex min-w-0 flex-1 flex-col gap-3 px-3 py-4 sm:px-4 lg:px-6">
          <div className="flex items-center justify-between gap-2">
            <h1 className="text-xl font-bold">{tab === "outgoing" || tab === "incoming" ? "Transfers" : "Orders"} for {me.warehouse}</h1>
            <Button variant="secondary" disabled={busy} onClick={loadOrders}>
              Refresh
            </Button>
          </div>

          <div role="tablist" aria-label="Orders and transfers" className="grid grid-cols-2 gap-1 sm:grid-cols-3 lg:grid-cols-6">
            {[
              ...TABS.map((t) => ({ ...t, n: byTab[t.id].length })),
              { id: "outgoing" as const, label: "Outgoing transfers", n: waitingCount(transfers.transfers, "outgoing") },
              { id: "incoming" as const, label: "Incoming transfers", n: waitingCount(transfers.transfers, "incoming") },
            ].map((t) => {
              const active = t.id === tab;
              return (
                <button
                  key={t.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => setTab(t.id)}
                  className={`flex min-h-12 items-center justify-center gap-2 rounded-md border px-2 text-sm font-semibold ${
                    active ? "border-charcoal bg-charcoal text-white" : "border-line bg-white text-charcoal hover:border-charcoal"
                  }`}
                >
                  {t.label}
                  <span className={`rounded-sm px-1.5 text-xs tabular-nums ${active ? "bg-hesa text-charcoal" : "bg-neutral-100"}`}>{t.n}</span>
                </button>
              );
            })}
          </div>

          {flash && (
            <div role="status">
              <Note tone={flash.ok ? "warn" : "error"}>{flash.text}</Note>
            </div>
          )}
          {loadError && <Note tone="error">{loadError}</Note>}
          {newCount > 0 && (
            <div role="status" aria-live="polite" className="flex items-center gap-2">
              <Note tone="warn">
                {newCount === 1 ? "1 new order arrived." : `${newCount} new orders arrived.`}{" "}
                <button
                  type="button"
                  className="font-semibold underline"
                  onClick={() => {
                    setTab("pending");
                    setNewCount(0);
                  }}
                >
                  Show pending
                </button>
              </Note>
            </div>
          )}

          {tab === "outgoing" || tab === "incoming" ? (
            <ManagerTransfers direction={tab} m={transfers} />
          ) : (
          <>
          <Panel>
            {orders === null ? (
              <p className="p-4 text-sm text-ink-muted">Loading orders…</p>
            ) : byTab[tab].length === 0 ? (
              <p className="p-4 text-sm text-ink-muted">No orders here.</p>
            ) : (
              <ul className="divide-y divide-line">
                {byTab[tab].map((o) => (
                  <OrderCard key={`${o.order_id}-${o.warehouse}`} o={o} busy={busy} run={run} />
                ))}
              </ul>
            )}
          </Panel>
          <p className="text-xs text-ink-muted">Delivered orders from the last 30 days.</p>
          </>
          )}
        </main>
      )}
    </div>
  );
}
