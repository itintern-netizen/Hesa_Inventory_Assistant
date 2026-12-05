"""Pilot HTTP and WebSocket routes, mounted under /pilot in the main app (app/main.py) and in the
standalone pilot server (app/pilot/server.py, for Cloud Run).

  /pilot              caller surface: live voice call (LIVE_MODEL) + typed fallback (LOGIC_MODEL)
  /pilot/dashboard    warehouse surface: stock in all 3 warehouses and orders, updated live
  /pilot/api/status   which models are set and whether the Gemini key is set
  /pilot/api/snapshot, /pilot/api/events (server-sent events), /pilot/api/chat, /pilot/ws

DEMO: there is no sign-in on the pilot. Do not expose it publicly with a real key without
access control (e.g. Cloud Run with --no-allow-unauthenticated).
"""
import asyncio
import json
import secrets
import threading
from collections import OrderedDict
from pathlib import Path

from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

import config
import gemini
from pilot import embeddings, inventory
from pilot.agent import PilotVoiceToolset, TextAgent
from pilot.broadcast import hub
from pilot.conversation import Conversation
from voice_call import origin_allowed, run_call

STATIC = Path(__file__).resolve().parent / "static"
FILES = {"call.js": "text/javascript", "dashboard.js": "text/javascript", "pilot.css": "text/css",
         "pcm-capture.js": "text/javascript", "common.js": "text/javascript"}
HOMES = ("SEC", "HYN", "GCH")

router = APIRouter()
_chats = OrderedDict()            # chat id -> TextAgent (in memory, newest last)
_chats_lock = threading.Lock()


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    chat_id: str | None = Field(default=None, max_length=40)
    home: str = Field(default="SEC", pattern="^(SEC|HYN|GCH)$")


@router.get("/pilot")
def call_page():
    return FileResponse(STATIC / "call.html")


@router.get("/pilot/dashboard")
def dashboard_page():
    return FileResponse(STATIC / "dashboard.html")


@router.get("/pilot/static/{name}")
def static_file(name: str):
    if name not in FILES:
        return JSONResponse({"message": "Not found"}, status_code=404)
    return FileResponse(STATIC / name, media_type=FILES[name])


@router.get("/pilot/api/status")
def status():
    return {**gemini.status(), "embeddings_cached": embeddings.cached_count(),
            "data_label": inventory.snapshot()["label"]}


@router.get("/pilot/api/snapshot")
def snapshot():
    return inventory.snapshot()


@router.get("/pilot/api/events")
async def events(request: Request):
    sub = hub.subscribe()

    async def stream():
        try:
            yield "event: hello\ndata: {}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(sub[1].get(), timeout=15)
                    yield f"data: {json.dumps(ev, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            hub.unsubscribe(sub)

    return StreamingResponse(stream(), media_type="text/event-stream")


@router.post("/pilot/api/chat")
def chat(body: ChatIn):
    if not gemini.key_set():
        return JSONResponse({"reply": gemini.KEY_MISSING_TEXT + ". Add GEMINI_API_KEY to .env and restart.",
                             "key_missing": True, "events": []}, status_code=503)
    with _chats_lock:
        agent = _chats.get(body.chat_id) if body.chat_id else None
        if agent is None or agent.conversation.home != body.home:
            agent = TextAgent(Conversation(body.home, "text"))
            chat_id = secrets.token_urlsafe(12)
            _chats[chat_id] = agent
            while len(_chats) > 200:
                _chats.popitem(last=False)
        else:
            chat_id = body.chat_id
    try:
        out = agent.turn(body.message.strip())
    except Exception as e:
        return JSONResponse({"reply": "Sorry, the assistant could not be reached. Please try again.",
                             "error": type(e).__name__, "events": [], "chat_id": chat_id}, status_code=502)
    return {"chat_id": chat_id, **json.loads(json.dumps(out, default=str))}


@router.websocket("/pilot/ws")
async def voice(ws: WebSocket):
    settings = config.voice()
    if not origin_allowed(ws, settings.allowed_origins):
        await ws.close(code=4403)
        return
    home = ws.query_params.get("home", "SEC").upper()
    if home not in HOMES:
        home = "SEC"
    await ws.accept()
    conv = Conversation(home, "voice")
    reason = await run_call(ws, settings=settings, toolset=PilotVoiceToolset(conv))
    try:
        await ws.close(code=1000 if reason in ("ended", "hangup") else 4000)
    except Exception:
        pass
