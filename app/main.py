"""Local chat app: FastAPI, one page, 127.0.0.1 only.

  .venv/bin/python app/main.py
"""
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

import config
from agents.product_resolver import ProductResolver, pack_label
from models import make_chat_model
from repo import Repo
from service import ChatService

STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "wh_session"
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


def create_app(service=None):
    if service is None:
        repo = Repo()
        service = ChatService(repo, ProductResolver(repo, make_chat_model(json_output=True)))
    svc = service
    sessions = {}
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

    @app.get("/")
    def page():
        return FileResponse(STATIC / "index.html")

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
        return {"reply": r.text, "choices": r.choices, "resolved": resolved,
                "seconds": round(time.perf_counter() - t0, 2)}

    return app


if __name__ == "__main__":
    import uvicorn
    settings = config.load()
    uvicorn.run(create_app(), host=config.HOST, port=settings.port, log_level="info")
