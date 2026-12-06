// Manager approval page. Values are inserted as plain text only (textContent), never as HTML.
const $ = (id) => document.getElementById(id);

async function call(url, body) {
  const r = await fetch(url, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "same-origin",
  });
  return { status: r.status, data: await r.json() };
}

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

async function act(url, body) {
  const { data } = await call(url, body);
  $("msg").textContent = data.message || "";
  load();
}

function card(o) {
  const c = el("div", null, "order " + o.status);
  c.appendChild(el("h3", `Order #${o.order_id} · ${o.invoice_no} · ${o.status_text}`));
  c.appendChild(el("p", `${o.qty} of ${o.product} from ${o.warehouse} at ${o.price}, amount ${o.amount}.`));
  c.appendChild(el("p", `Ordered by ${o.officer} for ${o.deliver_to}, ${o.created}.` +
    (o.split ? ` Split order: ${o.parts} warehouses must all approve.` : "") +
    (o.hold_until && o.status === "pending_approval" ? ` Held until ${o.hold_until}.` : "")));
  c.appendChild(el("p", `Your decision: ${o.decision}. Your part: ${o.part_status}.` +
    (o.closed_reason ? ` ${o.closed_reason}` : "")));
  const a = el("a", "Proforma invoice");
  a.href = `/invoice/${o.order_id}`;
  a.target = "_blank";
  a.rel = "noopener";
  c.appendChild(a);
  const row = el("div", null, "actions");
  if (o.can_decide) {
    const reason = el("input");
    reason.placeholder = "Reason (optional)";
    reason.maxLength = 300;
    const ok = el("button", "Approve");
    ok.type = "button";
    ok.addEventListener("click", () => act("/api/manager/decide", { order_id: o.order_id, decision: "approved", reason: reason.value }));
    const no = el("button", "Reject");
    no.type = "button";
    no.className = "reject";
    no.addEventListener("click", () => act("/api/manager/decide", { order_id: o.order_id, decision: "rejected", reason: reason.value }));
    row.append(reason, ok, no);
  }
  if (o.can_dispatch) {
    const b = el("button", "Mark dispatched");
    b.type = "button";
    b.addEventListener("click", () => act("/api/manager/dispatch", { order_id: o.order_id }));
    row.appendChild(b);
  }
  if (o.can_deliver) {
    const b = el("button", "Mark delivered");
    b.type = "button";
    b.addEventListener("click", () => act("/api/manager/deliver", { order_id: o.order_id }));
    row.appendChild(b);
  }
  c.appendChild(row);
  return c;
}

async function load() {
  const { status, data } = await call("/api/manager/orders");
  if (status === 401) return location.reload();
  const box = $("orders");
  box.replaceChildren();
  if (!data.orders.length) box.appendChild(el("p", "No orders for your warehouse."));
  for (const o of data.orders) box.appendChild(card(o));
}

function signedIn(name, warehouse) {
  $("login").hidden = true;
  $("list").hidden = false;
  $("logout").hidden = false;
  $("who").textContent = `${name} · ${warehouse}`;
  load();
  // Updates by itself every 10 s while the page is visible (new orders appear without reloading).
  // Not while a reason is being typed.
  setInterval(() => {
    const typing = [...document.querySelectorAll("#orders input")].some((i) => i === document.activeElement || i.value);
    if (document.visibilityState === "visible" && !typing) load();
  }, 5000);
}

$("login").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("login-msg").textContent = "Checking…";
  const { data } = await call("/api/manager/login", { phone: $("phone").value, password: $("pin").value });
  $("pin").value = "";
  if (data.ok) { $("login-msg").textContent = ""; signedIn(data.name, data.warehouse); }
  else $("login-msg").textContent = data.message;
});

$("logout").addEventListener("click", async () => { await call("/api/manager/logout", {}); location.reload(); });

(async () => {
  const { data } = await call("/api/manager/me");
  if (data.signed_in) signedIn(data.name, data.warehouse);
  else $("login").hidden = false;
})();
