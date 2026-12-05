// The short sentence read aloud for each chat card. Built here from the card's structured fields
// only, never from the reply text or any model output. Cards never carry a floor price
// (FastAPI app/cards.py refuses it), and nothing here reads price fields other than the selling
// price and goods totals.
import type { Card, QuoteCard } from "./types";

/** "1,810 rupees 8 paise"; whole rupees when there are no paise. */
export function rupees(x: string | number | null | undefined): string {
  const n = Number(x);
  if (x === null || x === undefined || x === "" || !Number.isFinite(n)) return "";
  const paise = Math.round(Math.abs(n) * 100) % 100;
  const whole = Math.trunc(Math.abs(n)).toLocaleString("en-IN");
  return `${whole} rupees${paise ? ` ${paise} paise` : ""}`;
}

function count(x: string | number | null | undefined): string {
  const n = Number(x);
  return Number.isFinite(n) ? n.toLocaleString("en-IN", { maximumFractionDigits: 3 }) : "";
}

function units(unit: string, n: string | number): string {
  if (Number(n) === 1 || unit.endsWith("s")) return unit;
  return unit.endsWith("x") ? unit + "es" : unit + "s";
}

const UNIT: Record<string, string> = { bx: "box", bag: "bag", "gunny bag": "gunny bag", pcs: "piece", pk: "pack", jar: "jar", bucket: "bucket", kg: "kg", unit: "unit" };
const unitOf = (uom?: string) => UNIT[uom ?? ""] ?? uom ?? "unit";

function minutesLeft(expiresAt: string | null, now: number): number | null {
  if (!expiresAt) return null;
  return Math.max(0, Math.floor((new Date(expiresAt).getTime() - now) / 60000));
}

function validity(expiresAt: string | null, now: number): string {
  const m = minutesLeft(expiresAt, now);
  if (m === null) return "";
  if (m === 0) return " This price is about to expire.";
  return ` Price valid for ${m} ${m === 1 ? "minute" : "minutes"}.`;
}

/** One final price: the delivered price when the delivery charge is set, else the goods total. */
function finalPrice(goods: string | null | undefined, delivered: string | null | undefined, set: boolean): string {
  if (set) return delivered ? `delivered to your location it will be ${rupees(delivered)}` : "the delivered price is not available";
  return `total ${rupees(goods)}`;
}

function quote(q: QuoteCard, now: number): string {
  const set = q.delivery_charge_status === "set";
  const what = `${q.product}, ${count(q.qty)} ${q.units}.`;
  if (q.status === "quoted") {
    const parts = [what];
    if (q.home) {
      parts.push(
        set
          ? `Your home warehouse ${q.home.warehouse}: ${finalPrice(q.home.goods_total, q.home.delivered_total, set)}.`
          : `Your home warehouse ${q.home.warehouse}: ${rupees(q.home.unit_price)} per ${q.unit}, total ${rupees(q.home.goods_total)}.`,
      );
    } else {
      parts.push("Your home warehouse does not have the full quantity.");
    }
    const near = q.nearby[0];
    if (near) {
      const more = q.nearby.length - 1;
      parts.push(
        (set
          ? `${q.home ? "Other warehouse" : "Cheapest delivered"}: ${near.warehouse}, ${finalPrice(near.goods_total, near.delivered_total, set)}`
          : `${q.home ? "Nearby" : "Nearest"}: ${near.warehouse}, ${rupees(near.unit_price)} per ${q.unit}, total ${rupees(near.goods_total)}`) +
          (more > 0 ? `, and ${more} more on screen.` : "."),
      );
    }
    return parts.join(" ") + validity(q.expires_at, now) + " Which warehouse do you want? Tap Book to choose.";
  }
  if (q.split && q.split.parts.length) {
    const list = q.split.parts.map((p) => `${p.warehouse} ${count(p.qty)}`).join(", ");
    return (
      `No single warehouse has ${count(q.qty)} ${q.units} of ${q.product}. ` +
      `Split from ${q.split.parts.length} warehouses: ${list}. ` +
      (set ? `All together, ${finalPrice(q.split.goods_total, q.split.delivered_total, set)}.` : `Combined total ${rupees(q.split.goods_total)}.`) +
      (q.split.complete ? validity(q.expires_at, now) + " Tap Book split to continue." : " The split does not cover the full quantity.")
    );
  }
  if (q.status === "unavailable") return `Not enough stock of ${q.product}. Short by ${count(q.short_qty)} ${units(q.unit, q.short_qty ?? 2)}.`;
  if (q.status === "needs_manual_price") return `${q.product} needs a price to be set by hand, so it can't be quoted now.`;
  if (q.status === "outside_policy") return `Only warehouses outside your allowed area have ${q.product} in that quantity.`;
  return `No quote for ${q.product}.`;
}

const ERRORS: Record<string, string> = {
  quote_expired: "The quote has expired. Ask again for a fresh price.",
  quote_changed: "Prices or the allowed area changed. Nothing was booked. Ask again for a fresh price.",
  not_enough_stock: "There is not enough stock now. Nothing was booked.",
  already_booked: "That quote is already booked. Nothing new was booked.",
  booking_failed: "The booking failed. Nothing was booked.",
  no_quote: "There is no quote to book yet. Tell me the product and quantity first.",
  nothing_pending: "There is nothing waiting for confirmation.",
  order_not_found: "I can't find that order.",
  cannot_cancel: "That order can't be cancelled now.",
  nothing_to_cancel: "You have no order that can be cancelled.",
  cancel_failed: "The order could not be cancelled.",
  quote_failed: "I couldn't get a quote for that.",
};

/** The sentence to speak for a card, or null when there is nothing to say. now = Date.now(). */
/** Fixed sentences for a dropped booking or cancel (never the server's text). */
export function spokenNotice(code: string | null | undefined): string | null {
  if (code === "book_dropped") return "The booking waiting for your yes is dropped. Nothing was booked.";
  if (code === "cancel_dropped") return "The cancel waiting for your yes is dropped. The order is not cancelled.";
  return null;
}

export function spokenFor(card: Card | null | undefined, now: number = Date.now()): string | null {
  if (!card) return null;
  switch (card.type) {
    case "quote":
      return quote(card, now);
    case "question":
      if (card.ask === "product") {
        const first = card.items?.[0];
        return `I found ${card.items?.length ?? 0} matching products${first ? `, first ${first.product}` : ""}. Which one do you mean?`;
      }
      if (card.ask === "pack") return `${card.product} comes in ${card.items?.length ?? 0} packs. Which pack do you want?`;
      if (card.ask === "confirm") return `Did you mean ${card.product}?`;
      return `${card.product}, ${card.pack}. How many ${units(card.unit ?? "unit", 2)} do you need?`;
    case "confirm":
      if (card.action === "cancel") return `Cancel order ${card.order_id}, ${card.product}? Tap Yes, cancel on the screen to confirm.`;
      {
        const unit = unitOf(card.uom_code);
        const from = (card.parts ?? []).map((p) => p.warehouse).join(" and ");
        return (
          `Please check: ${count(card.qty)} ${units(unit, card.qty ?? 2)} of ${card.product} from ${from}, ` +
          (card.delivered_total !== undefined && card.delivered_total !== null
            ? `delivered to your location it will be ${rupees(card.delivered_total)}.`
            : `total ${rupees(card.goods_total)}.`) +
          " Tap Yes, book on the screen to confirm."
        );
      }
    case "order": {
      const o = card.order;
      const unit = unitOf(o.uom_code);
      if (card.event === "already_booked") return `Order ${o.order_id} is already booked. Nothing new was booked.`;
      if (card.event === "status") return `Order ${o.order_id}, ${o.product}: ${o.status_text}.`;
      return (
        `Booked order ${o.order_id}: ${count(o.qty)} ${units(unit, o.qty)} of ${o.product}, ` +
        (o.delivered_total ? `delivered price ${rupees(o.delivered_total)}.` : `total ${rupees(o.goods_total)}.`) +
        (o.status === "pending_approval" ? " Waiting for the warehouse manager's approval." : ` Status ${o.status_text}.`)
      );
    }
    case "error":
      return ERRORS[card.code] ?? "That could not be done.";
    case "cancelled":
      return `Order ${card.order_id} is cancelled and its stock released.`;
    case "dropped":
      return "Okay, nothing was booked or cancelled.";
    case "orders_link":
      return "Your orders are on the My Orders screen.";
  }
  return null;
}

// ---- safety: voice never confirms a booking or a cancel

const YES_WORDS = new Set([
  "yes", "yeah", "yep", "ya", "yup", "haan", "han", "haa", "ha", "hanji", "ji", "ok", "okay", "sure", "confirm", "confirmed",
  "done", "theek", "thik", "accha", "acha", "pakka",
  "हाँ", "हां", "हा", "जी", "ठीक", "ओके", "पक्का",
  "હા", "હાં", "જી", "બરાબર", "ઓકે",
  "అవును", "సరే", "ఓకే",
]);

/** True when a spoken message could answer yes to something ("yes", "haan", "ok", ...). Voice never sends these:
 *  bookings, cancels and "Did you mean" answers need a tap on the card's button. */
export function mightConfirm(text: string): boolean {
  return text
    .toLowerCase()
    .split(/[\s,.!?।]+/u)
    .some((w) => YES_WORDS.has(w));
}
