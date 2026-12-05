"""The real-time voice call: one WebSocket per call, browser <-> FastAPI <-> live model.
Used by the field officer screen (voice_tools.OfficerToolset).

Browser -> server
  binary frames   16 kHz 16-bit mono PCM from the mic
  {"type": "mute"} / {"type": "unmute"}
  {"type": "card_result", "text": str}   the caller used the screen; the app's reply text
  {"type": "end"}
Server -> browser
  binary frames   24 kHz 16-bit mono PCM to play at once
  {"type": "ready", "max_seconds"}
  {"type": "transcript", "role": "officer" | "agent", "text"}     partial text, appended in order
  {"type": "interrupted"}       the caller spoke over the agent: stop and clear playback now
  {"type": "turn_complete"}
  tool events sent by the toolset (e.g. {"type": "reply", ...} or {"type": "pilot", ...})
  {"type": "status", "text"}    e.g. reconnecting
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


async def run_call(ws, *, settings, toolset, alive=None):
    """alive() -> None while the caller may continue, or an ERRORS code to end the call."""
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
        live = open_live(settings, toolset.system_instruction, toolset.tools)
        await live.connect()
    except LiveUnavailable:
        await fail("no_key")
        return "no_key"
    except Exception as e:
        log.warning("live connect failed: %s", type(e).__name__)
        await fail("provider_unavailable")
        return "provider_unavailable"

    started = time.monotonic()
    state = {"muted": False}
    await send_json({"type": "ready", "max_seconds": settings.max_call_seconds})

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
            elif kind == "card_result":
                text = " ".join(str(data.get("text") or "").split())[:600]
                note = toolset.screen_note(text) if text else None
                if note:
                    await live.send_text(note)

    async def from_model():
        async for ev in live.events():
            t = ev["type"]
            if t == "audio":
                await send_bytes(ev["data"])
            elif t == "input_text":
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
            elif t == "reconnecting":
                await send_json({"type": "status", "text": "Reconnecting…"})
            elif t == "reconnected":
                await send_json({"type": "status", "text": ""})
            elif t == "tool_calls":
                results = []
                for c in ev["calls"]:
                    try:
                        response = await toolset.call(c["name"], c["args"], send_json)
                    except EndCall as e:
                        return e.reason
                    except Exception as e:
                        log.warning("voice tool %s failed: %s", c["name"], type(e).__name__)
                        response = {"error": "The app could not do that just now. Ask the caller to try again."}
                    results.append({"id": c["id"], "name": c["name"], "response": response})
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


def origin_allowed(ws, allowed_origins):
    """Allowed: a configured origin, or the same origin as the page (e.g. on Cloud Run)."""
    origin = (ws.headers.get("origin") or "").rstrip("/")
    if not origin:
        return False
    if origin in allowed_origins:
        return True
    host = ws.headers.get("host") or ""
    return origin in (f"https://{host}", f"http://{host}") and host != ""
