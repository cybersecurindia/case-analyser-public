"""FastAPI application: /api/* endpoints (docs/API.md) + built React UI with SPA fallback."""
from __future__ import annotations

import hmac
import logging
import os
import sqlite3
import traceback
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from analyser.core.case import TOOL_NAME, TOOL_VERSION

from .routes import analytics, cases, desktop_items, items, output, process, review, search, system
from .state import State, recover_jobs

log = logging.getLogger("analyser.api")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
PAGES = {"examine": "examine.html", "process": "process.html"}   # multi-page UI build (docs/DESKTOP.md)
AUTH_COOKIE = "ca_token"          # desktop mode: per-launch token cookie (name suffixed with the port)
AUTH_HEADER = "x-app-token"

DEV_INDEX = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Case Analyser</title>
<style>body{font-family:Segoe UI,Roboto,Arial,sans-serif;background:#0f172a;color:#e2e8f0;display:flex;
align-items:center;justify-content:center;height:100vh;margin:0}div{max-width:560px}a{color:#93c5fd;font-size:1.2em}
li{margin:.6em 0}small{color:#94a3b8}</style></head><body><div><h1>Case Analyser</h1>
<p><small>Development server &mdash; the desktop applications open these pages in their own window.</small></p>
<ul><li><a href="/process/">Case Processor</a> <small>create cases, add evidence, run processing</small></li>
<li><a href="/examine/">Case Examiner</a> <small>search and analyse a case</small></li></ul>
<p><small>API: <a href="/api/health">/api/health</a> &middot; <a href="/docs">interactive API docs</a></small></p>
</div></body></html>"""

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


class DesktopAuth:
    """Pure ASGI middleware (desktop mode only): /api/* requires the per-launch token, either in the HttpOnly
    cookie set by /__auth or in the X-App-Token header. `analyser serve` (no token) stays open for development."""

    def __init__(self, app, token: str):
        self.app = app
        self.token = token

    def allowed(self, scope) -> bool:
        tok = self.token.encode()
        cookie_hdr = b""
        for k, v in scope.get("headers") or ():
            if k == AUTH_HEADER.encode() and hmac.compare_digest(v, tok):
                return True
            if k == b"cookie":
                cookie_hdr += (b"; " if cookie_hdr else b"") + v
        if cookie_hdr:
            jar = SimpleCookie()
            try:
                jar.load(cookie_hdr.decode("latin-1"))
            except Exception:  # noqa: BLE001
                return False
            for name, morsel in jar.items():
                if name.startswith(AUTH_COOKIE) and hmac.compare_digest(morsel.value.encode("latin-1", "replace"), tok):
                    return True
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            path = scope.get("path") or ""
            if (path == "/api" or path.startswith("/api/")) and not self.allowed(scope):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                resp = _err(401, "Not authorised - open this page from the Case Analyser application")
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


def auth_cookie_name(port) -> str:
    return f"{AUTH_COOKIE}_{port}" if port else AUTH_COOKIE


def _safe_next(nxt: str | None) -> str:
    nxt = (nxt or "/").strip()
    if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt or any(ord(ch) < 32 for ch in nxt):
        return "/"
    return nxt


def create_app(workspace: str, token: str | None = None) -> FastAPI:
    """token: desktop mode (docs/DESKTOP.md) - /api/* requires it; None = open development server."""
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
    from analyser.edition import ReadOnlyGuard   # read-only portable cases + reader edition (403 on changes)
    app.add_middleware(ReadOnlyGuard, state=st)
    app.state.desktop_token = token
    if token:
        app.add_middleware(DesktopAuth, token=token)   # outermost: runs before everything else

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
                "ui_built": any(os.path.isfile(os.path.join(STATIC_DIR, f))
                                for f in ("index.html", *PAGES.values())),
                "desktop": bool(token)}

    for mod in (cases, search, items, analytics, review, output, system, process, desktop_items):
        app.include_router(mod.router, prefix="/api")
    from analyser.features import modules as feature_modules  # docs/FEATURES_B1.md
    for mod in feature_modules():
        if hasattr(mod, "router"):
            app.include_router(mod.router, prefix="/api")

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], include_in_schema=False)
    def api_404(rest: str):
        raise HTTPException(404, f"Unknown API endpoint: /api/{rest}")

    @app.get("/__auth", include_in_schema=False)
    def desktop_auth(request: Request, t: str = "", next: str = "/"):
        """First URL of a desktop window: /__auth?t=<token>&next=/process/ -> sets the token cookie, redirects."""
        if token and not hmac.compare_digest(t.encode(), token.encode()):
            return _err(401, "Invalid launch token - restart the application")
        resp = RedirectResponse(_safe_next(next), status_code=303)
        if token:
            resp.set_cookie(auth_cookie_name(request.url.port), token, httponly=True, samesite="strict", path="/")
        return resp

    def _static_file(path: str):
        if not path:
            return None
        target = os.path.abspath(os.path.join(STATIC_DIR, *path.split("/")))
        if target.startswith(STATIC_DIR + os.sep) and os.path.isfile(target):
            headers = {"Cache-Control": "public, max-age=31536000, immutable"} if path.startswith("assets/") \
                else {"Cache-Control": "no-cache"}
            return FileResponse(target, headers=headers)
        return None

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str, request: Request):
        hit = _static_file(path)
        if hit is not None:
            return hit
        if path.startswith("assets/"):
            raise HTTPException(404, "Not found")
        first = path.split("/", 1)[0]
        if first in PAGES:                                  # /examine/... and /process/... SPA fallbacks
            if "/" not in path:                             # /examine -> /examine/ (keep the query)
                q = request.url.query
                return RedirectResponse(f"/{first}/" + (f"?{q}" if q else ""), status_code=307)
            page = os.path.join(STATIC_DIR, PAGES[first])
            if os.path.isfile(page):
                return FileResponse(page, headers={"Cache-Control": "no-cache"})
            legacy = os.path.join(STATIC_DIR, "index.html")
            if first == "examine" and os.path.isfile(legacy):
                return FileResponse(legacy, headers={"Cache-Control": "no-cache"})
            return HTMLResponse(PLACEHOLDER)
        index = os.path.join(STATIC_DIR, "index.html")
        if os.path.isfile(index):                           # legacy single-page build
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        if any(os.path.isfile(os.path.join(STATIC_DIR, f)) for f in PAGES.values()):
            return HTMLResponse(DEV_INDEX, headers={"Cache-Control": "no-cache"})
        return HTMLResponse(PLACEHOLDER)

    return app


def serve(workspace: str, host: str = "127.0.0.1", port: int = 8765):
    import uvicorn
    app = create_app(workspace)
    url_host = "localhost" if host in ("127.0.0.1", "0.0.0.0", "::") else host
    print(f"{TOOL_NAME} {TOOL_VERSION} — workspace: {os.path.abspath(workspace)}")
    print(f"Open http://{url_host}:{port}/  (API: http://{url_host}:{port}/api, docs: /docs)")
    uvicorn.run(app, host=host, port=port, log_level="warning", timeout_keep_alive=30)
