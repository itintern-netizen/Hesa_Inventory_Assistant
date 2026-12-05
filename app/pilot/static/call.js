// Pilot caller surface: live voice call (mic 16 kHz PCM -> /pilot/ws -> LIVE_MODEL; 24 kHz PCM back,
// played at once; cleared on barge-in) and the typed fallback (/pilot/api/chat, LOGIC_MODEL).
// Every number shown here comes from the server's tool results.
"use strict";

const $ = (id) => document.getElementById(id);
const ERR = {
  mic_denied: "Microphone permission was denied. Allow the microphone for this site, or type below.",
  no_mic: "No microphone was found. Connect one, or type below.",
  unsupported: "Voice calls are not supported in this browser. Use Chrome or Edge, or type below.",
  connection_lost: "The call connection dropped. Start the call again, or type below.",
};
let call = null;
let keySet = false;

// ---------------------------------------------------------------- call engine
class LiveCall {
  constructor(home) {
    this.home = home;
    this.playing = new Set();
    this.nextStart = 0;
    this.muted = false;
    this.done = false;
    this.lastRole = null;
    this.breakNext = false;
  }

  async start() {
    setState("connecting", "Connecting…");
    if (!navigator.mediaDevices?.getUserMedia || typeof AudioWorkletNode === "undefined") return this.fail(ERR.unsupported);
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { noiseSuppression: true, echoCancellation: true, autoGainControl: true, channelCount: 1 },
      });
    } catch (e) {
      return this.fail(e && e.name === "NotFoundError" ? ERR.no_mic : ERR.mic_denied);
    }
    try {
      this.outCtx = new AudioContext({ sampleRate: 24000 });
      this.micCtx = new AudioContext();
      await this.micCtx.audioWorklet.addModule("/pilot/static/pcm-capture.js");
    } catch {
      return this.fail(ERR.unsupported);
    }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    this.ws = new WebSocket(`${proto}//${location.host}/pilot/ws?home=${encodeURIComponent(this.home)}`);
    this.ws.binaryType = "arraybuffer";
    this.ws.onmessage = (m) => this.onMessage(m);
    this.ws.onclose = () => (this.done ? this.cleanup() : this.fail(ERR.connection_lost));
  }

  startMic() {
    const src = this.micCtx.createMediaStreamSource(this.stream);
    this.node = new AudioWorkletNode(this.micCtx, "pcm-capture");
    this.node.port.onmessage = (e) => {
      if (!this.muted && this.ws && this.ws.readyState === WebSocket.OPEN) this.ws.send(e.data);
    };
    src.connect(this.node);
    this.micCtx.resume();
    this.outCtx.resume();
  }

  onMessage(m) {
    if (m.data instanceof ArrayBuffer) return this.play(m.data);
    let d;
    try {
      d = JSON.parse(m.data);
    } catch {
      return;
    }
    if (d.type === "ready") {
      setState("listening", "Listening…");
      startTimer();
      this.startMic();
    } else if (d.type === "transcript") addTranscript(d.role === "officer" ? "caller" : "agent", d.text, this);
    else if (d.type === "interrupted") this.clearPlayback();
    else if (d.type === "turn_complete") this.breakNext = true;
    else if (d.type === "pilot") showResult(d.tool, d.result);
    else if (d.type === "status") $("state").textContent = d.text || ($("state").dataset.label ?? "");
    else if (d.type === "error") this.fail(d.message);
    else if (d.type === "ended") this.done = true;
  }

  play(buf) {
    if (!this.outCtx || this.done) return;
    const pcm = new Int16Array(buf);
    const audio = this.outCtx.createBuffer(1, pcm.length, 24000);
    const ch = audio.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 0x8000;
    const src = this.outCtx.createBufferSource();
    src.buffer = audio;
    src.connect(this.outCtx.destination);
    const at = Math.max(this.outCtx.currentTime + 0.02, this.nextStart);
    src.start(at);
    this.nextStart = at + audio.duration;
    this.playing.add(src);
    setState("speaking", "Speaking…");
    src.onended = () => {
      this.playing.delete(src);
      if (!this.playing.size && !this.done) setState("listening", this.muted ? "Muted" : "Listening…");
    };
  }

  clearPlayback() {
    for (const s of this.playing) {
      s.onended = null;
      try {
        s.stop();
      } catch {}
    }
    this.playing.clear();
    this.nextStart = 0;
    if (!this.done) setState("listening", this.muted ? "Muted" : "Listening…");
  }

  setMuted(on) {
    this.muted = on;
    this.send({ type: on ? "mute" : "unmute" });
    setState("listening", on ? "Muted" : "Listening…");
  }

  send(o) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(o));
  }

  end() {
    this.done = true;
    this.send({ type: "end" });
    this.cleanup();
  }

  fail(text) {
    if (this.failed) return;
    this.failed = true;
    this.done = true;
    $("callError").textContent = text || ERR.connection_lost;
    $("callError").hidden = false;
    this.cleanup();
  }

  cleanup() {
    this.clearPlayback();
    try {
      this.node && this.node.disconnect();
    } catch {}
    this.stream && this.stream.getTracks().forEach((t) => t.stop());
    this.micCtx && this.micCtx.close().catch(() => {});
    this.outCtx && this.outCtx.close().catch(() => {});
    this.micCtx = this.outCtx = this.stream = this.node = null;
    if (this.ws && this.ws.readyState <= WebSocket.OPEN) {
      this.ws.onclose = null;
      this.ws.close();
    }
    this.ws = null;
    callEnded();
  }
}

// ---------------------------------------------------------------- screen
let timerId = null;
function startTimer() {
  const t0 = Date.now();
  $("timer").hidden = false;
  $("timer").textContent = "0:00";
  clearInterval(timerId);
  timerId = setInterval(() => {
    const s = Math.floor((Date.now() - t0) / 1000);
    $("timer").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }, 1000);
}

function setState(kind, label) {
  const st = $("state");
  st.className = "state " + kind;
  st.textContent = label;
  st.dataset.label = label;
}

function callEnded() {
  clearInterval(timerId);
  setState("", "Not in a call");
  $("start").hidden = false;
  $("mute").hidden = true;
  $("end").hidden = true;
  $("home").disabled = false;
  call = null;
}

function addTranscript(role, text, c) {
  if (!text) return;
  const box = $("transcript");
  if (box.querySelector(".muted")) box.textContent = "";
  let last = box.lastElementChild;
  if (!last || last.dataset.role !== role || c.breakNext) {
    last = el("p", { "data-role": role }, el("span", { class: "who" }, role === "caller" ? "You: " : "Assistant: "), el("span", {}));
    box.append(last);
  }
  c.breakNext = false;
  last.lastElementChild.textContent += text;
  box.scrollTop = box.scrollHeight;
}

function stockTable(rows) {
  return el(
    "table",
    {},
    el("thead", {}, el("tr", {}, el("th", {}, "Warehouse"), el("th", { class: "num" }, "km"), el("th", { class: "num" }, "Available"))),
    el("tbody", {}, rows.map((r) => el("tr", {}, el("td", {}, r.warehouse), el("td", { class: "num" }, r.distance_km), el("td", { class: "num" + (r.available === 0 ? " zero" : "") }, r.available)))),
  );
}

function showResult(tool, r) {
  const box = $("results");
  if (box.querySelector(".muted")) box.textContent = "";
  let card;
  if (tool === "search_sku_and_stock") {
    if (r.status === "quoted") {
      const rec = r.recommended_warehouse_id === "SPLIT" ? "Split order (all or nothing)" : (r.options.find((o) => o.warehouse_id === r.recommended_warehouse_id) || {}).warehouse;
      card = el(
        "div",
        { class: "card" },
        el("h3", {}, `${r.product}`, el("span", { class: "tag" }, r.sku)),
        el("p", {}, `${r.quantity} ${r.unit} · ${r.pack} · quote ${r.quote_id}, valid ${r.valid_minutes} min`),
        el("p", {}, el("strong", {}, "Suggested: "), rec || "none"),
        r.split ? el("p", {}, "Split: " + r.split.parts.map((p) => `${p.qty} from ${p.warehouse}`).join(" + ")) : null,
        stockTable(r.stock),
        el("p", { class: "muted small" }, "Nothing is ordered until the assistant reads it back and you say yes."),
      );
    } else if (r.status === "uncertain") {
      card = el("div", { class: "card" }, el("h3", {}, "Which one?"), el("ol", {}, r.options.map((o) => el("li", {}, `${o.product} (${o.pack}) `, el("span", { class: "tag" }, o.sku), ` · ${o.total_available} in stock`))));
    } else if (r.stock) {
      card = el("div", { class: "card" + (r.status === "not_enough_stock" ? " bad" : "") }, el("h3", {}, r.product || "Stock"), el("p", {}, r.status === "need_quantity" ? "How many do you need?" : `Not enough stock for ${r.quantity}. Total available: ${r.total_available}.`), stockTable(r.stock));
    } else card = el("div", { class: "card" }, el("p", {}, r.say || r.status));
  } else if (tool === "place_confirmed_order" || tool === "get_order_status") {
    const o = r.order;
    if (o)
      card = el(
        "div",
        { class: "card ok" },
        el("h3", {}, r.status === "placed" ? "Order placed" : r.status === "already_placed" ? "Already placed (no duplicate)" : "Order status"),
        el("p", { class: "big" }, o.order_id),
        el("p", {}, `${o.quantity} ${o.unit} · ${o.product} (${o.sku}) · ${o.status}`),
        el("p", {}, o.lines.map((l) => `${l.qty} from ${l.warehouse}`).join(" + ")),
      );
    else card = el("div", { class: "card bad" }, el("h3", {}, tool === "place_confirmed_order" ? "Not ordered" : "Order status"), el("p", {}, r.say || r.status));
  }
  if (card) box.prepend(card);
}

// ---------------------------------------------------------------- controls
$("start").onclick = () => {
  if (call) return;
  $("callError").hidden = true;
  $("transcript").textContent = "";
  $("start").hidden = true;
  $("mute").hidden = false;
  $("mute").textContent = "Mute";
  $("mute").setAttribute("aria-pressed", "false");
  $("end").hidden = false;
  $("home").disabled = true;
  call = new LiveCall($("home").value);
  call.start();
};
$("end").onclick = () => call && call.end();
$("mute").onclick = () => {
  if (!call) return;
  const on = !call.muted;
  call.setMuted(on);
  $("mute").textContent = on ? "Unmute" : "Mute";
  $("mute").setAttribute("aria-pressed", String(on));
};

let chatId = null;
$("chatForm").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("chatInput").value.trim();
  if (!text) return;
  $("chatInput").value = "";
  const log = $("chatLog");
  log.append(el("p", {}, el("span", { class: "who" }, "You: "), text));
  const btn = e.submitter;
  if (btn) btn.disabled = true;
  try {
    const r = await fetch("/pilot/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, chat_id: chatId, home: $("home").value }),
    });
    const d = await r.json();
    if (d.chat_id) chatId = d.chat_id;
    (d.events || []).forEach((ev) => showResult(ev.tool, ev.result));
    log.append(el("p", {}, el("span", { class: "who" }, "Assistant: "), d.reply || "No reply."));
  } catch {
    log.append(el("p", { class: "error" }, "The server could not be reached. Please try again."));
  } finally {
    if (btn) btn.disabled = false;
    log.scrollTop = log.scrollHeight;
  }
};
$("home").onchange = () => (chatId = null);

pilotStatus().then((s) => {
  keySet = !!s.gemini_key_set;
  $("start").disabled = !keySet;
  if (!keySet) $("start").title = "Gemini key not set";
});
