"""FastAPI application: /api/* endpoints (docs/API.md) + built React UI with SPA fallback."""
from __future__ import annotations

import logging
import os
import sqlite3
import traceback
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from analyser.core.case import TOOL_NAME, TOOL_VERSION

from .routes import analytics, cases, items, output, review, search, system
from .state import State, recover_jobs

log = logging.getLogger("analyser.api")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

PLACEHOLDER = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Case Analyser</title>
<style>body{font-family:Segoe UI,Roboto,Arial,sans-serif;background:#0f172a;color:#e2e8f0;display:flex;
align-items:center;justify-content:center;height:100vh;margin:0}div{max-width:560px}code{background:#1e293b;
padding:2px 6px;border-radius:4px}a{color:#93c5fd}</style></head><body><div><h1>Case Analyser</h1>
<p><b>UI not built</b> — run <code>npm install &amp;&amp; npm run build</code> in <code>web/</code>
(output goes to <code>analyser/api/static/</code>), then reload.</p>
<p>The API is running: <a href="/api/health">/api/health</a> · <a href="/docs">interactive API docs</a></p>
</div></body></html>"""


def _err(status: int, detail, headers=None) -> JSONResponse:
    if not isinstance(detail, str):
        detail = str(detail)
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


def create_app(workspace: str) -> FastAPI:
    st = State(workspace)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            n = recover_jobs(st.workspace)
            if n:
                log.warning("Marked %d interrupted job(s) as failed", n)
        except Exception:  # noqa: BLE001 - recovery must never block startup
            log.exception("Job recovery failed")
        yield
        st.audit_flush(timeout=3)
        st.close()

    app = FastAPI(title=TOOL_NAME, version=TOOL_VERSION, docs_url="/docs", redoc_url=None,
                  openapi_url="/api/openapi.json", lifespan=lifespan)
    app.state.ca = st

    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                       allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
                       expose_headers=["Content-Range", "Content-Length", "Content-Disposition", "Accept-Ranges"])
    app.add_middleware(GZipMiddleware, minimum_size=2048)

    @app.exception_handler(StarletteHTTPException)
    async def http_exc(request: Request, exc: StarletteHTTPException):
        return _err(exc.status_code, exc.detail, getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def validation_exc(request: Request, exc: RequestValidationError):
        parts = []
        for e in exc.errors():
            loc = ".".join(str(x) for x in e.get("loc", []) if x not in ("body", "query", "path"))
            parts.append(f"{loc}: {e.get('msg')}" if loc else str(e.get("msg")))
        return _err(422, "Invalid request — " + "; ".join(parts))

    @app.exception_handler(sqlite3.OperationalError)
    async def db_exc(request: Request, exc: sqlite3.OperationalError):
        msg = str(exc)
        if "locked" in msg or "busy" in msg:
            return _err(503, "Case database is busy (ingest running?) — please retry")
        log.error("Database error on %s: %s", request.url.path, traceback.format_exc())
        return _err(500, f"Database error: {msg}")

    @app.exception_handler(Exception)
    async def any_exc(request: Request, exc: Exception):
        log.error("Unhandled error on %s: %s", request.url.path, traceback.format_exc())
        return _err(500, f"Internal error: {type(exc).__name__}: {exc}")

    @app.get("/api/health")
    def health():
        return {"ok": True, "tool": TOOL_NAME, "version": TOOL_VERSION, "workspace": app.state.ca.workspace,
                "ui_built": os.path.isfile(os.path.join(STATIC_DIR, "index.html"))}

    for mod in (cases, search, items, analytics, review, output, system):
        app.include_router(mod.router, prefix="/api")

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], include_in_schema=False)
    def api_404(rest: str):
        raise HTTPException(404, f"Unknown API endpoint: /api/{rest}")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        index = os.path.join(STATIC_DIR, "index.html")
        if not os.path.isfile(index):
            return HTMLResponse(PLACEHOLDER)
        if path:
            target = os.path.abspath(os.path.join(STATIC_DIR, *path.split("/")))
            if target.startswith(STATIC_DIR + os.sep) and os.path.isfile(target):
                headers = {"Cache-Control": "public, max-age=31536000, immutable"} if path.startswith("assets/") \
                    else {"Cache-Control": "no-cache"}
                return FileResponse(target, headers=headers)
            if path.startswith("assets/"):
                raise HTTPException(404, "Not found")
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


def serve(workspace: str, host: str = "127.0.0.1", port: int = 8765):
    import uvicorn
    app = create_app(workspace)
    url_host = "localhost" if host in ("127.0.0.1", "0.0.0.0", "::") else host
    print(f"{TOOL_NAME} {TOOL_VERSION} — workspace: {os.path.abspath(workspace)}")
    print(f"Open http://{url_host}:{port}/  (API: http://{url_host}:{port}/api, docs: /docs)")
    uvicorn.run(app, host=host, port=port, log_level="warning", timeout_keep_alive=30)
