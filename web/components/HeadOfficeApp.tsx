"use client";
// Head office app: likely shortages, old stock and orders for Gujarat and Madhya Pradesh.
// FastAPI /api/head-office/* (head office session cookie). The numbers come from the existing planning
// agents and order procedures. Orders are read only. Transfers: head office approves or rejects stock
// transfer suggestions (components/Transfers.tsx); stock moves only when managers dispatch and receive.
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import {
  ageText,
  horizonText,
  kmText,
  SECTIONS,
  summaryCards,
  type HoMe,
  type HoOrder,
  type HoOrderPart,
  type HoOverview,
  type Section,
} from "@/lib/headOffice";
import SignIn from "./SignIn";
import { HeadOfficePilot } from "./Pilot";
import { HeadOfficeTransfers } from "./Transfers";
import { Note, Panel, StatusBadge } from "./ui";

const TH = "px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-ink-muted";
const TD = "px-3 py-2 align-top text-sm";

function Table({ head, children, empty }: { head: string[]; children: React.ReactNode; empty: boolean }) {
  if (empty) return <p className="p-4 text-sm text-ink-muted">Nothing to show.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[640px] border-collapse">
        <thead className="border-b border-line bg-neutral-50">
          <tr>
            {head.map((h) => (
              <th key={h} scope="col" className={TH}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">{children}</tbody>
      </table>
    </div>
  );
}

function Product({ name, sku, warehouse }: { name: string; sku: string; warehouse?: string }) {
  return (
    <>
      <span className="font-semibold">{name}</span> <span className="text-ink-muted">(SKU {sku})</span>
      {warehouse && <span className="block text-xs text-ink-muted">at {warehouse}</span>}
    </>
  );
}

function Shortages({ o, all }: { o: HoOverview; all: boolean }) {
  return (
    <Table head={["Product", "Short by", "Suggested source warehouse", "Stock age", "km"]} empty={o.shortages.length === 0}>
      {o.shortages.map((s) => (
        <tr key={`${s.warehouse_id}-${s.sku}-${s.pack}`}>
          <td className={TD}>
            <Product name={s.product} sku={s.sku} warehouse={all ? s.warehouse : undefined} />
            <span className="block text-xs text-ink-muted">
              {s.pack} · has {s.sellable}, expected demand {s.expected}
            </span>
          </td>
          <td className={`${TD} whitespace-nowrap font-semibold tabular-nums`}>{s.short}</td>
          <td className={TD}>
            {s.sources.length === 0 && <span className="text-ink-muted">No source within policy</span>}
            {s.sources.map((x) => (
              <span key={x.warehouse} className="block whitespace-nowrap">
                {x.warehouse} <span className="text-ink-muted">· {x.qty}</span>
              </span>
            ))}
            {s.sources.length > 0 && s.uncovered && <span className="block text-xs text-red-800">Still short {s.uncovered}</span>}
          </td>
          <td className={`${TD} whitespace-nowrap`}>
            {s.sources.map((x) => (
              <span key={x.warehouse} className={`block ${x.aged ? "font-semibold" : ""}`}>
                {ageText(x.age_days, x.aged)}
              </span>
            ))}
          </td>
          <td className={`${TD} whitespace-nowrap tabular-nums`}>
            {s.sources.map((x) => (
              <span key={x.warehouse} className="block">
                {kmText(x.distance_km)}
              </span>
            ))}
          </td>
        </tr>
      ))}
    </Table>
  );
}

function OldStock({ o, all }: { o: HoOverview; all: boolean }) {
  return (
    <Table head={["Product", "Quantity", "Age", "Value", "Pack"]} empty={o.aged.length === 0}>
      {o.aged.map((a) => (
        <tr key={`${a.warehouse_id}-${a.sku}-${a.pack}`}>
          <td className={TD}>
            <Product name={a.product} sku={a.sku} warehouse={all ? a.warehouse : undefined} />
          </td>
          <td className={`${TD} whitespace-nowrap tabular-nums`}>{a.qty}</td>
          <td className={`${TD} whitespace-nowrap`}>{ageText(a.age_days)}</td>
          <td className={`${TD} whitespace-nowrap font-semibold tabular-nums`}>{a.value}</td>
          <td className={`${TD} whitespace-nowrap`}>{a.pack}</td>
        </tr>
      ))}
    </Table>
  );
}

/** Each warehouse's part of a split order: quantity, one delivered total, decision or state. */
function SplitParts({ orderId }: { orderId: number }) {
  const [parts, setParts] = useState<HoOrderPart[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api<{ parts: HoOrderPart[]; message?: string }>(`/api/head-office/orders/${orderId}/parts`)
      .then((r) => {
        if (!live) return;
        if (r.ok) setParts(r.data.parts);
        else setError(r.data.message ?? "Parts could not be read.");
      })
      .catch(() => live && setError("The server could not be reached."));
    return () => {
      live = false;
    };
  }, [orderId]);
  if (error) return <span className="block text-xs text-red-800">{error}</span>;
  if (!parts) return <span className="block text-xs text-ink-muted">Loading parts…</span>;
  return (
    <ul className="mt-1 divide-y divide-line rounded-md border border-line bg-white">
      {parts.map((p) => (
        <li key={p.part_no} className="flex flex-wrap justify-between gap-x-3 px-2 py-1 text-xs">
          <span>
            <span className="font-semibold">{p.warehouse}</span> · {p.qty} · {p.state}
            {p.reason && <span className="block text-red-800">{p.reason}</span>}
          </span>
          <span className="tabular-nums whitespace-nowrap">{p.delivered ? `${p.delivered} delivered` : `${p.goods} goods`}</span>
        </li>
      ))}
    </ul>
  );
}

function Orders({ orders }: { orders: HoOrder[] | null }) {
  const [open, setOpen] = useState<number | null>(null);
  if (orders === null) return <p className="p-4 text-sm text-ink-muted">Loading orders…</p>;
  return (
    <Table head={["Order", "Officer", "Product", "Quantity", "Total", "From", "Status"]} empty={orders.length === 0}>
      {orders.map((o) => (
        <tr key={o.order_id}>
          <td className={`${TD} whitespace-nowrap`}>
            <span className="font-semibold">#{o.order_id}</span>
            <span className="block text-xs text-ink-muted">{o.created}</span>
          </td>
          <td className={TD}>
            {o.officer}
            <span className="block text-xs text-ink-muted">deliver to {o.deliver_to}</span>
          </td>
          <td className={TD}>
            <Product name={o.product} sku={o.sku} />
            <span className="block text-xs text-ink-muted">{o.pack}</span>
          </td>
          <td className={`${TD} whitespace-nowrap tabular-nums`}>{o.qty}</td>
          <td className={`${TD} whitespace-nowrap tabular-nums`}>
            <span className="font-semibold">{o.delivered_total ?? o.goods_total}</span>
            <span className="block text-xs text-ink-muted">
              {o.delivered_total ? `goods ${o.goods_total} + delivery ${o.delivery}` : "goods only · delivery not set"}
            </span>
          </td>
          <td className={TD}>
            {o.warehouses}
            {o.parts > 1 && (
              <>
                <button
                  type="button"
                  className="block min-h-9 text-xs font-semibold underline underline-offset-4"
                  aria-expanded={open === o.order_id}
                  onClick={() => setOpen(open === o.order_id ? null : o.order_id)}
                >
                  {open === o.order_id ? "Hide parts" : `Split: ${o.parts} parts`}
                </button>
                {open === o.order_id && <SplitParts orderId={o.order_id} />}
              </>
            )}
          </td>
          <td className={TD}>
            <StatusBadge status={o.status} text={o.status_text} />
            {o.status === "pending_approval" && o.approvals_waiting > 0 && (
              <span className="mt-0.5 block text-xs text-ink-muted">
                {o.approvals_waiting} {o.approvals_waiting === 1 ? "approval" : "approvals"} waiting
              </span>
            )}
            {o.closed_reason && <span className="mt-0.5 block text-xs text-ink-muted">{o.closed_reason}</span>}
          </td>
        </tr>
      ))}
    </Table>
  );
}

export default function HeadOfficeApp() {
  const [me, setMe] = useState<HoMe | null>(null);
  const [section, setSection] = useState<Section>("shortages");
  const [warehouse, setWarehouse] = useState<number | null>(null);
  const [overview, setOverview] = useState<HoOverview | null>(null);
  const [orders, setOrders] = useState<HoOrder[] | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const signedOut = useCallback(() => {
    setOverview(null);
    setOrders(null);
    setMe({ signed_in: false });
  }, []);

  const load = useCallback(
    async (wid: number | null) => {
      setLoading(true);
      setError("");
      const q = wid === null ? "" : `?warehouse_id=${wid}`;
      const [a, b] = await Promise.all([
        api<HoOverview & { message?: string }>(`/api/head-office/overview${q}`).catch(() => null),
        api<{ orders: HoOrder[]; message?: string }>(`/api/head-office/orders${q}`).catch(() => null),
      ]);
      setLoading(false);
      if (!a || !b) return setError("The server could not be reached. Is the FastAPI app running?");
      if (a.status === 401 || b.status === 401) return signedOut();
      if (!a.ok) return setError(a.data.message ?? "The planning data could not be read just now.");
      setOverview(a.data);
      setOrders(b.ok ? b.data.orders : []);
      if (!b.ok) setError(b.data.message ?? "Orders could not be read just now.");
    },
    [signedOut],
  );

  const loadMe = useCallback(async () => {
    const r = await api<HoMe>("/api/head-office/me").catch(() => null);
    const m = r?.ok ? r.data : { signed_in: false };
    setMe(m);
    if (m.signed_in) load(null);
  }, [load]);

  useEffect(() => {
    loadMe();
  }, [loadMe]);

  async function signOut() {
    await api("/api/head-office/logout", { body: {} }).catch(() => undefined);
    signedOut();
  }

  function pickWarehouse(v: string) {
    const wid = v === "" ? null : Number(v);
    setWarehouse(wid);
    load(wid);
  }

  if (me === null) return <p className="p-6 text-sm text-ink-muted">Loading…</p>;
  if (!me.signed_in) {
    return (
      <div className="flex min-h-dvh flex-col">
        <header className="border-b-4 border-hesa bg-charcoal px-4 py-3 text-lg font-bold tracking-tight text-white">Hesa Stock</header>
        <SignIn onSignedIn={loadMe} endpoint="/api/head-office/login" hint="Head office: your phone number and password." />
      </div>
    );
  }

  const all = warehouse === null;
  const title = SECTIONS.find((s) => s.id === section)?.label;

  return (
    <div className="flex min-h-dvh flex-col md:flex-row">
      {/* Sidebar: left on desktop, a top bar on phones */}
      <aside className="flex shrink-0 flex-col bg-charcoal text-white md:sticky md:top-0 md:h-dvh md:w-56">
        <div className="flex items-center justify-between border-b-4 border-hesa px-4 py-3 md:block">
          <span className="block text-lg font-bold tracking-tight">Hesa Stock</span>
          <span className="block text-xs text-neutral-300">Head office</span>
        </div>
        <nav aria-label="Head office" className="flex gap-1 overflow-x-auto px-2 py-2 md:flex-col md:py-4">
          {SECTIONS.map((s) => {
            const active = s.id === section;
            return (
              <button
                key={s.id}
                type="button"
                aria-current={active ? "page" : undefined}
                onClick={() => setSection(s.id)}
                className={`flex min-h-11 items-center whitespace-nowrap rounded-md border-l-4 px-3 text-sm font-semibold ${
                  active ? "border-hesa bg-white/10 text-white" : "border-transparent text-neutral-300 hover:bg-white/5 hover:text-white"
                }`}
              >
                {s.label}
              </button>
            );
          })}
        </nav>
        <div className="mt-auto hidden border-t border-white/10 px-4 py-3 text-xs md:block">
          <span className="block font-semibold">{me.name}</span>
          <button type="button" onClick={signOut} className="mt-2 min-h-9 rounded-md border border-neutral-500 px-2 hover:border-white">
            Sign out
          </button>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line bg-white px-4 py-3 md:px-6">
          <div>
            <h1 className="text-lg font-bold">Head office · Gujarat and Madhya Pradesh</h1>
            <p className="text-sm text-ink-muted">
              {horizonText(overview?.settings)}
              {overview?.settings.as_of && <> · demand data to {overview.settings.as_of}</>}
            </p>
          </div>
          <div className="flex items-center gap-3">
            <label className="flex flex-col text-xs font-semibold text-ink-muted">
              Warehouse
              <select
                className="mt-0.5 min-h-11 rounded-md border border-neutral-400 bg-white px-2 text-sm font-normal text-charcoal"
                value={warehouse ?? ""}
                onChange={(e) => pickWarehouse(e.target.value)}
                disabled={!overview}
              >
                <option value="">All GJ and MP warehouses</option>
                {["GJ", "MP"].map((code) => (
                  <optgroup key={code} label={code === "GJ" ? "Gujarat" : "Madhya Pradesh"}>
                    {overview?.warehouses
                      .filter((w) => w.state_code === code)
                      .map((w) => (
                        <option key={w.warehouse_id} value={w.warehouse_id}>
                          {w.name}
                        </option>
                      ))}
                  </optgroup>
                ))}
              </select>
            </label>
            <button type="button" onClick={signOut} className="min-h-11 rounded-md border border-line px-3 text-sm md:hidden">
              Sign out
            </button>
          </div>
        </header>

        <main className="flex flex-1 flex-col gap-4 px-4 py-4 md:px-6">
          {error && <Note tone="error">{error}</Note>}
          {!overview ? (
            <p className="text-sm text-ink-muted">{loading ? "Loading…" : ""}</p>
          ) : (
            <>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                {summaryCards(overview).map((c) => (
                  <button
                    key={c.section}
                    type="button"
                    onClick={() => setSection(c.section)}
                    className={`rounded-md border bg-white p-4 text-left hover:border-charcoal ${
                      section === c.section ? "border-charcoal border-t-4 border-t-hesa" : "border-line"
                    }`}
                  >
                    <span className="block text-3xl font-bold tabular-nums">{c.value.toLocaleString("en-IN")}</span>
                    <span className="block text-sm text-ink-muted">{c.label}</span>
                  </button>
                ))}
              </div>

              <Panel className={loading ? "opacity-60" : ""}>
                <h2 className="border-b border-line px-3 py-2 font-bold">
                  {title}
                  {section === "aged" && <span className="ml-2 text-sm font-normal text-ink-muted">highest value first</span>}
                  {section === "orders" && <span className="ml-2 text-sm font-normal text-ink-muted">read only</span>}
                  {section === "transfers" && <span className="ml-2 text-sm font-normal text-ink-muted">between our warehouses, from real unmet demand</span>}
                  {section === "pilot" && <span className="ml-2 text-sm font-normal text-ink-muted">real calls and orders; all warehouses</span>}
                </h2>
                {section === "shortages" && <Shortages o={overview} all={all} />}
                {section === "aged" && <OldStock o={overview} all={all} />}
                {section === "orders" && <Orders orders={orders} />}
                {section === "transfers" && <HeadOfficeTransfers warehouse={warehouse} signedOut={signedOut} />}
                {section === "pilot" && <HeadOfficePilot signedOut={signedOut} />}
              </Panel>
            </>
          )}
        </main>

        <footer className="border-t border-line px-4 py-3 text-xs text-ink-muted md:px-6">
          {section === "pilot"
            ? "Pilot figures come only from real call records, real orders and head office reviews. No estimates."
            : "Based on generated demand and stock dates. Suggestions only; nothing moves automatically."}
        </footer>
      </div>
    </div>
  );
}
