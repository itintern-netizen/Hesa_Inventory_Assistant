// Head office app: data shapes from FastAPI /api/head-office/* and small display helpers.
// Every number comes from the planning agents and order procedures (plain code, no model).

export type HoSource = { warehouse: string; qty: string; age_days: number | null; aged: boolean; distance_km: number };

export type HoShortage = {
  warehouse_id: number;
  warehouse: string;
  product: string;
  sku: string;
  pack: string;
  short: string;
  short_qty: number;
  sellable: string;
  expected: string;
  sources: HoSource[];
  uncovered: string;
};

export type HoAged = {
  warehouse_id: number;
  warehouse: string;
  product: string;
  sku: string;
  pack: string;
  qty: string;
  age_days: number;
  value: string;
  value_num: number;
  received_source: string;
};

export type HoWarehouse = { warehouse_id: number; name: string; state: string; state_code: string };

export type HoOverview = {
  settings: { demand_horizon_days: string | null; aged_stock_days: string | null; as_of: string | null; history_days: string | null };
  warehouses: HoWarehouse[];
  warehouse_id: number | null;
  summary: { shortages: number; aged: number; orders_waiting: number };
  shortages: HoShortage[];
  aged: HoAged[];
  footer: string;
};

export type HoOrder = {
  order_id: number;
  invoice_no: string;
  status: string;
  status_text: string;
  order_type: string;
  officer: string;
  deliver_to: string;
  product: string;
  sku: string;
  pack: string;
  qty: string;
  goods_total: string;
  delivery?: string; // delivery total, or "not set" on older orders
  delivered_total?: string | null;
  warehouses: string;
  parts: number;
  approvals_waiting: number;
  created: string;
  closed_reason: string | null;
};

export type HoMe = { signed_in: boolean; name?: string };

export type Section = "shortages" | "aged" | "orders" | "transfers" | "pilot";

/** One supplying warehouse's part of an order (split orders): quantity, one delivered total, state. */
export type HoOrderPart = {
  part_no: number;
  warehouse: string;
  qty: string;
  delivered: string | null;
  goods: string;
  state: string;
  reason: string | null;
};

/** Only sections that work are listed. */
export const SECTIONS: { id: Section; label: string }[] = [
  { id: "shortages", label: "Shortages" },
  { id: "aged", label: "Old stock" },
  { id: "orders", label: "Orders" },
  { id: "transfers", label: "Transfers" },
  { id: "pilot", label: "Pilot" },
];

export function daysText(n: string | number | null | undefined): string {
  if (n === null || n === undefined || n === "") return "not set";
  return `${n} ${Number(n) === 1 ? "day" : "days"}`;
}

export function horizonText(s: HoOverview["settings"] | undefined): string {
  return s?.demand_horizon_days ? `Next ${s.demand_horizon_days} days` : "Demand horizon not set";
}

export function ageText(days: number | null | undefined, aged?: boolean): string {
  if (days === null || days === undefined) return "age not known";
  return `${days} ${days === 1 ? "day" : "days"}${aged ? " (old)" : ""}`;
}

export function kmText(km: number | null | undefined): string {
  if (km === null || km === undefined) return "";
  return `${km.toLocaleString("en-IN", { minimumFractionDigits: 1, maximumFractionDigits: 1 })} km`;
}

/** Summary card labels, with the policy numbers in them. */
export function summaryCards(o: HoOverview): { section: Section; label: string; value: number }[] {
  return [
    { section: "shortages", label: `Likely shortages, ${horizonText(o.settings).toLowerCase()}`, value: o.summary.shortages },
    { section: "aged", label: `Stock older than ${daysText(o.settings.aged_stock_days)}`, value: o.summary.aged },
    { section: "orders", label: "Orders waiting for approval", value: o.summary.orders_waiting },
  ];
}
