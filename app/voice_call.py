"""The real-time voice call: one WebSocket per call, browser <-> FastAPI <-> live model.
Used by the field officer screen (voice_tools.OfficerToolset).

Browser -> server
  binary frames   16 kHz 16-bit mono PCM from the mic
  {"type": "mute"} / {"type": "unmute"}
  {"type": "card_result", "text": str}   the caller used the screen; the app's reply text
  {"type": "mic", "settings": {...}}     what the browser applied (echo/noise/gain, rate, channels): logged
  {"type": "played"}                     the first reply audio of a turn started playing (timing log)
  {"type": "stats", ...}                 mic level numbers (dB), background noise, noisy mode: numbers only, no audio
  {"type": "end"}
Server -> browser
  binary frames   24 kHz 16-bit mono PCM to play at once
  {"type": "ready", "max_seconds"}
  {"type": "transcript", "role": "officer" | "agent", "text"}     partial text, appended in order
  {"type": "interrupted"}       the caller spoke over the agent: stop and clear playback now
  {"type": "turn_complete"}
  tool events sent by the toolset (e.g. {"type": "reply", ...} or {"type": "pilot", ...})
  {"type": "status", "text"}    e.g. reconnecting
  {"type": "checking"}          a tool is taking longer than VOICE_TOOL_WAIT_MS (shown on screen)
  {"type": "noisy"}             the officer's speech could not be understood (screen hint)
  {"type": "timing", ...}       this turn's times in ms (browser console only)
  {"type": "error", "code", "message"}   then the call ends
  {"type": "ended", "reason"}

A toolset provides: system_instruction, tools ([{"name", "description", "parameters"}]),
  async call(name, args, send_json) -> dict    (raise EndCall(reason) to end the call)
  heard(role, text)                             role "caller" | "agent" (transcripts, for turn tracking)
  event(kind)  (optional)                       "interrupted" | "turn_complete"
  screen_note(text) -> str | None               text for the model when the caller used the screen
"""
import asyncio
import json
import logging
import time

from gemini import KEY_MISSING_TEXT
from live_voice import LiveUnavailable, open_live

log = logging.getLogger("voice")
tlog = logging.getLogger("uvicorn.error")      # timing lines go to the server console


class TurnTimer:
    """Times of one officer turn, in ms from the end of the officer's speech. Times only: no audio,
    no words, no keys. speech_end: the model's end-of-speech signal when it sends one, else the last
    piece of the officer's transcript before the model answered."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.t = {}
        self.tools = []
        self.last_heard = None
        self.logged = False
        self.closed = False          # the model finished speaking this turn

    def heard(self):
        self.last_heard = time.monotonic()

    def mark(self, key):
        if key not in self.t:
            if key in ("tool_call", "first_audio") and "speech_end" not in self.t and self.last_heard:
                self.t["speech_end"] = self.last_heard
            self.t[key] = time.monotonic()

    def tool(self, name, seconds):
        self.tools.append((name, round(seconds * 1000)))

    def report(self):
        """-> dict of ms, or None. Logged once per turn."""
        if self.logged or "first_audio" not in self.t:
            return None
        self.logged = True
        base = self.t.get("speech_end") or self.t.get("tool_call") or self.t["first_audio"]
        ms = lambda k: round((self.t[k] - base) * 1000) if k in self.t else None  # noqa: E731
        out = {"tool_call": ms("tool_call"), "tool_done": ms("tool_done"), "first_audio_sent": ms("first_audio"),
               "first_audio_played": ms("played"), "tools": [f"{n} {d}ms" for n, d in self.tools],
               "tool_ms": sum(d for _, d in self.tools) or None,
               "from": "speech_end" if "speech_end" in self.t else "tool_call"}
        tlog.info("voice turn: speech end -> tool call %s ms, tool done %s ms, first audio sent %s ms, played %s ms%s",
                  out["tool_call"], out["tool_done"], out["first_audio_sent"], out["first_audio_played"],
                  f" ({', '.join(out['tools'])})" if out["tools"] else "")
        return out

MAX_FRAME = 64 * 1024
ERRORS = {
    "signed_out": "Please sign in again, then start the call.",
    "session_timeout": "Your session has timed out. Please sign in again. Typing still works after sign-in.",
    "no_key": KEY_MISSING_TEXT + ". Voice calls are off until GEMINI_API_KEY is set.",
    "provider_unavailable": "The voice service could not be reached. Please type your message, or try the call again.",
    "connection_lost": "The call connection dropped. Start the call again or type.",
    "call_limit": "The call reached its time limit. Start a new call if you need more.",
}


class EndCall(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


async def run_call(ws, *, settings, toolset, alive=None, resume=None, record=None, noisy=False):
    """alive() -> None while the caller may continue, or an ERRORS code to end the call.
    resume: {"handle": str | None, "save": fn(handle)} to continue the live session after the browser
    reconnected (the booking gate starts fresh, so a booking is always read back again); its "call_id"
    continues the pilot record of the dropped call. record: voice_record.CallRecord (pilot numbers)."""
    send_lock = asyncio.Lock()
    closed = False

    async def send_json(obj):
        if closed:
            return
        async with send_lock:
            await ws.send_text(json.dumps(obj))

    async def send_bytes(data):
        if closed:
            return
        async with send_lock:
            await ws.send_bytes(data)

    async def fail(code):
        await send_json({"type": "error", "code": code, "message": ERRORS[code]})

    if alive and alive():
        await fail(alive())
        return alive()
    try:
        live = open_live(settings, toolset.system_instruction, toolset.tools,
                         resume_handle=(resume or {}).get("handle"), noisy=noisy)
        try:
            await live.connect()
        except Exception:
            if not (resume or {}).get("handle"):
                raise
            log.info("live resume failed; starting a fresh session")
            live = open_live(settings, toolset.system_instruction, toolset.tools, noisy=noisy)
            await live.connect()
    except LiveUnavailable:
        await fail("no_key")
        return "no_key"
    except Exception as e:
        log.warning("live connect failed: %s", type(e).__name__)
        await fail("provider_unavailable")
        return "provider_unavailable"

    started = time.monotonic()
    if record:
        await record.start((resume or {}).get("call_id") if (resume or {}).get("handle") else None)
    state = {"muted": False, "heard": "", "empty_turns": 0}
    timer = TurnTimer()
    await send_json({"type": "ready", "max_seconds": settings.max_call_seconds, "capture_ms": settings.capture_ms,
                     "resumed": bool((resume or {}).get("handle"))})

    async def from_browser():
        while True:
            m = await ws.receive()
            if m["type"] == "websocket.disconnect":
                return "hangup"
            if m.get("bytes") is not None:
                if not state["muted"] and len(m["bytes"]) <= MAX_FRAME:
                    await live.send_audio(m["bytes"])
                continue
            try:
                data = json.loads(m.get("text") or "{}")
            except ValueError:
                continue
            kind = data.get("type")
            if kind == "end":
                return "ended"
            if kind == "mute" and not state["muted"]:
                state["muted"] = True
                await live.audio_paused()
            elif kind == "unmute":
                state["muted"] = False
            elif kind == "mic":
                applied = data.get("settings") if isinstance(data.get("settings"), dict) else {}
                keep = {k: applied.get(k) for k in ("echoCancellation", "noiseSuppression", "autoGainControl",
                                                    "sampleRate", "channelCount", "hpfHz", "alcTargetDb", "alcMaxGainDb",
                                                    "noiseCalMs") if k in applied}
                tlog.info("voice mic applied: %s", keep)
            elif kind == "stats":
                keep = {}
                for k in ("avg_level_db", "min_level_db", "noise_db"):
                    v = data.get(k)
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and -120 <= v <= 6:
                        keep[k] = round(float(v), 1)
                toolset.client_stats = {**getattr(toolset, "client_stats", {}), **keep}
            elif kind == "played":
                timer.mark("played")
                out = timer.report()
                if out:
                    if record:
                        asyncio.create_task(record.turn(out))
                    await send_json({"type": "timing", **out})
            elif kind == "card_result":
                text = " ".join(str(data.get("text") or "").split())[:600]
                note = toolset.screen_note(text) if text else None
                if note:
                    await live.send_text(note)

    async def tool_wait_note():
        await asyncio.sleep(settings.tool_wait_ms / 1000)
        await send_json({"type": "checking"})

    async def from_model():
        async for ev in live.events():
            t = ev["type"]
            if t == "audio":
                if "first_audio" not in timer.t:
                    timer.mark("first_audio")
                await send_bytes(ev["data"])
            elif t == "speech_start":
                timer.reset()
            elif t == "speech_end":
                timer.mark("speech_end")
            elif t == "input_text":
                if timer.logged or timer.closed:  # the officer started a new turn
                    timer.reset()
                timer.heard()
                state["heard"] += ev["text"]
                toolset.heard("caller", ev["text"])
                await send_json({"type": "transcript", "role": "officer", "text": ev["text"]})
            elif t == "output_text":
                toolset.heard("agent", ev["text"])
                await send_json({"type": "transcript", "role": "agent", "text": ev["text"]})
            elif t in ("interrupted", "turn_complete"):
                event = getattr(toolset, "event", None)
                if event:
                    event(t)                     # the booking gate tracks read-back turns
                await send_json({"type": t})
                if t == "turn_complete" and "first_audio" in timer.t:
                    timer.closed = True           # logged when the browser says the first audio played
                if t == "turn_complete":
                    # A turn the model answered while hardly any of the officer's words were recognised:
                    # most likely noise. Two in a row -> show "Too noisy" on screen.
                    if len(state["heard"].strip()) < 2 and "first_audio" in timer.t:
                        state["empty_turns"] += 1
                        if state["empty_turns"] >= 2:
                            state["empty_turns"] = 0
                            await send_json({"type": "noisy"})
                    elif state["heard"].strip():
                        state["empty_turns"] = 0
                    state["heard"] = ""
            elif t == "reconnecting":
                await send_json({"type": "status", "text": "Reconnecting…"})
            elif t == "reconnected":
                await send_json({"type": "status", "text": ""})
            elif t == "tool_calls":
                timer.mark("tool_call")
                results = []
                waiting = asyncio.create_task(tool_wait_note())
                try:
                    for c in ev["calls"]:
                        t0 = time.monotonic()
                        try:
                            response = await toolset.call(c["name"], c["args"], send_json)
                        except EndCall as e:
                            return e.reason
                        except Exception as e:
                            log.warning("voice tool %s failed: %s", c["name"], type(e).__name__)
                            response = {"error": "The app could not do that just now. Ask the caller to try again."}
                        timer.tool(c["name"], time.monotonic() - t0)
                        if isinstance(response, dict) and response.pop("_noisy", False):
                            await send_json({"type": "noisy"})
                        results.append({"id": c["id"], "name": c["name"], "response": response})
                finally:
                    waiting.cancel()
                timer.mark("tool_done")
                await live.send_tool_results(results)
        return "connection_lost"

    async def watchdog():
        while True:
            await asyncio.sleep(5)
            reason = alive() if alive else None
            if reason:
                return reason
            if time.monotonic() - started > settings.max_call_seconds:
                return "call_limit"

    tasks = [asyncio.create_task(x) for x in (from_browser(), from_model(), watchdog())]
    reason = "ended"
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        task = next(iter(done))
        try:
            reason = task.result()
        except Exception as e:
            log.warning("voice call stopped: %s", type(e).__name__)
            reason = "connection_lost"
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if resume and resume.get("save"):
            # Keep the live session's handle a few minutes: if the browser lost the connection, it
            # reconnects and the conversation continues (nothing is booked without a new read-back).
            resume["save"](live_handle(live) if reason in ("hangup", "connection_lost") else None,
                           record.call_id if record else None)
        if record:
            cs = getattr(toolset, "client_stats", {}) or {}
            await record.end(reason, {"avg_level_db": cs.get("avg_level_db"), "min_level_db": cs.get("min_level_db"),
                                      "noise_db": cs.get("noise_db"), "noisy_mode": bool(noisy),
                                      "asked_again": getattr(toolset, "asked_again", None),
                                      "interruptions": getattr(toolset, "interruptions", None)})
        await live.close()
    if reason in ERRORS and reason != "signed_out":
        try:
            await fail(reason)
        except Exception:
            pass
    try:
        await send_json({"type": "ended", "reason": reason})
    except Exception:
        pass
    closed = True
    return reason


def live_handle(live):
    return getattr(live, "handle", None)


def origin_allowed(ws, allowed_origins):
    """Allowed: a configured origin, or the same origin as the page (e.g. on Cloud Run)."""
    origin = (ws.headers.get("origin") or "").rstrip("/")
    if not origin:
        return False
    if origin in allowed_origins:
        return True
    host = ws.headers.get("host") or ""
    return origin in (f"https://{host}", f"http://{host}") and host != ""
