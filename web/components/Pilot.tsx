"use client";
// Head office "Pilot": real numbers for a date range (calls, reply times, orders, split and non-home orders,
// accuracy from head office reviews only) and the call list, where each call is marked correct / wrong
// product / wrong quantity / not understood, and quiet / noisy. CSV export has the same figures.
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { istDate, NOISE, rangeQuery, RESULTS, type PilotCall, type PilotReport, type ReviewNoise, type ReviewResult } from "@/lib/pilot";
import { Button, Note } from "./ui";

const TH = "px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-ink-muted";
const TD = "px-3 py-2 align-top text-sm";
const SELECT = "min-h-11 w-full rounded-md border border-neutral-400 bg-white px-2 text-sm";

function Review({ c, onSaved, signedOut }: { c: PilotCall; onSaved: () => void; signedOut: () => void }) {
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");

  async function save(body: { result?: ReviewResult; noise?: ReviewNoise }) {
    setBusy(true);
    setMsg("");
    const r = await api<{ ok: boolean; message: string }>(`/api/head-office/calls/${c.call_id}/review`, { body }).catch(() => null);
    setBusy(false);
    if (!r) return setMsg("The server could not be reached.");
    if (r.status === 401) return signedOut();
    if (!r.ok) return setMsg(r.data.message ?? "Not saved.");
    onSaved();
  }

  return (
    <div className="flex min-w-40 flex-col gap-1">
      <select
        aria-label={`Call ${c.call_id}: result`}
        className={SELECT}
        disabled={busy}
        value={c.review_result ?? ""}
        onChange={(e) => e.target.value && save({ result: e.target.value as ReviewResult })}
      >
        <option value="">Result: not reviewed</option>
        {RESULTS.map((x) => (
          <option key={x.value} value={x.value}>
            {x.label}
          </option>
        ))}
      </select>
      <select
        aria-label={`Call ${c.call_id}: noise`}
        className={SELECT}
        disabled={busy}
        value={c.review_noise ?? ""}
        onChange={(e) => e.target.value && save({ noise: e.target.value as ReviewNoise })}
      >
        <option value="">Noise: not marked</option>
        {NOISE.map((x) => (
          <option key={x.value} value={x.value}>
            {x.label}
          </option>
        ))}
      </select>
      {msg && <span className="text-xs text-red-800">{msg}</span>}
    </div>
  );
}

export function HeadOfficePilot({ signedOut }: { signedOut: () => void }) {
  const [from, setFrom] = useState(() => istDate(6));
  const [to, setTo] = useState(() => istDate(0));
  const [report, setReport] = useState<PilotReport | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const load = useCallback(
    async (f: string, t: string) => {
      setLoading(true);
      setError("");
      const r = await api<PilotReport & { message?: string }>(`/api/head-office/pilot${rangeQuery(f, t)}`).catch(() => null);
      setLoading(false);
      if (!r) return setError("The server could not be reached. Is the FastAPI app running?");
      if (r.status === 401) return signedOut();
      if (!r.ok) return setError(r.data.message ?? "The pilot report could not be read just now.");
      setReport(r.data);
    },
    [signedOut],
  );

  useEffect(() => {
    load(from, to);
    // first load only; later loads come from Show
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const shown = report ? rangeQuery(report.from, report.to) : "";

  return (
    <div className={`flex flex-col gap-4 p-3 ${loading ? "opacity-60" : ""}`}>
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          load(from, to);
        }}
      >
        <label className="flex flex-col text-xs font-semibold text-ink-muted">
          From
          <input type="date" className="mt-0.5 min-h-11 rounded-md border border-neutral-400 bg-white px-2 text-sm text-charcoal" value={from} max={to} onChange={(e) => setFrom(e.target.value)} required />
        </label>
        <label className="flex flex-col text-xs font-semibold text-ink-muted">
          To
          <input type="date" className="mt-0.5 min-h-11 rounded-md border border-neutral-400 bg-white px-2 text-sm text-charcoal" value={to} min={from} onChange={(e) => setTo(e.target.value)} required />
        </label>
        <Button type="submit" disabled={loading}>
          {loading ? "Loading…" : "Show"}
        </Button>
        {report && (
          <a href={`/api/head-office/pilot.csv${shown}`} className="flex min-h-11 items-center text-sm font-semibold underline underline-offset-4">
            Download CSV
          </a>
        )}
      </form>
      {error && <Note tone="error">{error}</Note>}

      {report && (
        <>
          <p className="text-xs text-ink-muted">
            {report.from} to {report.to} (India time). Real officers and real orders only; TEST officers are not counted. Accuracy comes
            only from head office reviews below.
          </p>
          <dl className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {report.metrics.map((m) => (
              <div key={m.key} className="rounded-md border border-line bg-white p-3">
                <dt className="text-xs text-ink-muted">{m.label}</dt>
                <dd className={`mt-0.5 font-bold tabular-nums ${m.value === "no data" ? "text-ink-muted" : "text-xl"}`}>{m.value}</dd>
              </div>
            ))}
          </dl>

          <h3 className="mt-2 font-bold">Calls ({report.calls.length})</h3>
          {report.calls.length === 0 ? (
            <p className="text-sm text-ink-muted">No data: no calls by real officers in this range.</p>
          ) : (
            <>
              {/* Phones: one card per call */}
              <ul className="flex flex-col gap-2 md:hidden">
                {report.calls.map((c) => (
                  <li key={c.call_id} className="rounded-md border border-line bg-white p-3 text-sm">
                    <p className="font-semibold">
                      Call {c.call_id} · {c.officer}
                    </p>
                    <p className="text-xs text-ink-muted">
                      {c.started} · {c.duration} · {c.home_warehouse}
                    </p>
                    <p className="mt-1">Reply median {c.median_reply}, slowest {c.slowest_reply} ({c.turns} turns)</p>
                    <p>Products: {c.products}</p>
                    <p>Orders by voice: {c.orders}</p>
                    <p className="text-xs text-ink-muted">
                      Mic {c.input_level} · noise {c.noise_level} · noisy mode {c.noisy_mode} · asked again {c.asked_again} · interruptions {c.interruptions}
                    </p>
                    <p className="text-xs text-ink-muted">
                      {c.ended}
                      {c.reconnects > 0 && ` · ${c.reconnects} reconnect${c.reconnects === 1 ? "" : "s"}`}
                    </p>
                    <div className="mt-2">
                      <Review c={c} onSaved={() => load(report.from, report.to)} signedOut={signedOut} />
                    </div>
                  </li>
                ))}
              </ul>
              {/* Desktop: table */}
              <div className="hidden overflow-x-auto md:block">
                <table className="w-full border-collapse">
                  <thead className="border-b border-line bg-neutral-50">
                    <tr>
                      {["Call", "Officer", "Reply time", "Products quoted", "Orders by voice", "Audio", "How it ended", "Review"].map((h) => (
                        <th key={h} scope="col" className={TH}>
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {report.calls.map((c) => (
                      <tr key={c.call_id}>
                        <td className={`${TD} whitespace-nowrap`}>
                          <span className="font-semibold">{c.call_id}</span>
                          <span className="block text-xs text-ink-muted">{c.started}</span>
                          <span className="block text-xs text-ink-muted">
                            {c.duration} · {c.language}
                          </span>
                        </td>
                        <td className={TD}>
                          {c.officer}
                          <span className="block text-xs text-ink-muted">{c.home_warehouse}</span>
                        </td>
                        <td className={`${TD} whitespace-nowrap tabular-nums`}>
                          median {c.median_reply}
                          <span className="block text-xs text-ink-muted">
                            slowest {c.slowest_reply} · {c.turns} turns
                          </span>
                        </td>
                        <td className={TD}>{c.products}</td>
                        <td className={TD}>{c.orders}</td>
                        <td className={`${TD} text-xs`}>
                          mic {c.input_level}
                          <span className="block text-ink-muted">noise {c.noise_level} · noisy mode {c.noisy_mode}</span>
                          <span className="block text-ink-muted">
                            asked again {c.asked_again} · interruptions {c.interruptions}
                          </span>
                        </td>
                        <td className={TD}>
                          {c.ended}
                          {c.reconnects > 0 && (
                            <span className="block text-xs text-ink-muted">
                              {c.reconnects} reconnect{c.reconnects === 1 ? "" : "s"}
                            </span>
                          )}
                        </td>
                        <td className={TD}>
                          <Review c={c} onSaved={() => load(report.from, report.to)} signedOut={signedOut} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </>
      )}
    </div>
  );
}
