"use client";
// My Orders: only this officer's orders (FastAPI /api/orders, which reads the session's user).
// Cancel is offered only where the database already allows it (can_cancel); the database checks again.
import { useCallback, useEffect, useState } from "react";
import { api, dateTimeIST, money, qty } from "@/lib/api";
import type { OrderDetail, OrderSummary } from "@/lib/types";
import { Breakdown, OrderParts } from "./ChatCards";
import { useSession } from "./Shell";
import { Button, Note, Panel, StatusBadge } from "./ui";

function OrderRow({ o, reload, signedOut }: { o: OrderSummary; reload: () => void; signedOut: () => void }) {
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<OrderDetail | null>(null);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  async function toggle() {
    const next = !open;
    setOpen(next);
    if (next && !detail) {
      const r = await api<{ order: OrderDetail; message?: string }>(`/api/orders/${o.order_id}`);
      if (r.status === 401) return signedOut();
      if (r.ok) setDetail(r.data.order);
      else setMsg({ ok: false, text: r.data.message ?? "Could not load this order." });
    }
  }

  async function cancel() {
    setBusy(true);
    const r = await api<{ ok: boolean; message: string }>(`/api/orders/${o.order_id}/cancel`, { body: {} });
    setBusy(false);
    setAsking(false);
    if (r.status === 401) return signedOut();
    setMsg({ ok: r.ok, text: r.data.message });
    setDetail(null);
    setOpen(false);
    reload();
  }

  return (
    <li className="p-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="font-semibold">
            #{o.order_id} <span className="font-normal text-ink-muted">· {o.invoice_no}</span>
          </p>
          <p className="text-xs text-ink-muted">{dateTimeIST(o.created_at)}</p>
        </div>
        <StatusBadge status={o.status} text={o.status_text} />
      </div>
      <p className="mt-2 text-sm">
        <span className="font-semibold">{o.product}</span> <span className="text-ink-muted">(SKU {o.sku}, {o.pack})</span>
      </p>
      {o.delivered_total ? (
        <p className="text-sm">
          {qty(o.qty)} {o.units} · delivered <span className="font-bold tabular-nums whitespace-nowrap">{money(o.delivered_total)}</span>
          <span className="block">
            <Breakdown goods={o.goods_total} delivery={o.delivery_total} />
          </span>
        </p>
      ) : (
        <p className="text-sm">
          {qty(o.qty)} {o.units} · goods total <span className="font-semibold tabular-nums whitespace-nowrap">{money(o.goods_total)}</span> · delivery charge not set
        </p>
      )}
      <p className="text-xs text-ink-muted">
        {o.order_type === "split" ? `Split from ${o.parts} warehouses: ` : "From "}
        {o.warehouses}
      </p>
      {o.status === "pending_approval" && o.hold_until && (
        <p className="mt-1 text-xs text-ink-muted">Stock held until {dateTimeIST(o.hold_until)}.</p>
      )}
      {o.closed_reason && <p className="mt-1 text-xs text-ink-muted">{o.closed_reason}</p>}
      {msg && (
        <div className="mt-2">
          <Note tone={msg.ok ? "plain" : "error"}>{msg.text}</Note>
        </div>
      )}

      {open && detail && (
        <div className="mt-3">
          <OrderParts o={detail} />
        </div>
      )}

      {asking ? (
        <div className="mt-3 flex flex-col gap-2 rounded-md border border-red-300 bg-red-50 p-3">
          <p className="text-sm font-semibold">Cancel order #{o.order_id}? The held stock will be released.</p>
          <div className="flex gap-2">
            <Button variant="danger" disabled={busy} onClick={cancel}>
              {busy ? "Cancelling…" : "Yes, cancel"}
            </Button>
            <Button variant="secondary" disabled={busy} onClick={() => setAsking(false)}>
              Keep order
            </Button>
          </div>
        </div>
      ) : (
        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
          <a href={o.invoice_href} target="_blank" rel="noopener" className="font-semibold underline underline-offset-4">
            Invoice
          </a>
          <button type="button" onClick={toggle} className="min-h-9 font-semibold underline underline-offset-4">
            {open ? "Hide details" : "Details"}
          </button>
          {o.can_cancel && (
            <Button variant="danger" className="ml-auto min-h-9" onClick={() => setAsking(true)}>
              Cancel
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

export default function Orders() {
  const { signedOut } = useSession();
  const [orders, setOrders] = useState<OrderSummary[] | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const r = await api<{ orders: OrderSummary[]; message?: string }>("/api/orders");
      if (r.status === 401) return signedOut();
      if (r.ok) {
        setOrders(r.data.orders);
        setError("");
      } else setError(r.data.message ?? "Could not load your orders.");
    } catch {
      setError("The server could not be reached.");
    }
  }, [signedOut]);

  // Updates by itself: approve, dispatch and delivered by a manager show here within 10 s (while the page is
  // visible, and at once when the tab comes back into view).
  useEffect(() => {
    load();
    const tick = () => {
      if (document.visibilityState === "visible") void load();
    };
    const id = setInterval(tick, 10_000);
    document.addEventListener("visibilitychange", tick);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [load]);

  return (
    <div className="mx-auto flex w-full max-w-5xl flex-col gap-3 px-3 py-4 sm:px-4 lg:px-6">
      <div className="flex items-center justify-between">
        <h1 className="text-lg font-bold">My Orders</h1>
        <Button variant="secondary" className="min-h-9" onClick={load}>
          Refresh
        </Button>
      </div>
      {error && <Note tone="error">{error}</Note>}
      {orders === null && !error && <p className="text-sm text-ink-muted">Loading…</p>}
      {orders?.length === 0 && (
        <Panel className="p-4">
          <p className="text-sm">No orders yet. Ask for a product in Chat, choose a warehouse and confirm with yes.</p>
        </Panel>
      )}
      {orders && orders.length > 0 && (
        <Panel>
          <ul className="divide-y divide-line">
            {orders.map((o) => (
              <OrderRow key={`${o.order_id}-${o.status}`} o={o} reload={load} signedOut={signedOut} />
            ))}
          </ul>
        </Panel>
      )}
      <p className="text-xs text-ink-muted">
        Invoices are proforma only, not tax invoices. An order can be cancelled until it is dispatched.
      </p>
    </div>
  );
}
