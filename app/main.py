"""Local chat app: FastAPI, one page, 127.0.0.1 only.

  .venv/bin/python app/main.py
"""
import asyncio
import dataclasses
import datetime as dt
from typing import Literal
from contextlib import asynccontextmanager
import secrets
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Query, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

import cards
import config
from agents.product_resolver import ProductResolver, pack_label
from stock_area import AreaStock
from agents.planning import Planning
from agents.supervisor import Supervisor
from invoice import render as render_invoice
from models import make_chat_model
from repo import Repo
from service import ChatService
from transfer_job import HoldReleaseJob, TransferJob
import gemini
from voice_call import origin_allowed, run_call
from voice_record import CallRecord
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


class CallReviewIn(BaseModel):
    result: Literal["correct", "wrong_product", "wrong_quantity", "not_understood"] | None = None
    noise: Literal["quiet", "noisy"] | None = None


class LoginIn(BaseModel):
    phone: str = Field(max_length=20)
    password: str | None = Field(default=None, max_length=128)
    pin: str | None = Field(default=None, max_length=128)   # old name, still accepted

    @property
    def secret(self):
        return self.password if self.password is not None else (self.pin or "")


class ChatIn(BaseModel):
    message: str = Field(max_length=500)


class DecideIn(BaseModel):
    order_id: int
    decision: str = Field(pattern="^(approved|rejected)$")
    reason: str | None = Field(default=None, max_length=300)


class OrderIn(BaseModel):
    order_id: int


class TransferDecideIn(BaseModel):
    action: str = Field(pattern="^(approve|reject|cancel)$")
    qty: int | None = Field(default=None, ge=1, le=1_000_000)
    reason: str | None = Field(default=None, max_length=200)


class TransferReceiveIn(BaseModel):
    qty: int = Field(ge=0, le=1_000_000)


def create_app(service=None):
    if service is None:
        repo = Repo()
        model = make_chat_model(json_output=True)
        service = ChatService(repo, Supervisor(repo, model, ProductResolver(repo, model, area=AreaStock(repo))))
    svc = service
    sessions = {}
    turn_locks = {}          # one chat turn at a time per chat (typing, card taps and voice tools)
    voice_settings = config.voice()
    managers = {}
    head_offices = {}
    voice_resume = {}        # chat session token -> (live session handle, saved at): reconnect after a drop
    # Local-only app: no tracing, metrics or log export. (FastAPI's built-in OpenTelemetry hook also
    # fails with the installed opentelemetry-api, so it stays off.)
    # Background stock-transfer check (plain SQL, every transfer_check_minutes), started with the server.
    transfer_job = TransferJob(getattr(svc, "repo", None))
    hold_job = HoldReleaseJob(getattr(svc, "repo", None))

    @asynccontextmanager
    async def lifespan(_app):
        transfer_job.start()
        hold_job.start()
        yield
        transfer_job.stop()
        hold_job.stop()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan,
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

    # ---- manager approval page (sign-in with phone + password; TEST manager logins)

    @app.get("/api/manager/me")
    def manager_me(request: Request):
        s = current_manager(request)
        return {"signed_in": bool(s), **({"name": s.name, "warehouse": s.home_warehouse} if s else {})}

    @app.post("/api/manager/login")
    def manager_login(body: LoginIn):
        s, message = svc.sign_in_manager(body.phone, body.secret)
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

    # ---- stock transfers: a manager sees only their own warehouse's (from the session)

    @app.get("/api/manager/transfers")
    def manager_transfers(request: Request):
        s = current_manager(request)
        if not s:
            return JSONResponse({"message": "Please sign in."}, status_code=401)
        return {"transfers": cards.to_json(svc.manager_transfers(s.user_id))}

    @app.post("/api/manager/transfers/{transfer_id}/dispatch")
    def manager_transfer_dispatch(transfer_id: int, request: Request):
        return manager_action(request, svc.transfer_dispatch, transfer_id)

    @app.post("/api/manager/transfers/{transfer_id}/receive")
    def manager_transfer_receive(transfer_id: int, body: TransferReceiveIn, request: Request):
        return manager_action(request, svc.transfer_receive, transfer_id, body.qty)

    # ---- head office (web app /head-office): JSON only, read only, head office session only

    @app.get("/api/head-office/me")
    def head_office_me(request: Request):
        s = current_head_office(request)
        return {"signed_in": bool(s), **({"name": s.name} if s else {})}

    @app.post("/api/head-office/login")
    def head_office_login(body: LoginIn):
        s, message = svc.sign_in_head_office(body.phone, body.secret)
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

    # ---- head office: stock transfers (suggestions from real unmet demand; approve / reject / cancel)

    @app.get("/api/head-office/transfers")
    def head_office_transfers(request: Request, warehouse_id: int | None = None):
        s = current_head_office(request)
        if not s:
            return JSONResponse({"message": "Please sign in."}, status_code=401)
        out = svc.head_office_transfers(s.user_id, warehouse_id)
        if transfer_job.enabled():
            out["settings"]["job"] = "on"
        return cards.to_json(out)

    def head_office_action(request, fn, *args):
        s = current_head_office(request)
        if not s:
            return JSONResponse({"ok": False, "message": "Please sign in."}, status_code=401)
        ok, message = fn(s.user_id, *args)
        return JSONResponse({"ok": ok, "message": message}, status_code=200 if ok else 409)

    @app.post("/api/head-office/transfers/{transfer_id}/decide")
    def head_office_transfer_decide(transfer_id: int, body: TransferDecideIn, request: Request):
        return head_office_action(request, svc.transfer_decide, transfer_id, body.action, body.qty, body.reason)

    @app.post("/api/head-office/transfers/check")
    def head_office_transfer_check(request: Request):
        return head_office_action(request, svc.transfer_check_now)

    # ---- head office: pilot (migration 022). Real records only; the procedures check the role.

    def pilot_range(date_from, date_to):
        today = (dt.datetime.utcnow() + dt.timedelta(minutes=330)).date()
        try:
            f = dt.date.fromisoformat(date_from) if date_from else today - dt.timedelta(days=6)
            t = dt.date.fromisoformat(date_to) if date_to else today
        except ValueError:
            return None
        return f, t

    @app.get("/api/head-office/pilot")
    def head_office_pilot(request: Request, date_from: str | None = Query(None, alias="from"),
                          date_to: str | None = Query(None, alias="to")):
        s = current_head_office(request)
        if not s:
            return JSONResponse({"message": "Please sign in."}, status_code=401)
        rng = pilot_range(date_from, date_to)
        if not rng:
            return JSONResponse({"message": "Dates must look like 2026-12-01."}, status_code=400)
        ok, out = svc.pilot_report(s.user_id, *rng)
        if not ok:
            return JSONResponse({"message": out}, status_code=400)
        return cards.to_json(out)

    @app.get("/api/head-office/pilot.csv")
    def head_office_pilot_csv(request: Request, date_from: str | None = Query(None, alias="from"),
                              date_to: str | None = Query(None, alias="to")):
        s = current_head_office(request)
        if not s:
            return JSONResponse({"message": "Please sign in."}, status_code=401)
        rng = pilot_range(date_from, date_to)
        if not rng:
            return JSONResponse({"message": "Dates must look like 2026-12-01."}, status_code=400)
        ok, out = svc.pilot_report(s.user_id, *rng)
        if not ok:
            return JSONResponse({"message": out}, status_code=400)
        name = f"pilot_{rng[0]}_{rng[1]}.csv"
        return Response(svc.pilot_csv(out), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    @app.post("/api/head-office/calls/{call_id}/review")
    def head_office_call_review(call_id: int, body: CallReviewIn, request: Request):
        return head_office_action(request, svc.call_review, call_id, body.result, body.noise)

    @app.get("/api/head-office/orders/{order_id}/parts")
    def head_office_order_parts(order_id: int, request: Request):
        s = current_head_office(request)
        if not s:
            return JSONResponse({"message": "Please sign in."}, status_code=401)
        return {"parts": cards.to_json(svc.head_office_order_parts(s.user_id, order_id))}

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
        s, message = svc.sign_in(body.phone, body.secret)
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
        vs = voice_settings
        return {"available": vs.available,
                # Browser audio processing and noisy-place settings (app/config.py); numbers only.
                "audio": {"hpf_hz": vs.hpf_hz, "alc_target_db": vs.alc_target_db, "alc_max_gain_db": vs.alc_max_gain_db,
                          "noise_cal_ms": vs.noise_cal_ms, "noisy_auto_db": vs.noisy_auto_db,
                          "barge_db": vs.barge_db, "barge_ms": vs.barge_ms, "capture_ms": vs.capture_ms},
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

        def run_turn(s, check, route_hint=None):
            """One chat turn under the chat's lock. check(s) -> message, or None to refuse."""
            with turn_lock(s):
                message = check(s)
                if message is None:
                    return None, None
                return message, svc.handle(s, message, route_hint=route_hint)

        # Call language from the selector beside Start call: auto (default) or en / hi / te / gu.
        language = (ws.query_params.get("lang") or "auto").strip().lower()
        toolset = OfficerToolset(svc, get_session, run_turn, lambda r: chat_payload(r, time.perf_counter()),
                                 language=language)
        # Noisy place: chosen before the call, or switched on by the noise measured before connecting.
        noisy = ws.query_params.get("noisy") == "1"
        try:
            nd = float(ws.query_params.get("noise") or "")
            if -120 <= nd <= 6:
                toolset.client_stats["noise_db"] = round(nd, 1)
        except ValueError:
            pass
        sess0 = get_session()
        if sess0 and voice_settings.vocab_words:      # brand/product words of this officer's area (cached)
            await asyncio.to_thread(toolset.build_vocab, svc.repo, svc.supervisor.resolver.area,
                                    sess0.home_warehouse_id, voice_settings.vocab_words)
        call_settings = voice_settings
        if toolset.language == "auto" and voice_settings.language_code:
            # Auto: the officer's language is detected per sentence (and may switch), so no single language
            # code is sent even if LIVE_LANGUAGE_CODE is set in .env (it applies when a language is chosen).
            call_settings = dataclasses.replace(voice_settings, language_code=None)
        elif voice_settings.language_code and toolset.language in LANGUAGE_CODES:
            # LIVE_LANGUAGE_CODE is set in .env: send the chosen language's code instead, so they agree.
            call_settings = dataclasses.replace(voice_settings, language_code=LANGUAGE_CODES[toolset.language])
        # Reconnect after a dropped connection (?resume=1): continue the live session if it ended moments
        # ago. The booking gate is new, so nothing is booked without a fresh read-back and a clear yes; a
        # repeated yes for a booked quote returns the same order (request key), never a second one.
        saved = voice_resume.pop(token, None)
        handle = call_id = None
        if ws.query_params.get("resume") == "1" and saved and time.time() - saved[1] < voice_settings.resume_seconds:
            handle, call_id = saved[0], saved[2]

        def save_handle(h, cid=None):
            if h and voice_settings.resume_seconds:
                voice_resume[token] = (h, time.time(), cid)

        # Pilot record of this call (migration 022): times, products, orders, how it ended. Never audio.
        sess = get_session()
        record = CallRecord(svc.repo, sess.user_id, toolset.language) if sess and svc.repo else None
        toolset.record = record
        reason = await run_call(ws, settings=call_settings, toolset=toolset,
                                alive=lambda: None if get_session() else "session_timeout",
                                resume={"handle": handle, "save": save_handle, "call_id": call_id},
                                record=record, noisy=noisy)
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
