// Shared by the pilot pages: key status and demo label banners.
"use strict";
async function pilotStatus() {
  try {
    const r = await fetch("/pilot/api/status", { cache: "no-store" });
    const s = await r.json();
    const kb = document.getElementById("keyBanner");
    if (!s.gemini_key_set) {
      kb.textContent = (s.message || "Gemini key not set") + ". Voice and chat are off; the dashboard still works.";
      kb.hidden = false;
    }
    document.getElementById("demoBanner").textContent = s.data_label || "DEMO DATA";
    return s;
  } catch {
    return { gemini_key_set: false };
  }
}
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v;
    else if (v !== undefined && v !== null) e.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined) e.append(k instanceof Node ? k : String(k));
  return e;
}
