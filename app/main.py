"""Local chat app: FastAPI, one page, 127.0.0.1 only.

  .venv/bin/python app/main.py
"""
import dataclasses
import secrets
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

import cards
import config
from agents.product_resolver import ProductResolver, pack_label
from agents.planning import Planning
from agents.supervisor import Supervisor
from invoice import render as render_invoice
from models import make_chat_model
from repo import Repo
from service import ChatService
import gemini
from voice_call import origin_allowed, run_call
import voice_tools
from voice_tools import LANGUAGE_CODES, OfficerToolset

STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "wh_session"
MGR_COOKIE = "wh_manager"
HO_COOKIE = "wh_head_office"
SESSION_SECONDS = 8 * 3600
HEADERS = {"Content-Security-Policy": "default-src 'self'; style-src 'self'; script-src 'self'; "
                                      "connect-src 'self'; frame-ancestors 'none'",
           "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
           "Cache-Control": "no-store"}


class LoginIn(BaseModel):
    phone: str = Field(max_length=20)
    pin: str = Field(max_length=8)


class ChatIn(BaseModel):
    message: str = Field(max_length=500)


class DecideIn(BaseModel):
    order_id: int
    decision: str = Field(pattern="^(approved|rejected)$")
    reason: str | None = Field(default=None, max_length=300)


class OrderIn(BaseModel):
    order_id: int


def create_app(service=None):
    if service is None:
        repo = Repo()
        model = make_chat_model(json_output=True)
        service = ChatService(repo, Supervisor(repo, model, ProductResolver(repo, model)))
    svc = service
    sessions = {}
    turn_locks = {}          # one chat turn at a time per chat (typing, card taps and voice tools)
    voice_settings = config.voice()
    managers = {}
    head_offices = {}
    # Local-only app: no tracing, metrics or log export. (FastAPI's built-in OpenTelemetry hook also
    # fails with the installed opentelemetry-api, so it stays off.)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
                  telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False})

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    def current(request):
        token = request.cookies.get(COOKIE)
        s = sessions.get(token) if token else None
        if s and time.time() - s.last_seen > SESSION_SECONDS:
            sessions.pop(token, None)
            return None
        return s

    def current_manager(request):
        token = request.cookies.get(MGR_COOKIE)
        s = managers.get(token) if token else None
        if s and time.time() - s.last_seen > SESSION_SECONDS:
            managers.pop(token, None)
            return None
        if s:
            s.last_seen = time.time()
        return s

    def current_head_office(request):
        token = request.cookies.get(HO_COOKIE)
        s = head_offices.get(token) if token else None
        if s and time.time() - s.last_seen > SESSION_SECONDS:
            head_offices.pop(token, None)
            return None
        if s:
            s.last_seen = time.time()
        return s

    @app.get("/")
    def page():
        return FileResponse(STATIC / "index.html")

    def planning_viewer(request):
        """Who may read planning data, from the session only: head office sees every warehouse,
        a manager only their own warehouse, field officers nothing. -> (session, warehouse_id, status)."""
        ho = current_head_office(request)
        if ho:
            return ho, None, 200
        m = current_manager(request)
        if m:
            return m, m.home_warehouse_id, 200
        return None, None, 403 if current(request) else 401

    PLANNING_DENIED = {401: "Please sign in on the approval page (/manager) first.",
                       403: "Planning is for head office and warehouse managers only."}

    @app.get("/planning")
    def planning_page(request: Request):
        viewer, _, status = planning_viewer(request)
        if not viewer:
            return HTMLResponse(f"<!DOCTYPE html><title>Planning</title><p>{PLANNING_DENIED[status]}</p>"
                                '<p><a href="/manager">Manager sign-in</a></p>', status_code=status)
        return FileResponse(STATIC / "planning.html")

    @app.get("/planning.js")
    def planning_script():
        return FileResponse(STATIC / "planning.js", media_type="text/javascript")

    @app.get("/api/planning")
    def planning(request: Request):
        """Aged stock and likely shortages, warehouse-wise. Head office: all warehouses; a manager:
        only their own warehouse (from the session); field officers: refused. Suggestions only."""
        viewer, warehouse_id, status = planning_viewer(request)
        if not viewer:
            return JSONResponse({"message": PLANNING_DENIED[status]}, status_code=status)
        report = Planning(svc.repo).run(warehouse_id)
        if warehouse_id is not None:
            # Only this warehouse's own rows (sources suggested for its shortages stay, by name).
            report["warehouses"] = [w for w in report["warehouses"] if w["warehouse_id"] == warehouse_id]
            report["names"] = {warehouse_id: report["names"].get(warehouse_id)}
        report["you"] = {"name": viewer.name, "warehouse": viewer.home_warehouse or "All warehouses"}
        return report

    @app.get("/manager")
    def manager_page():
        return FileResponse(STATIC / "manager.html")

    @app.get("/manager.js")
    def manager_script():
        return FileResponse(STATIC / "manager.js", media_type="text/javascript")

    # ---- manager approval page (sign-in with phone + PIN; TEST manager logins)

    @app.get("/api/manager/me")
    def manager_me(request: Request):
        s = current_manager(request)
        return {"signed_in": bool(s), **({"name": s.name, "warehouse": s.home_warehouse} if s else {})}

    @app.post("/api/manager/login")
    def manager_login(body: LoginIn):
        s, message = svc.sign_in_manager(body.phone, body.pin)
        if not s:
            return JSONResponse({"ok": False, "message": message}, status_code=401)
        token = secrets.token_urlsafe(32)
        managers[token] = s
        response = JSONResponse({"ok": True, "name": s.name, "warehouse": s.home_warehouse})
        response.set_cookie(MGR_COOKIE, token, httponly=True, samesite="strict", max_age=SESSION_SECONDS)
        return response

    @app.post("/api/manager/logout")
    def manager_logout(request: Request):
        managers.pop(request.cookies.get(MGR_COOKIE), None)
        response = JSONResponse({"ok": True})
        response.delete_cookie(MGR_COOKIE)
        return response

    @app.get("/api/manager/orders")
    def manager_orders(request: Request):
        s = current_manager(request)
        if not s:
            return JSONResponse({"message": "Please sign in."}, status_code=401)
        return {"orders": svc.manager_orders(s.user_id)}

    def manager_action(request, fn, *args):
        s = current_manager(request)
        if not s:
            return JSONResponse({"ok": False, "message": "Please sign in."}, status_code=401)
        ok, message = fn(s.user_id, *args)
        return JSONResponse({"ok": ok, "message": message}, status_code=200 if ok else 409)

    @app.post("/api/manager/decide")
    def manager_decide(body: DecideIn, request: Request):
        return manager_action(request, svc.decide, body.order_id, body.decision, body.reason)

    @app.post("/api/manager/dispatch")
    def manager_dispatch(body: OrderIn, request: Request):
        return manager_action(request, svc.dispatch, body.order_id)

    @app.post("/api/manager/deliver")
    def manager_deliver(body: OrderIn, request: Request):
        return manager_action(request, svc.deliver, body.order_id)

    # ---- head office (web app /head-office): JSON only, read only, head office session only

    @app.get("/api/head-office/me")
    def head_office_me(request: Request):
        s = current_head_office(request)
        return {"signed_in": bool(s), **({"name": s.name} if s else {})}

    @app.post("/api/head-office/login")
    def head_office_login(body: LoginIn):
        s, message = svc.sign_in_head_office(body.phone, body.pin)
        if not s:
            return JSONResponse({"ok": False, "message": message}, status_code=401)
        token = secrets.token_urlsafe(32)
        head_offices[token] = s
        response = JSONResponse({"ok": True, "name": s.name})
        response.set_cookie(HO_COOKIE, token, httponly=True, samesite="strict", max_age=SESSION_SECONDS)
        return response

    @app.post("/api/head-office/logout")
    def head_office_logout(request: Request):
        head_offices.pop(request.cookies.get(HO_COOKIE), None)
        response = JSONResponse({"ok": True})
        response.delete_cookie(HO_COOKIE)
        return response

    @app.get("/api/head-office/overview")
    def head_office_overview(request: Request, warehouse_id: int | None = None):
        s = current_head_office(request)
        if not s:
            return JSONResponse({"message": "Please sign in."}, status_code=401)
        out = svc.head_office_overview(s.user_id, warehouse_id)
        if out is None:
            return JSONResponse({"message": "Not a Gujarat or Madhya Pradesh warehouse."}, status_code=400)
        return cards.to_json(out)

    @app.get("/api/head-office/orders")
    def head_office_orders(request: Request, warehouse_id: int | None = None):
        s = current_head_office(request)
        if not s:
            return JSONResponse({"message": "Please sign in."}, status_code=401)
        return {"orders": cards.to_json(svc.head_office_orders(s.user_id, warehouse_id))}

    # ---- proforma invoice: the ordering officer, or a manager of a supplying warehouse

    @app.get("/invoice/{order_id}")
    def invoice(order_id: int, request: Request):
        viewer = current(request) or current_manager(request)
        if not viewer:
            return HTMLResponse("<p>Please sign in first.</p>", status_code=401)
        h, parts = svc.repo.order_get(order_id, viewer.user_id)
        if not h:
            return HTMLResponse("<p>No such order for you.</p>", status_code=404)
        return HTMLResponse(render_invoice(h, parts))

    @app.get("/app.js")
    def script():
        return FileResponse(STATIC / "app.js", media_type="text/javascript")

    @app.get("/app.css")
    def style():
        return FileResponse(STATIC / "app.css", media_type="text/css")

    @app.get("/api/me")
    def me(request: Request):
        s = current(request)
        if not s:
            return JSONResponse({"signed_in": False})
        return {"signed_in": True, "name": s.name, "home": s.home_warehouse, "home_state": s.home_state}

    @app.post("/api/login")
    def login(body: LoginIn):
        s, message = svc.sign_in(body.phone, body.pin)
        if not s:
            return JSONResponse({"ok": False, "message": message}, status_code=401)
        token = secrets.token_urlsafe(32)
        sessions[token] = s
        response = JSONResponse({"ok": True, "message": message, "name": s.name, "home": s.home_warehouse})
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=SESSION_SECONDS)
        return response

    @app.post("/api/logout")
    def logout(request: Request):
        sessions.pop(request.cookies.get(COOKIE), None)
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE)
        return response

    def turn_lock(s):
        return turn_locks.setdefault(s.thread_id, threading.Lock())

    def chat_payload(r, t0):
        resolved = None
        if r.resolved:
            res = r.resolved
            resolved = {"product": res["product"], "sku": res["sku_code"], "qty": res["qty"],
                        "pack": pack_label(res["uom_code"], res["pcs_per_unit"])}
        runs = [{"agent": x["agent"], "step": x.get("step"), "seconds": x["seconds"], "start": x["start"],
                 "error": x.get("error")} for x in r.runs]
        links = [{"text": str(x["text"]), "href": str(x["href"])} for x in r.links
                 if str(x.get("href", "")).startswith(("/invoice/", "/planning"))]
        return {"reply": r.text, "choices": r.choices, "resolved": resolved, "runs": runs, "links": links,
                "kind": r.kind, "card": cards.to_json(r.card) if r.card else None, "notice": r.notice,
                # The words for a live call (voice_tools.speech: card fields only, no floor, no breakdown).
                "say": voice_tools.speech(r.card),
                "seconds": round(time.perf_counter() - t0, 2)}

    @app.post("/api/chat")
    def chat(body: ChatIn, request: Request):
        s = current(request)
        if not s:
            return JSONResponse({"reply": "Please sign in again.", "choices": []}, status_code=401)
        t0 = time.perf_counter()
        with turn_lock(s):
            r = svc.handle(s, body.message)
        return chat_payload(r, t0)

    # ---- real-time voice call (app/voice_call.py). Typing above stays the fallback.

    @app.get("/api/voice/status")
    def voice_status(request: Request):
        if not current(request):
            return JSONResponse({"available": False, "message": "Please sign in again."}, status_code=401)
        return {"available": voice_settings.available,
                "message": None if voice_settings.available else gemini.KEY_MISSING_TEXT + ". Voice calls are off; please type."}

    @app.websocket("/api/voice/ws")
    async def voice_ws(ws: WebSocket):
        if not origin_allowed(ws, voice_settings.allowed_origins):
            await ws.close(code=4403)            # before accept: the handshake is refused
            return
        token = ws.cookies.get(COOKIE)
        if not token or not current(ws):
            await ws.accept()
            await ws.send_json({"type": "error", "code": "signed_out", "message": "Please sign in again."})
            await ws.close(code=4401)
            return
        await ws.accept()

        def get_session():
            return current(ws) if sessions.get(token) else None

        def run_turn(s, check):
            """One chat turn under the chat's lock. check(s) -> message, or None to refuse."""
            with turn_lock(s):
                message = check(s)
                if message is None:
                    return None, None
                return message, svc.handle(s, message)

        # Call language from the selector beside Start call: auto (default) or en / hi / te / gu.
        language = (ws.query_params.get("lang") or "auto").strip().lower()
        toolset = OfficerToolset(svc, get_session, run_turn, lambda r: chat_payload(r, time.perf_counter()),
                                 language=language)
        call_settings = voice_settings
        if voice_settings.language_code and toolset.language in LANGUAGE_CODES:
            # LIVE_LANGUAGE_CODE is set in .env: send the chosen language's code instead, so they agree.
            call_settings = dataclasses.replace(voice_settings, language_code=LANGUAGE_CODES[toolset.language])
        reason = await run_call(ws, settings=call_settings, toolset=toolset,
                                alive=lambda: None if get_session() else "session_timeout")
        try:
            await ws.close(code=1000 if reason in ("ended", "hangup") else 4000)
        except Exception:
            pass

    # ---- officer orders (web app): JSON only, this officer's orders only

    @app.get("/api/orders")
    def officer_orders(request: Request):
        s = current(request)
        if not s:
            return JSONResponse({"message": "Please sign in again."}, status_code=401)
        return {"orders": cards.to_json(svc.officer_orders(s.user_id))}

    @app.get("/api/orders/{order_id}")
    def officer_order(order_id: int, request: Request):
        s = current(request)
        if not s:
            return JSONResponse({"message": "Please sign in again."}, status_code=401)
        o = svc.officer_order(s.user_id, order_id)
        if not o:
            return JSONResponse({"message": f"I can't find order #{order_id} for you."}, status_code=404)
        return {"order": cards.to_json(o)}

    @app.post("/api/orders/{order_id}/cancel")
    def officer_cancel(order_id: int, request: Request):
        s = current(request)
        if not s:
            return JSONResponse({"ok": False, "message": "Please sign in again."}, status_code=401)
        ok, message = svc.officer_cancel(s.user_id, order_id)
        return JSONResponse({"ok": ok, "message": message}, status_code=200 if ok else 409)

    # The Hyderabad pilot (app/pilot, SQLite demo data) is no longer mounted: one application, real data.
    # Its files are kept; app/pilot/server.py still runs it on its own if ever needed.

    if not gemini.key_set():
        import logging
        logging.getLogger("uvicorn.error").warning(
            "%s: the app starts; model routing falls back to the product search, and voice calls "
            "are off until GEMINI_API_KEY is set in .env.", gemini.KEY_MISSING_TEXT)
    return app


if __name__ == "__main__":
    import uvicorn
    settings = config.load()
    uvicorn.run(create_app(), host=config.HOST, port=settings.port, log_level="info")
