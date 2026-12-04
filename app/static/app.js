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
  const { data } = await post("/api/login", { phone: $("phone").value, pin: $("pin").value });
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
