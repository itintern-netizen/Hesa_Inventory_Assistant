// Shapes returned by FastAPI (app/main.py, app/cards.py). Money and quantities arrive as decimal
// strings; times as UTC ISO strings ending in Z. No floor price is ever sent.

export type Action = { label: string; message: string };
export type Link = { text: string; href: string };

export type Me = { signed_in: boolean; name?: string; home?: string; home_state?: string };

export type QuoteOption = {
  option_no: number;
  warehouse: string;
  district: string | null;
  state: string;
  is_home: boolean;
  unit_price: string;
  goods_total: string;
  distance_km: string | null;
  vs_home_per_unit: string | null;
  // Own delivery rate (migration 020). null: not available. Final delivered price = goods + delivery.
  delivery_rs?: string | null;
  delivered_total?: string | null;
  vs_home_delivered?: string | null;
  actions: Action[];
};

export type Match = {
  product: string;
  sku: string;
  pack: string;
  qty: string;
  unit: string;
  units: string;
  change_text: string;
};

export type SplitPart = {
  part_no: number;
  warehouse: string;
  state: string;
  is_home: boolean;
  qty: string;
  unit_price: string;
  goods_total: string;
  delivery_rs?: string | null;
  delivered_total?: string | null;
  distance_km?: string | null;
  district?: string | null;
};

export type QuoteCard = {
  type: "quote";
  quote_id: number;
  status: string;
  match: Match | null;
  product: string;
  sku: string;
  pack: string;
  qty: string;
  unit: string;
  units: string;
  total_pieces?: string | null; // pieces in all for a box/bag pack (10 boxes of 576 -> 5760)
  expires_at: string | null;
  home_warehouse: string | null;
  home: QuoteOption | null;
  nearby: QuoteOption[];
  home_ref: { unit_price: string; qty: string } | null;
  total_sellable_qty: string | null;
  short_qty: string | null;
  split: {
    complete: boolean;
    covered_qty: string;
    goods_total: string;
    delivery_rs?: string | null;
    delivered_total?: string | null;
    parts: SplitPart[];
    actions: Action[];
  } | null;
  delivery_charge_status: "set" | "not set";
  goods_only?: boolean;
  deliver_to?: string | null;
  policy_text: string | null;
  hint: string;
  refresh_message: string | null;
};

export type QuestionCard = {
  type: "question";
  ask: "product" | "pack" | "confirm" | "qty" | "no_stock";
  note?: string | null; // e.g. "… is not sold per piece."
  in_area?: boolean; // pack quantities are the allowed area's, not all warehouses'
  where?: "outside" | "nowhere"; // ask = no_stock: only outside the allowed area, or nowhere
  regions?: string[];
  unavailable?: { product: string; sku: string; where: "outside" | "nowhere"; regions: string[] }; // the product asked for
  product?: string;
  sku?: string;
  pack?: string;
  unit?: string;
  items?: {
    n: number;
    product?: string;
    sku?: string;
    stock?: string | null; // "In stock at your home warehouse" / "In stock in your area"
    pack?: string;
    home_qty?: string;
    total_qty?: string;
    actions: Action[];
  }[];
  actions?: Action[];
};

export type ConfirmCard = {
  type: "confirm";
  action: "book" | "cancel";
  actions: Action[];
  // book
  quote_id?: number;
  order_type?: "single" | "split";
  sku?: string;
  uom_code?: string;
  qty?: string;
  goods_total?: string;
  delivery_rs?: string | null;
  delivered_total?: string | null;
  deliver_to?: string | null;
  hold_hours?: string | null;
  expires_at?: string;
  parts?: { warehouse: string; is_home: boolean; qty: string; unit_price: string; goods_total: string; delivery_rs?: string | null }[];
  product?: string;
  // cancel
  order_id?: number;
  status?: string;
  status_text?: string;
};

export type OrderPart = {
  part_no: number;
  warehouse: string;
  district: string | null;
  state: string | null;
  qty: string;
  unit_price: string;
  line_total: string;
  delivery_rs?: string | null;
  decision: string | null;
  part_status: string;
  approver: string | null;
  reason: string | null;
};

export type OrderDetail = {
  order_id: number;
  invoice_no: string;
  status: string;
  status_text: string;
  order_type: string;
  product: string;
  sku: string;
  uom_code: string;
  pcs_per_unit: string;
  qty: string;
  goods_total: string;
  delivery_total?: string | null;
  delivered_total?: string | null;
  created_at: string;
  hold_until: string | null;
  closed_reason: string | null;
  home_warehouse: string;
  can_cancel: boolean;
  invoice_href: string;
  parts: OrderPart[];
};

export type OrderCard = { type: "order"; event: "booked" | "already_booked" | "status"; order: OrderDetail };
export type ErrorCard = { type: "error"; code: string; product?: string; match?: Match | null };
export type SimpleCard = { type: "cancelled"; order_id: number } | { type: "dropped" } | { type: "orders_link" };

export type Card = QuoteCard | QuestionCard | ConfirmCard | OrderCard | ErrorCard | SimpleCard;

/** Set when the officer moved on and a booking or cancel waiting for yes was dropped. */
export type Notice = { code: "book_dropped" | "cancel_dropped"; text: string };

export type ChatReply = {
  reply: string;
  notice?: Notice | null;
  choices: string[];
  kind: string;
  card: Card | null;
  links: Link[];
  say?: string | null; // the words for a live call, built on the server from the card
  seconds: number;
};

export type OrderSummary = {
  order_id: number;
  invoice_no: string;
  status: string;
  status_text: string;
  order_type: string;
  product: string;
  sku: string;
  pack: string;
  qty: string;
  unit: string;
  units: string;
  goods_total: string;
  warehouses: string;
  parts: number;
  created_at: string;
  hold_until: string | null;
  closed_reason: string | null;
  can_cancel: boolean;
  invoice_href: string;
  delivery_total?: string | null;
  delivered_total?: string | null;
  delivery_charge_status: "set" | "not set";
};
