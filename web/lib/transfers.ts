// Stock transfers (FastAPI /api/head-office/transfers and /api/manager/transfers; migration 021).
// Suggestions come from real unmet demand only. The server and the database check every rule again;
// the can_* flags only decide which buttons are shown. No floor price is ever sent.

export type TransferStatus = "suggested" | "approved" | "dispatched" | "received" | "rejected" | "cancelled";

export type Transfer = {
  transfer_id: number;
  status: TransferStatus;
  status_text: string;
  product: string;
  sku: string;
  pack: string;
  unit: string;
  from_warehouse_id: number;
  from_warehouse: string;
  to_warehouse_id: number;
  to_warehouse: string;
  distance: string;
  suggested_qty: number;
  approved_qty: number | null;
  received_qty: number | null;
  qty_text: string; // approved quantity once approved, else suggested, with the unit
  pieces: string | null; // "2,000 pieces" for a box or bag pack
  suggested_text: string;
  received_text: string | null;
  why: { asked: string; short: string; requests: number; ordered_elsewhere: number; dest_sellable: string; need: string };
  created: string;
  decided: string | null;
  decided_by: string | null;
  dispatched: string | null;
  received: string | null;
  closed: string | null;
  note: string | null;
  direction: "outgoing" | "incoming" | null;
  can_decide?: boolean;
  can_cancel?: boolean;
  can_dispatch?: boolean;
  can_receive?: boolean;
};

export type HoTransfers = {
  transfers: Transfer[];
  settings: { check_minutes: number | null; keep_percent: string | null; demand_days: number | null; job?: string };
  last_check: { at: string; by: string; created: number; cancelled: number } | null;
};

export const OPEN: TransferStatus[] = ["suggested", "approved", "dispatched"];

export function whyText(t: Transfer): string {
  const w = t.why;
  return (
    `${w.requests} ${w.requests === 1 ? "request" : "requests"} at ${t.to_warehouse}: ${w.asked} asked, ${w.short} short; ` +
    `${w.dest_sellable} sellable there` +
    (w.ordered_elsewhere ? `; ${w.ordered_elsewhere} ordered from other warehouses` : "")
  );
}
