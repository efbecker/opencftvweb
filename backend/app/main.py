"""Aplicação FastAPI (API REST + WebSocket de vídeo)."""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import __version__, db
from .config import get_settings
from .routers import auth, cameras, kiosk, layouts, ldap, playback, ptz, servers, stream, system, tls, users

logging.basicConfig(level=os.getenv("WEBCFTV_LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_settings()  # valida segredos na inicialização
    await db.connect()
    yield
    await db.close()


app = FastAPI(title="WebCFTV API", version=__version__, lifespan=lifespan,
              docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")

for r in (auth, users, servers, cameras, layouts, kiosk, stream, ptz, playback, system, tls, ldap):
    app.include_router(r.router)


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    logging.getLogger("webcftv").exception("erro não tratado em %s", request.url.path)
    return JSONResponse({"detail": "Erro interno"}, status_code=500)


# Em desenvolvimento, serve o frontend direto pelo uvicorn (em produção quem serve é o Apache)
_static = os.getenv("WEBCFTV_SERVE_FRONTEND")
if _static:
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=_static, html=True), name="frontend")
