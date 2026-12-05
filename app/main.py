"""Local chat app: FastAPI, one page, 127.0.0.1 only.

  .venv/bin/python app/main.py
"""
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

import config
from agents.product_resolver import ProductResolver, pack_label
from agents.planning import Planning
from agents.supervisor import Supervisor
from invoice import render as render_invoice
from models import make_chat_model
from repo import Repo
from service import ChatService

STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "wh_session"
MGR_COOKIE = "wh_manager"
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
    managers = {}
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

    @app.get("/")
    def page():
        return FileResponse(STATIC / "index.html")

    @app.get("/planning")
    def planning_page():
        return FileResponse(STATIC / "planning.html")

    @app.get("/planning.js")
    def planning_script():
        return FileResponse(STATIC / "planning.js", media_type="text/javascript")

    @app.get("/api/planning")
    def planning(request: Request):
        """Aged stock and likely shortages, warehouse-wise. For signed-in officers and managers.
        Suggestions only; nothing is saved or moved."""
        viewer = current(request) or current_manager(request)
        if not viewer:
            return JSONResponse({"message": "Please sign in on the chat or approval page first."}, status_code=401)
        report = Planning(svc.repo).run()
        report["you"] = {"name": viewer.name, "warehouse": viewer.home_warehouse}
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
        return {"signed_in": True, "name": s.name, "home": s.home_warehouse}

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

    @app.post("/api/chat")
    def chat(body: ChatIn, request: Request):
        s = current(request)
        if not s:
            return JSONResponse({"reply": "Please sign in again.", "choices": []}, status_code=401)
        t0 = time.perf_counter()
        r = svc.handle(s, body.message)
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
                "seconds": round(time.perf_counter() - t0, 2)}

    return app


if __name__ == "__main__":
    import uvicorn
    settings = config.load()
    uvicorn.run(create_app(), host=config.HOST, port=settings.port, log_level="info")
