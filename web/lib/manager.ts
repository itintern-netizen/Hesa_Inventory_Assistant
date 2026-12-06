// Warehouse manager app: which tab a row belongs in and which actions it offers.
// Rows come from FastAPI /api/manager/orders (one row per order part at this manager's warehouse).
// Actions are offered only where the server's can_* flags say the procedures allow them; the
// database checks again on every call.

export type ManagerOrder = {
  order_id: number;
  invoice_no: string;
  status: string;
  status_text: string;
  officer: string;
  deliver_to: string;
  product: string;
  warehouse: string;
  qty: string;
  price: string;
  amount: string;
  delivery?: string; // this warehouse's delivery charge to the officer's home warehouse, or "not set"
  delivered?: string | null; // this part delivered: goods + this warehouse's delivery charge (null when not set)
  decision: string | null;
  part_status: string;
  parts: number;
  split: boolean;
  closed_reason: string | null;
  created: string;
  hold_until: string | null;
  can_decide: boolean;
  can_dispatch: boolean;
  can_deliver: boolean;
};

export type ManagerMe = { signed_in: boolean; name?: string; warehouse?: string };

export type Tab = "pending" | "ready" | "dispatched" | "delivered";

export const TABS: { id: Tab; label: string }[] = [
  { id: "pending", label: "Pending approval" },
  { id: "ready", label: "Ready for delivery" },
  { id: "dispatched", label: "Dispatched" },
  { id: "delivered", label: "Delivered" },
];

/** The tab for this warehouse's part, or null (rejected, cancelled, expired: not shown). */
export function tabOf(o: ManagerOrder): Tab | null {
  if (o.part_status === "delivered") return "delivered";
  if (o.part_status === "dispatched") return "dispatched";
  if (o.part_status !== "reserved") return null; // released
  if (o.status === "pending_approval") return "pending";
  if (o.status === "ready_for_delivery") return "ready";
  return null;
}

export type Action = "approve" | "reject" | "dispatch" | "deliver";

export function actionsFor(o: ManagerOrder): Action[] {
  if (o.can_decide) return ["approve", "reject"];
  if (o.can_dispatch) return ["dispatch"];
  if (o.can_deliver) return ["deliver"];
  return [];
}

export const ACTION_LABEL: Record<Action, string> = {
  approve: "Approve",
  reject: "Reject",
  dispatch: "Dispatch",
  deliver: "Mark delivered",
};

/** What the confirm step says. Dispatch carries the stock warning. */
export function confirmText(a: Action, o: ManagerOrder): { text: string; warn?: string; yes: string } {
  const what = `order #${o.order_id}: ${o.qty} of ${o.product} from ${o.warehouse}`;
  switch (a) {
    case "approve":
      return { text: `Approve ${what}?`, yes: "Yes, approve" };
    case "reject":
      return {
        text: `Reject ${what}? The reserved stock is released for the whole order.`,
        warn: o.split
          ? `This is a split order: rejecting your part cancels the whole order, including the parts other warehouses approved, and releases their held stock too.`
          : undefined,
        yes: "Yes, reject",
      };
    case "dispatch":
      return {
        text: `Dispatch ${what}?`,
        warn: `Dispatch permanently lowers the stock on hand at ${o.warehouse} by ${o.qty}. It cannot be undone, and the officer can no longer cancel.`,
        yes: "Yes, dispatch",
      };
    case "deliver":
      return { text: `Mark ${what} as delivered to ${o.deliver_to}?`, yes: "Yes, delivered" };
  }
}

/** The request for an action: always the existing endpoints; the manager comes from the session cookie. */
export function requestFor(a: Action, orderId: number, reason?: string): { path: string; body: Record<string, unknown> } {
  if (a === "approve") return { path: "/api/manager/decide", body: { order_id: orderId, decision: "approved" } };
  if (a === "reject") return { path: "/api/manager/decide", body: { order_id: orderId, decision: "rejected", reason: reason?.trim() || null } };
  if (a === "dispatch") return { path: "/api/manager/dispatch", body: { order_id: orderId } };
  return { path: "/api/manager/deliver", body: { order_id: orderId } };
}
