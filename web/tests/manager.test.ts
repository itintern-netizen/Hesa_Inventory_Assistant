// Manager app: tabs, offered actions, confirm wording and the requests sent.
import { test } from "node:test";
import assert from "node:assert/strict";
import { actionsFor, confirmText, requestFor, tabOf, type ManagerOrder } from "../lib/manager.ts";

function row(over: Partial<ManagerOrder> = {}): ManagerOrder {
  return {
    order_id: 7, invoice_no: "PF-000007", status: "pending_approval", status_text: "pending approval", officer: "TEST officer",
    deliver_to: "GJ-Dahod", product: "Santoor Soap 43 gm (SKU 1182), box of 72 pcs", warehouse: "GJ-Dahod", qty: "3 boxes",
    price: "Rs 20.00 per box", amount: "Rs 60.00", decision: "pending", part_status: "reserved", parts: 1, split: false,
    closed_reason: null, created: "06 Dec 10:00 IST", hold_until: null, can_decide: true, can_dispatch: false, can_deliver: false,
    ...over,
  };
}

test("rows go to the tab of this warehouse's part", () => {
  assert.equal(tabOf(row()), "pending");
  assert.equal(tabOf(row({ status: "ready_for_delivery" })), "ready");
  assert.equal(tabOf(row({ status: "ready_for_delivery", part_status: "dispatched" })), "dispatched"); // split, others not yet
  assert.equal(tabOf(row({ status: "dispatched", part_status: "dispatched" })), "dispatched");
  assert.equal(tabOf(row({ status: "delivered", part_status: "delivered" })), "delivered");
  for (const status of ["rejected", "cancelled", "expired"]) assert.equal(tabOf(row({ status, part_status: "released" })), null);
});

test("actions follow the server's can_* flags only", () => {
  assert.deepEqual(actionsFor(row()), ["approve", "reject"]);
  assert.deepEqual(actionsFor(row({ can_decide: false, decision: "approved" })), []); // waiting for other warehouses
  assert.deepEqual(actionsFor(row({ can_decide: false, can_dispatch: true })), ["dispatch"]);
  assert.deepEqual(actionsFor(row({ can_decide: false, can_deliver: true })), ["deliver"]);
  assert.deepEqual(actionsFor(row({ can_decide: false })), []);
});

test("dispatch confirm warns that stock is lowered for good", () => {
  const c = confirmText("dispatch", row());
  assert.match(c.warn!, /permanently lowers the stock on hand at GJ-Dahod by 3 boxes/);
  assert.match(c.warn!, /cannot be undone/);
  assert.equal(confirmText("approve", row()).warn, undefined);
  assert.equal(confirmText("deliver", row()).yes, "Yes, delivered");
});

test("requests use the existing endpoints and never carry a manager or warehouse id", () => {
  assert.deepEqual(requestFor("approve", 7), { path: "/api/manager/decide", body: { order_id: 7, decision: "approved" } });
  assert.deepEqual(requestFor("reject", 7, "  no truck "), { path: "/api/manager/decide", body: { order_id: 7, decision: "rejected", reason: "no truck" } });
  assert.deepEqual(requestFor("reject", 7, "  "), { path: "/api/manager/decide", body: { order_id: 7, decision: "rejected", reason: null } });
  assert.deepEqual(requestFor("dispatch", 7), { path: "/api/manager/dispatch", body: { order_id: 7 } });
  assert.deepEqual(requestFor("deliver", 7), { path: "/api/manager/deliver", body: { order_id: 7 } });
});
