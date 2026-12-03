import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import (
    briefings,
    credentials,
    db,
    first_run,
    intelligence,
    local_session,
    maintenance,
    news,
    observations,
    scheduler,
    workspace,
)


def initialize():
    credentials.load_runtime_options()
    workspace.init()
    news.init()
    intelligence.init()
    credentials.init()
    first_run.init()
    observations.init()
    maintenance.finish_restore()
    maintenance.reconcile_legacy_model_waits()


@asynccontextmanager
async def lifespan(app):
    await asyncio.to_thread(initialize)
    runner = (
        scheduler.Runner() if os.environ.get("NEWSMASTER_NO_SCHEDULER") != "1" else None
    )
    if runner:
        runner.start()
    try:
        yield
    finally:
        if runner:
            await runner.close()


app = FastAPI(
    title="NewsMasterAI",
    version="1.1",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
for module in (
    local_session,
    credentials,
    first_run,
    observations,
    workspace,
    news,
    intelligence,
    briefings,
    maintenance,
):
    app.include_router(module.router, prefix="/api")


@app.middleware("http")
async def browser_boundary(request: Request, call_next):
    origin = request.headers.get("origin")
    host = request.headers.get("host", "")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and (
        (origin and origin != "http://" + host)
        or request.headers.get("sec-fetch-site") == "cross-site"
        or (
            request.headers.get("content-length", "0") != "0"
            and request.headers.get("content-type", "").split(";")[0]
            != "application/json"
        )
    ):
        return JSONResponse({"detail": "需要本机同源请求"}, status_code=403)
    if request.method not in {"GET", "HEAD", "OPTIONS"} and local_session.protected(
        request.url.path
    ):
        if not local_session.valid(request):
            return JSONResponse(
                {"detail": "本机管理会话已过期，请刷新页面后重试"}, status_code=403
            )
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; "
        "script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; form-action 'self'"
    )
    response.headers["Cache-Control"] = (
        "no-store"
        if request.url.path.startswith("/api")
        or not request.url.path.startswith("/assets/")
        else "public,max-age=31536000,immutable"
    )
    return response


@app.get("/api/health")
def health():
    with db.read() as conn:
        conn.exec_driver_sql("SELECT 1")
    return {
        "app": "NewsMasterAI",
        "status": "ok",
        "time": db.now(),
        "instance": os.environ.get("NEWSMASTER_INSTANCE", "interactive"),
    }


@app.get("/{path:path}", include_in_schema=False)
def frontend(path: str):
    root = (db.ROOT / "frontend" / "dist").resolve()
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root) or path.split("/")[0] == "api":
        raise HTTPException(404, "路径不存在")
    if resolved.is_file():
        return FileResponse(resolved)
    if Path(path).suffix:
        raise HTTPException(404, "资源不存在")
    if not (root / "index.html").is_file():
        raise HTTPException(503, "请运行 setup.ps1 构建阅读界面")
    return FileResponse(root / "index.html")
