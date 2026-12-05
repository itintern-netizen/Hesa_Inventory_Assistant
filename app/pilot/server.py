"""Standalone pilot server: only the /pilot surfaces and the SQLite pilot DB (no MS SQL needed),
so it can run on Cloud Run.

  .venv/bin/python app/pilot/server.py           # http://127.0.0.1:8080/pilot

On Cloud Run (K_SERVICE is set) it listens on 0.0.0.0:$PORT. Set GEMINI_API_KEY (as a secret),
LIVE_MODEL, LOGIC_MODEL, EMBED_MODEL as environment variables. Keep one instance for the demo
(live updates are in-process).
"""
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # app/

import config  # noqa: E402
import gemini  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402

from pilot import db  # noqa: E402
from pilot.routes import router  # noqa: E402

HEADERS = {"Content-Security-Policy": "default-src 'self'; style-src 'self'; script-src 'self'; "
                                      "connect-src 'self'; frame-ancestors 'none'",
           "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}


def create_app():
    # No tracing or metrics export (FastAPI's OpenTelemetry hook also fails with the installed
    # opentelemetry-api; app/main.py turns it off the same way).
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
                  telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False})

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    @app.get("/")
    def root():
        return RedirectResponse("/pilot")

    app.include_router(router)
    db.connect().close()                  # create and seed the demo DB on first start
    if not gemini.key_set():
        logging.getLogger("uvicorn.error").warning("%s: the pilot starts; voice and chat are off until it is set.",
                                                   gemini.KEY_MISSING_TEXT)
    return app


if __name__ == "__main__":
    import uvicorn
    cloud = bool(os.environ.get("K_SERVICE"))
    host = "0.0.0.0" if cloud else config.HOST
    port = int(os.environ.get("PORT") or os.environ.get("PILOT_PORT") or 8080)
    uvicorn.run(create_app(), host=host, port=port, log_level="info")
