// Spoken sentences: built from card fields only. Card data below has the shapes FastAPI returns
// (app/cards.py); values are made up for the test.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mightConfirm, rupees, spokenFor, spokenNotice } from "../lib/spoken.ts";
import type { Card, QuoteCard } from "../lib/types";

const NOW = Date.parse("2026-12-05T17:40:00Z");
const opt = (n: number, warehouse: string, home: boolean, price: string, total: string, km: string | null) => ({
  option_no: n, warehouse, district: "D", state: "Gujarat", is_home: home, unit_price: price, goods_total: total,
  distance_km: km, vs_home_per_unit: home ? null : "0.00", actions: [{ label: "Book", message: `book option ${n}` }],
});
const quote: QuoteCard = {
  type: "quote", quote_id: 9, status: "quoted",
  match: { product: "Lifebuoy Soap Rs. 40", sku: "538", pack: "box of 54 pcs", qty: "20", unit: "box", units: "boxes", change_text: "20 boxes Lifebuoy Soap Rs. 40" },
  product: "Lifebuoy Soap Rs. 40", sku: "538", pack: "box of 54 pcs", qty: "20.000", unit: "box", units: "boxes",
  expires_at: "2026-12-05T17:52:00Z", home_warehouse: "GJ-Dahod",
  home: opt(1, "GJ-Dahod", true, "1810.08", "36201.60", null),
  nearby: [opt(2, "GJ-Mahisagar", false, "1810.08", "36201.60", "55.77"), opt(3, "GJ-Aravalli", false, "1810.08", "36201.60", "101.16")],
  home_ref: null, total_sellable_qty: "364.000", short_qty: null, split: null, delivery_charge_status: "not set",
  policy_text: "Policy: ...", hint: "To book, reply \"book option 1\"", refresh_message: "20 boxes Lifebuoy Soap Rs. 40",
};

test("rupees are spoken as rupees and paise", () => {
  assert.equal(rupees("1810.08"), "1,810 rupees 8 paise");
  assert.equal(rupees("36201.60"), "36,201 rupees 60 paise");
  assert.equal(rupees("500.00"), "500 rupees");
  assert.equal(rupees(null), "");
});

test("quote: product, quantity, home warehouse, total, nearby, validity and the next question", () => {
  assert.equal(
    spokenFor(quote, NOW),
    "Lifebuoy Soap Rs. 40, 20 boxes. Your home warehouse GJ-Dahod: 1,810 rupees 8 paise per box, total 36,201 rupees 60 paise. " +
      "Nearby: GJ-Mahisagar, 1,810 rupees 8 paise per box, total 36,201 rupees 60 paise, and 1 more on screen. " +
      "Price valid for 12 minutes. Which warehouse do you want? Tap Book to choose.",
  );
});

test("quote without the home warehouse names the nearest", () => {
  const s = spokenFor({ ...quote, home: null, nearby: [quote.nearby[0]] }, NOW)!;
  assert.match(s, /Your home warehouse does not have the full quantity\. Nearest: GJ-Mahisagar/);
});

test("split quote lists the parts and the combined total", () => {
  const split: QuoteCard = {
    ...quote, status: "no_single_warehouse", home: null, nearby: [], qty: "400.000", unit: "piece", units: "pieces",
    product: "Surf Excel Easy Wash Detergent 750Gm",
    split: {
      complete: true, covered_qty: "400.000", goods_total: "33884.64", actions: [{ label: "Book split", message: "book split" }],
      parts: [
        { part_no: 1, warehouse: "GJ-Dahod", state: "Gujarat", is_home: true, qty: "298.000", unit_price: "84.63", goods_total: "25219.74" },
        { part_no: 2, warehouse: "GJ-Panchmahal-Godhra", state: "Gujarat", is_home: false, qty: "102.000", unit_price: "84.95", goods_total: "8664.90" },
      ],
    },
  };
  assert.equal(
    spokenFor(split, NOW),
    "No single warehouse has 400 pieces of Surf Excel Easy Wash Detergent 750Gm. Split from 2 warehouses: GJ-Dahod 298, " +
      "GJ-Panchmahal-Godhra 102. Combined total 33,884 rupees 64 paise. Price valid for 12 minutes. Tap Book split to continue.",
  );
});

test("questions ask the next question", () => {
  assert.equal(spokenFor({ type: "question", ask: "pack", product: "Lifebuoy Soap Rs. 40", items: [
    { n: 1, pack: "box of 54 pcs", actions: [] }, { n: 2, pack: "box of 126 pcs", actions: [] }] }),
    "Lifebuoy Soap Rs. 40 comes in 2 packs. Which pack do you want?");
  assert.equal(spokenFor({ type: "question", ask: "product", items: [{ n: 1, product: "Santoor Soap 43 gm", sku: "1", actions: [] },
    { n: 2, product: "Santoor Soap 100 gm", sku: "2", actions: [] }] }), "I found 2 matching products, first Santoor Soap 43 gm. Which one do you mean?");
  assert.equal(spokenFor({ type: "question", ask: "confirm", product: "Santoor Soap 43 gm", sku: "1" }), "Did you mean Santoor Soap 43 gm?");
  assert.equal(spokenFor({ type: "question", ask: "qty", product: "Parle G", pack: "box of 72 pcs", unit: "box" }),
    "Parle G, box of 72 pcs. How many boxes do you need?");
});

test("confirmations say to tap the button; they never ask to say yes", () => {
  const book = spokenFor({ type: "confirm", action: "book", actions: [], product: "Lifebuoy Soap Rs. 40", uom_code: "bx", qty: "20.000",
    goods_total: "36201.60", parts: [{ warehouse: "GJ-Dahod", is_home: true, qty: "20.000", unit_price: "1810.08", goods_total: "36201.60" }] })!;
  assert.equal(book, "Please check: 20 boxes of Lifebuoy Soap Rs. 40 from GJ-Dahod, total 36,201 rupees 60 paise. Tap Yes, book on the screen to confirm.");
  const cancel = spokenFor({ type: "confirm", action: "cancel", actions: [], order_id: 43, product: "Lifebuoy Soap Rs. 40" })!;
  assert.match(cancel, /Tap Yes, cancel on the screen/);
  assert.doesNotMatch(book + cancel, /say yes|reply yes/i);
});

test("booked order, already booked, errors and the small cards", () => {
  const order = { order_id: 43, invoice_no: "PF-000043", status: "pending_approval", status_text: "pending approval", order_type: "single",
    product: "Lifebuoy Soap Rs. 40", sku: "538", uom_code: "bx", pcs_per_unit: "54.000", qty: "20.000", goods_total: "36201.60",
    created_at: "", hold_until: null, closed_reason: null, home_warehouse: "GJ-Dahod", can_cancel: true, invoice_href: "/invoice/43", parts: [] };
  assert.equal(spokenFor({ type: "order", event: "booked", order }),
    "Booked order 43: 20 boxes of Lifebuoy Soap Rs. 40, total 36,201 rupees 60 paise. Waiting for the warehouse manager's approval.");
  assert.equal(spokenFor({ type: "order", event: "already_booked", order }), "Order 43 is already booked. Nothing new was booked.");
  assert.equal(spokenFor({ type: "error", code: "quote_expired" }), "The quote has expired. Ask again for a fresh price.");
  assert.equal(spokenFor({ type: "error", code: "something_new" }), "That could not be done.");
  assert.equal(spokenFor({ type: "cancelled", order_id: 43 }), "Order 43 is cancelled and its stock released.");
  assert.equal(spokenFor(null), null);
});

test("sentences never contain a floor price, even if a card somehow carried one", () => {
  const sneaky = { ...quote, floor_price: "999.99", home: { ...quote.home!, floor_price: "999.99" } } as unknown as Card;
  const s = spokenFor(sneaky, NOW)!;
  assert.doesNotMatch(s, /floor|999/i);
});

test("voice yes-words are recognised in every offered language", () => {
  for (const t of ["yes", "Yes please", "haan", "haan book kar do", "ok", "हाँ", "जी हाँ", "હા", "అవును"]) assert.equal(mightConfirm(t), true, t);
  for (const t of ["20 boxes Lifebuoy soap", "book option 1", "no", "nahin", "cancel order 12", "teen bori atta"]) assert.equal(mightConfirm(t), false, t);
});

test("dropped booking and cancel notices have fixed spoken sentences", () => {
  assert.match(spokenNotice("book_dropped")!, /Nothing was booked/);
  assert.match(spokenNotice("cancel_dropped")!, /not cancelled/);
  assert.equal(spokenNotice(undefined), null);
  assert.equal(spokenNotice("anything else"), null);
});
