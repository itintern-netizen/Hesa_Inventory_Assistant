"use client";
// Stock transfers.
//   Head office: suggestions (from real unmet demand) with Approve (quantity can be lowered), Reject,
//   and Cancel for an approved transfer not yet dispatched; "Check now" runs the check at once.
//   Warehouse manager: Outgoing (Dispatch) and Incoming (Receive, with the quantity received), own
//   warehouse only (from the session). Each action needs a confirm tap; repeated taps change nothing.
// Updates by itself every 10 s while the page is visible.
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { OPEN, whyText, type HoTransfers, type Transfer } from "@/lib/transfers";
import { Button, Note, Panel, StatusBadge } from "./ui";

type Flash = { ok: boolean; text: string } | null;
type Post = (path: string, body: unknown) => Promise<void>;

/** Poll a GET endpoint every 10 s while visible; 401 -> signedOut. */
function usePolled<T>(path: string | null, signedOut: () => void, paused: () => boolean) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    if (!path) return;
    const r = await api<T & { message?: string }>(path).catch(() => null);
    if (!r) return setError("The server could not be reached. Is the FastAPI app running?");
    if (r.status === 401) return signedOut();
    if (!r.ok) return setError(r.data.message ?? "Transfers could not be read just now.");
    setError("");
    setData(r.data);
  }, [path, signedOut]);
  useEffect(() => {
    void load();
    const tick = () => {
      if (document.visibilityState === "visible" && !paused()) void load();
    };
    const id = setInterval(tick, 10_000);
    document.addEventListener("visibilitychange", tick);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [load, paused]);
  return { data, error, load };
}

function useActions(load: () => Promise<void>, signedOut: () => void) {
  const [busy, setBusy] = useState(false);
  const [flash, setFlash] = useState<Flash>(null);
  const busyRef = useRef(false);
  busyRef.current = busy;
  const post: Post = async (path, body) => {
    if (busyRef.current) return; // a double click sends one request
    busyRef.current = true;
    setBusy(true);
    setFlash(null);
    const r = await api<{ ok: boolean; message: string }>(path, { body }).catch(() => null);
    setBusy(false);
    busyRef.current = false;
    if (!r) return setFlash({ ok: false, text: "The server could not be reached. Nothing changed." });
    if (r.status === 401) return signedOut();
    setFlash({ ok: r.ok, text: r.data.message });
    await load();
  };
  const paused = useCallback(() => busyRef.current, []);
  return { busy, flash, post, paused };
}

function Line({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <dt className="text-ink-muted">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </>
  );
}

function Header({ t }: { t: Transfer }) {
  return (
    <div className="flex items-start justify-between gap-3">
      <div className="min-w-0">
        <p className="font-semibold break-words">
          {t.product} <span className="font-normal text-ink-muted">· SKU {t.sku}</span>
        </p>
        <p className="text-xs text-ink-muted">
          Transfer #{t.transfer_id} · {t.pack} · suggested {t.created}
        </p>
      </div>
      <StatusBadge status={t.status} text={t.status_text} />
    </div>
  );
}

function Details({ t }: { t: Transfer }) {
  return (
    <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-sm">
      <Line label="From">
        {t.from_warehouse} <span className="text-ink-muted">· {t.distance}</span>
      </Line>
      <Line label="To">{t.to_warehouse}</Line>
      <Line label="Quantity">
        <span className="font-semibold tabular-nums">{t.qty_text}</span>
        {t.pieces && <span className="text-ink-muted"> ({t.pieces})</span>}
        {t.approved_qty !== null && t.approved_qty !== t.suggested_qty && <span className="text-ink-muted"> · suggested {t.suggested_text}</span>}
        {t.received_text !== null && <span className="block">Received {t.received_text}</span>}
      </Line>
      <Line label="Why">{whyText(t)}</Line>
      {t.decided && <Line label="Decided">{t.decided}{t.decided_by ? ` by ${t.decided_by}` : ""}</Line>}
      {t.dispatched && <Line label="Dispatched">{t.dispatched}</Line>}
      {t.received && <Line label="Received">{t.received}</Line>}
    </dl>
  );
}

function Confirm({ text, warn, yes, danger, busy, onYes, onNo, children }: {
  text: string; warn?: string; yes: string; danger?: boolean; busy: boolean; onYes: () => void; onNo: () => void; children?: React.ReactNode;
}) {
  return (
    <div className="mt-3 flex flex-col gap-2 rounded-md border border-charcoal bg-neutral-50 p-3">
      <p className="text-sm font-semibold">{text}</p>
      {warn && <Note tone="warn">{warn}</Note>}
      {children}
      <div className="flex flex-wrap gap-2">
        <Button variant={danger ? "danger" : "primary"} disabled={busy} onClick={onYes}>
          {busy ? "Working…" : yes}
        </Button>
        <Button variant="secondary" disabled={busy} onClick={onNo}>
          No
        </Button>
      </div>
    </div>
  );
}

function QtyInput({ label, value, max, onChange }: { label: string; value: string; max: number; onChange: (v: string) => void }) {
  return (
    <label className="flex flex-col gap-1 text-sm">
      {label}
      <input
        className="min-h-11 w-40 rounded-md border border-neutral-400 px-3 text-base tabular-nums"
        inputMode="numeric"
        type="number"
        min={0}
        max={max}
        step={1}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  );
}

const whole = (v: string, min: number, max: number) => /^\d+$/.test(v.trim()) && Number(v) >= min && Number(v) <= max;

// ---------------------------------------------------------------- head office

function HoCard({ t, busy, post }: { t: Transfer; busy: boolean; post: Post }) {
  const [asking, setAsking] = useState<"approve" | "reject" | "cancel" | null>(null);
  const [qtyText, setQty] = useState(String(t.suggested_qty));
  const [reason, setReason] = useState("");
  const ok = whole(qtyText, 1, t.suggested_qty);
  const decide = (action: string, extra: object = {}) =>
    post(`/api/head-office/transfers/${t.transfer_id}/decide`, { action, ...extra }).then(() => setAsking(null));

  return (
    <li className="p-4">
      <Header t={t} />
      <Details t={t} />
      {t.note && <p className="mt-1 text-xs text-ink-muted">{t.note}</p>}
      {asking === "approve" && (
        <Confirm
          text={`Approve moving ${t.product} from ${t.from_warehouse} to ${t.to_warehouse}?`}
          warn="The stock is held at the source until it is dispatched, or until you cancel."
          yes="Yes, approve"
          busy={busy || !ok}
          onYes={() => decide("approve", { qty: Number(qtyText) })}
          onNo={() => setAsking(null)}
        >
          <QtyInput label={`Quantity (${t.unit}s, 1 to ${t.suggested_qty})`} value={qtyText} max={t.suggested_qty} onChange={setQty} />
          {!ok && <p className="text-xs text-red-800">Enter a whole number from 1 to {t.suggested_qty}.</p>}
        </Confirm>
      )}
      {(asking === "reject" || asking === "cancel") && (
        <Confirm
          text={asking === "reject" ? "Reject this suggestion?" : "Cancel this approved transfer? The held stock is released."}
          yes={asking === "reject" ? "Yes, reject" : "Yes, cancel"}
          danger
          busy={busy}
          onYes={() => decide(asking, { reason: reason.trim() || null })}
          onNo={() => setAsking(null)}
        >
          <label className="flex flex-col gap-1 text-sm">
            Reason (optional)
            <input className="min-h-11 rounded-md border border-neutral-400 px-3 text-base" maxLength={200} value={reason} onChange={(e) => setReason(e.target.value)} />
          </label>
        </Confirm>
      )}
      {!asking && (t.can_decide || t.can_cancel) && (
        <div className="mt-3 flex flex-wrap gap-2">
          {t.can_decide && (
            <>
              <Button disabled={busy} onClick={() => setAsking("approve")}>
                Approve
              </Button>
              <Button variant="danger" disabled={busy} onClick={() => setAsking("reject")}>
                Reject
              </Button>
            </>
          )}
          {t.can_cancel && (
            <Button variant="danger" disabled={busy} onClick={() => setAsking("cancel")}>
              Cancel transfer
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

export function HeadOfficeTransfers({ warehouse, signedOut }: { warehouse: number | null; signedOut: () => void }) {
  const [show, setShow] = useState<"open" | "closed">("open");
  const pausedRef = useRef<() => boolean>(() => false);
  const paused = useCallback(() => pausedRef.current(), []);
  const path = `/api/head-office/transfers${warehouse === null ? "" : `?warehouse_id=${warehouse}`}`;
  const { data, error, load } = usePolled<HoTransfers>(path, signedOut, paused);
  const act = useActions(load, signedOut);
  pausedRef.current = act.paused;

  const rows = (data?.transfers ?? []).filter((t) => (show === "open") === OPEN.includes(t.status));
  const waiting = (data?.transfers ?? []).filter((t) => t.status === "suggested").length;
  const s = data?.settings;

  return (
    <div className="flex flex-col gap-3 p-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-ink-muted">
          {data?.last_check
            ? `Last checked ${data.last_check.at} (${data.last_check.by === "timer" ? "automatic" : "Check now"}): ${data.last_check.created} new, ${data.last_check.cancelled} cancelled.`
            : "Not checked yet."}
          {s && (
            <span className="block text-xs">
              {s.job === "on" ? `Checks every ${s.check_minutes ?? "?"} minutes. ` : "Automatic check is off in this server. "}
              Real unmet demand from the last {s.demand_days ?? "?"} days; a source keeps {s.keep_percent ?? "?"}% of its stock and its own demand.
              Transport cost not included.
            </span>
          )}
        </p>
        <Button variant="secondary" disabled={act.busy} onClick={() => act.post("/api/head-office/transfers/check", {})}>
          {act.busy ? "Working…" : "Check now"}
        </Button>
      </div>
      <div role="tablist" aria-label="Transfers" className="grid grid-cols-2 gap-1 sm:max-w-md">
        {(["open", "closed"] as const).map((k) => (
          <button
            key={k}
            type="button"
            role="tab"
            aria-selected={show === k}
            onClick={() => setShow(k)}
            className={`min-h-11 rounded-md border px-2 text-sm font-semibold ${
              show === k ? "border-charcoal bg-charcoal text-white" : "border-line bg-white text-charcoal hover:border-charcoal"
            }`}
          >
            {k === "open" ? `Open${waiting ? ` (${waiting} to decide)` : ""}` : "Closed, last 30 days"}
          </button>
        ))}
      </div>
      {act.flash && (
        <div role="status">
          <Note tone={act.flash.ok ? "warn" : "error"}>{act.flash.text}</Note>
        </div>
      )}
      {error && <Note tone="error">{error}</Note>}
      {data === null ? (
        <p className="text-sm text-ink-muted">Loading transfers…</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-ink-muted">{show === "open" ? "No open transfers. Suggestions appear when a warehouse is short of something officers there ask for." : "Nothing closed in the last 30 days."}</p>
      ) : (
        <ul className="divide-y divide-line rounded-md border border-line bg-white">
          {rows.map((t) => (
            <HoCard key={t.transfer_id} t={t} busy={act.busy} post={act.post} />
          ))}
        </ul>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- warehouse manager

function ManagerCard({ t, busy, post }: { t: Transfer; busy: boolean; post: Post }) {
  const [asking, setAsking] = useState(false);
  const max = t.approved_qty ?? 0;
  const [qtyText, setQty] = useState(String(max));
  const ok = whole(qtyText, 0, max);
  return (
    <li className="p-4">
      <Header t={t} />
      <Details t={t} />
      {t.note && <p className="mt-1 text-xs text-ink-muted">{t.note}</p>}
      {t.direction === "incoming" && t.status === "approved" && <p className="mt-1 text-xs text-ink-muted">Approved; waiting for {t.from_warehouse} to dispatch.</p>}
      {asking && t.can_dispatch && (
        <Confirm
          text={`Dispatch ${t.qty_text} of ${t.product} to ${t.to_warehouse}?`}
          warn="Stock on hand here is lowered for good."
          yes="Yes, dispatch"
          busy={busy}
          onYes={() => post(`/api/manager/transfers/${t.transfer_id}/dispatch`, {}).then(() => setAsking(false))}
          onNo={() => setAsking(false)}
        />
      )}
      {asking && t.can_receive && (
        <Confirm
          text={`Confirm what arrived from ${t.from_warehouse}.`}
          warn="Only the quantity you enter becomes sellable here. Count it before you confirm."
          yes="Yes, received"
          busy={busy || !ok}
          onYes={() => post(`/api/manager/transfers/${t.transfer_id}/receive`, { qty: Number(qtyText) }).then(() => setAsking(false))}
          onNo={() => setAsking(false)}
        >
          <QtyInput label={`Quantity received (${t.unit}s, 0 to ${max})`} value={qtyText} max={max} onChange={setQty} />
          {!ok && <p className="text-xs text-red-800">Enter a whole number from 0 to {max}.</p>}
        </Confirm>
      )}
      {!asking && (t.can_dispatch || t.can_receive) && (
        <div className="mt-3">
          <Button disabled={busy} onClick={() => setAsking(true)}>
            {t.can_dispatch ? "Dispatch" : "Receive"}
          </Button>
        </div>
      )}
    </li>
  );
}

export function useManagerTransfers(enabled: boolean, signedOut: () => void) {
  const pausedRef = useRef<() => boolean>(() => false);
  const paused = useCallback(() => pausedRef.current(), []);
  const { data, error, load } = usePolled<{ transfers: Transfer[] }>(enabled ? "/api/manager/transfers" : null, signedOut, paused);
  const act = useActions(load, signedOut);
  pausedRef.current = act.paused;
  return { transfers: data?.transfers ?? null, error, ...act };
}

export function ManagerTransfers({ direction, m }: { direction: "outgoing" | "incoming"; m: ReturnType<typeof useManagerTransfers> }) {
  const rows = (m.transfers ?? []).filter((t) => t.direction === direction);
  return (
    <div className="flex flex-col gap-3">
      {m.flash && (
        <div role="status">
          <Note tone={m.flash.ok ? "warn" : "error"}>{m.flash.text}</Note>
        </div>
      )}
      {m.error && <Note tone="error">{m.error}</Note>}
      <Panel>
        {m.transfers === null ? (
          <p className="p-4 text-sm text-ink-muted">Loading transfers…</p>
        ) : rows.length === 0 ? (
          <p className="p-4 text-sm text-ink-muted">{direction === "outgoing" ? "No transfers to send." : "No transfers coming in."}</p>
        ) : (
          <ul className="divide-y divide-line">
            {rows.map((t) => (
              <ManagerCard key={t.transfer_id} t={t} busy={m.busy} post={m.post} />
            ))}
          </ul>
        )}
      </Panel>
      <p className="text-xs text-ink-muted">Approved by head office. Closed transfers stay here for 30 days.</p>
    </div>
  );
}

/** Count of transfers waiting for this manager's action (for the tab label). */
export function waitingCount(ts: Transfer[] | null, direction: "outgoing" | "incoming") {
  return (ts ?? []).filter((t) => t.direction === direction && (direction === "outgoing" ? t.can_dispatch : t.can_receive)).length;
}
