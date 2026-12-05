// Planning page: warehouse-wise aged stock and likely shortages. Plain text only (textContent).
const $ = (id) => document.getElementById(id);

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = String(text);
  if (cls) e.className = cls;
  return e;
}

function table(headers, rows) {
  const t = el("table");
  const tr = el("tr");
  for (const h of headers) tr.appendChild(el("th", h));
  const thead = el("thead");
  thead.appendChild(tr);
  t.appendChild(thead);
  const tb = el("tbody");
  for (const r of rows) {
    const row = el("tr");
    for (const c of r) row.appendChild(el("td", c));
    tb.appendChild(row);
  }
  t.appendChild(tb);
  return t;
}

let data = null;

function render() {
  const box = $("warehouses");
  box.replaceChildren();
  const only = $("pick").value;
  for (const w of data.warehouses) {
    if (only && String(w.warehouse_id) !== only) continue;
    const sec = el("section", null, "plan-wh");
    sec.appendChild(el("h2", `${w.name} (${w.state})`));
    sec.appendChild(el("h3", `Aged stock: older than ${data.settings.aged_stock_days} days (${w.aged.length})`));
    if (w.aged.length) {
      sec.appendChild(table(["Product", "Pack", "Sellable", "Age (days)", "Received (TEST date)", "Value at selling price"],
        w.aged.map((a) => [`${a.product} (SKU ${a.sku})`, a.pack, a.qty, a.age_days, a.received, a.value])));
    } else sec.appendChild(el("p", "None."));
    sec.appendChild(el("h3", `Likely shortages in the next ${data.settings.demand_horizon_days} days (${w.shortages.length})`));
    if (w.shortages.length) {
      sec.appendChild(table(["Product", "Pack", "Sellable", "Expected demand", "Short", "Suggested supply (aged first, then nearest)", "Transfer cost"],
        w.shortages.map((x) => [`${x.product} (SKU ${x.sku})`, x.pack, x.sellable, x.expected, x.short,
          (x.suggestions.map((p) => `${p.qty_text} from ${p.from} (${p.from_state}), ${p.distance_km} km` +
            (p.aged ? `, aged ${p.age_days} days` : "")).join("; ") || "No spare stock within the allowed area") +
            (x.uncovered ? `; still short ${x.uncovered_text}` : ""), "not set"])));
    } else sec.appendChild(el("p", "None."));
    box.appendChild(sec);
  }
}

(async () => {
  const r = await fetch("/api/planning", { credentials: "same-origin" });
  const d = await r.json();
  if (r.status !== 200) { $("msg").textContent = d.message; return; }
  data = d;
  const s = d.settings;
  $("who").textContent = `${d.you.name} · ${d.you.warehouse}`;
  $("msg").textContent = "Suggestions only: nothing is reserved, ordered or moved.";
  $("settings").textContent = `Stock as of ${s.as_of}. Demand history ${s.history_from} to ${s.history_to} ` +
    `(${s.history_days} days, generated). Aged = older than ${s.aged_stock_days} days. Horizon ${s.demand_horizon_days} days. ` +
    `Supply from states ${s.enabled_states} within ${s.max_delivery_km} km (straight line); a source keeps what it needs ` +
    `for its own expected demand, and stock held for open orders is never offered.`;
  const pick = $("pick");
  pick.appendChild(el("option", "All warehouses"));
  pick.firstChild.value = "";
  for (const w of d.warehouses) {
    const o = el("option", w.name);
    o.value = String(w.warehouse_id);
    if (w.name === d.you.warehouse) o.selected = true;
    pick.appendChild(o);
  }
  $("pick-label").hidden = false;
  pick.addEventListener("change", render);
  $("footer").textContent = d.footer;
  render();
})();
