// Chat page. Replies are inserted as plain text only (textContent), never as HTML.
const $ = (id) => document.getElementById(id);

async function post(url, body) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
    credentials: "same-origin",
  });
  return { status: r.status, data: await r.json() };
}

function add(who, text) {
  const div = document.createElement("div");
  div.className = "msg " + who;
  div.textContent = text;
  $("log").appendChild(div);
  $("log").scrollTop = $("log").scrollHeight;
}

// "Agents: Supervisor 0.41s → Product Resolver 1.20s → Procurement 0.15s ∥ Policy 0.04s · total 1.9s"
// Agents whose runs overlap in time ran in parallel and are joined with ∥.
function agentsLine(runs, total) {
  const byAgent = [];
  for (const r of runs) {
    let a = byAgent.find((x) => x.agent === r.agent && !(r.agent === "Supervisor" && r.step === "reply"));
    if (!a) { a = { agent: r.agent, seconds: 0, start: r.start, end: 0, error: false }; byAgent.push(a); }
    if (r.error) a.error = true;
    a.seconds += r.seconds;
    a.start = Math.min(a.start, r.start);
    a.end = Math.max(a.end, r.start + r.seconds);
  }
  const steps = byAgent.filter((a) => !(a.agent === "Supervisor" && a.seconds < 0.005 && byAgent.indexOf(a) > 0));
  let text = "";
  steps.forEach((a, i) => {
    const prev = steps[i - 1];
    const parallel = prev && a.start < prev.end && prev.agent !== "Supervisor";
    text += (i === 0 ? "" : parallel ? " ∥ " : " → ") + `${a.agent} ${a.seconds.toFixed(2)}s` + (a.error ? " (failed)" : "");
  });
  return `Agents: ${text} · total ${Number(total).toFixed(2)}s`;
}

function showChoices(list) {
  const box = $("choices");
  box.replaceChildren();
  for (const c of list || []) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = c;
    b.addEventListener("click", () => send(c));
    box.appendChild(b);
  }
}

function signedIn(name, home) {
  $("login").hidden = true;
  $("chat").hidden = false;
  $("logout").hidden = false;
  $("who").textContent = `${name} · home: ${home}`;
  $("msg").focus();
}

async function send(text) {
  add("me", text);
  showChoices([]);
  $("msg").value = "";
  $("msg").disabled = true;
  try {
    const { status, data } = await post("/api/chat", { message: text });
    if (data.resolved) {
      const r = data.resolved;
      add("resolved", `Resolved: ${r.product} · SKU ${r.sku} · ${r.pack} · quantity ${r.qty}`);
    }
    add("bot", data.reply);
    for (const l of data.links || []) {
      const a = document.createElement("a");
      a.href = l.href;
      a.target = "_blank";
      a.rel = "noopener";
      a.textContent = l.text;
      const div = document.createElement("div");
      div.className = "msg link";
      div.appendChild(a);
      $("log").appendChild(div);
    }
    if (data.runs && data.runs.length) add("agents", agentsLine(data.runs, data.seconds));
    showChoices(data.choices);
    if (status === 401) location.reload();
  } catch (e) {
    add("bot", "Could not reach the app. Is it still running?");
  } finally {
    $("msg").disabled = false;
    $("msg").focus();
  }
}

$("login").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("login-msg").textContent = "Checking…";
  const { data } = await post("/api/login", { phone: $("phone").value, password: $("pin").value });
  $("pin").value = "";
  if (data.ok) {
    $("login-msg").textContent = "";
    signedIn(data.name, data.home);
    add("bot", data.message + " What do you need?");
  } else {
    $("login-msg").textContent = data.message;
  }
});

$("send").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = $("msg").value.trim();
  if (text) send(text);
});

$("logout").addEventListener("click", async () => {
  await post("/api/logout");
  location.reload();
});

(async () => {
  const r = await fetch("/api/me", { credentials: "same-origin" });
  const d = await r.json();
  if (d.signed_in) signedIn(d.name, d.home);
  else $("login").hidden = false;
})();
