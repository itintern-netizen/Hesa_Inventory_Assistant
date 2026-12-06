// Warehouse dashboard: stock for every SKU in the 3 warehouses, recent orders, live via SSE.
"use strict";

const $ = (id) => document.getElementById(id);
let data = null;
const flashing = new Set(); // "SKU|WH" cells changed by the last order

function cls(qty, low) {
  return "num" + (qty === 0 ? " zero" : qty <= low ? " low" : "");
}

function render() {
  if (!data) return;
  const whs = data.warehouses;
  const onlyLow = $("onlyLow").checked;
  $("stock").tHead.replaceChildren(
    el("tr", {}, el("th", {}, "SKU"), el("th", {}, "Product"), el("th", {}, "Pack"), whs.map((w) => el("th", { class: "num" }, w.name)), el("th", { class: "num" }, "Total")),
  );
  const rows = data.skus
    .filter((s) => !onlyLow || whs.some((w) => (s.stock[w.warehouse_id] ?? 0) <= s.low_level))
    .map((s) => {
      const total = whs.reduce((a, w) => a + (s.stock[w.warehouse_id] ?? 0), 0);
      return el(
        "tr",
        {},
        el("td", {}, s.sku),
        el("td", {}, s.name),
        el("td", {}, s.pack),
        whs.map((w) => {
          const q = s.stock[w.warehouse_id] ?? 0;
          return el("td", { class: cls(q, s.low_level) + (flashing.has(`${s.sku}|${w.warehouse_id}`) ? " flash" : ""), title: `low at ${s.low_level}` }, q);
        }),
        el("td", { class: "num" }, total),
      );
    });
  $("stock").tBodies[0].replaceChildren(...rows);
  const box = $("orders");
  if (!data.orders.length) return box.replaceChildren(el("p", { class: "muted" }, "No orders yet."));
  box.replaceChildren(
    el(
      "table",
      {},
      el("thead", {}, el("tr", {}, el("th", {}, "Order ID"), el("th", {}, "Product"), el("th", { class: "num" }, "Qty"), el("th", {}, "From"), el("th", {}, "Via"), el("th", {}, "Time"))),
      el(
        "tbody",
        {},
        data.orders.map((o) =>
          el(
            "tr",
            {},
            el("td", {}, el("strong", {}, o.order_id)),
            el("td", {}, `${o.product} (${o.sku})`),
            el("td", { class: "num" }, `${o.quantity} ${o.unit}`),
            el("td", {}, o.lines.map((l) => `${l.qty} ${l.warehouse}`).join(" + ") + (o.kind === "split" ? " (split)" : "")),
            el("td", {}, o.channel),
            el("td", {}, new Date(o.created_at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })),
          ),
        ),
      ),
    ),
  );
}

async function load() {
  const r = await fetch("/pilot/api/snapshot", { cache: "no-store" });
  data = await r.json();
  render();
}

function connect() {
  const es = new EventSource("/pilot/api/events");
  es.addEventListener("hello", () => {
    $("live").textContent = "Live";
    load(); // catch up on anything missed while disconnected
  });
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type !== "order" || !data) return;
    flashing.clear();
    for (const [sku, byWh] of Object.entries(ev.stock || {})) {
      const s = data.skus.find((x) => x.sku === sku);
      if (!s) continue;
      for (const [w, q] of Object.entries(byWh)) {
        if (s.stock[w] !== q) flashing.add(`${sku}|${w}`);
        s.stock[w] = q;
      }
    }
    data.orders = [ev.order, ...data.orders.filter((o) => o.order_id !== ev.order.order_id)].slice(0, 25);
    render();
  };
  es.onerror = () => ($("live").textContent = "Reconnecting…");
}

$("onlyLow").onchange = render;
pilotStatus();
load().then(connect);
