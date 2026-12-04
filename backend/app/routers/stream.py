"""Entrega de vídeo: relay autenticado de WebSocket para o go2rtc, HLS e snapshot.

O go2rtc escuta apenas em 127.0.0.1; todo acesso do navegador passa por aqui,
onde a sessão e o RBAC de cada câmera são verificados. O WebSocket transporta a
sinalização WebRTC (o vídeo WebRTC em si flui direto por UDP/TCP 8555) ou os
fragmentos MSE (fMP4) quando o WebRTC não está disponível.
"""
from __future__ import annotations

import asyncio
import logging
import re
import uuid
from datetime import datetime

import httpx
import websockets
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket
from fastapi.responses import Response
from starlette.websockets import WebSocketDisconnect, WebSocketState

from .. import db
from ..acl import get_camera_for_user
from ..audit import audit
from ..drivers import NotSupported
from ..go2rtc import camera_source, go2rtc, playback_stream_name, stream_name
from ..security import PERMISSIONS, CurrentUser, client_ip, get_ws_user, require
from .kiosk import kiosk_camera_ids, kiosk_from_session

log = logging.getLogger("webcftv.stream")
router = APIRouter(prefix="/api/stream", tags=["stream"])


def _origin_ok(ws: WebSocket) -> bool:
    """Bloqueia Cross-Site WebSocket Hijacking: Origin precisa casar com o Host."""
    origin = ws.headers.get("origin")
    if not origin:
        return True
    host = ws.headers.get("x-forwarded-host") or ws.headers.get("host") or ""
    return re.sub(r"^https?://", "", origin).rstrip("/") == host.split(",")[0].strip()


async def _resolve_stream(user: CurrentUser, camera: int | None, quality: str, playback: str | None) -> str:
    if playback:
        if "playback" not in PERMISSIONS.get(user.role, set()):
            raise PermissionError("Permissão negada")
        row = await db.pool().fetchrow(
            "SELECT id FROM playback_sessions WHERE id=$1 AND user_id=$2 AND expires_at > now()",
            uuid.UUID(playback), user.id)
        if not row:
            raise PermissionError("Sessão de playback inválida")
        return playback_stream_name(str(row["id"]))
    if camera is None or "live" not in PERMISSIONS.get(user.role, set()):
        raise PermissionError("Permissão negada")
    cam = await get_camera_for_user(user, camera)
    if not cam["enabled"] or not cam["server_enabled"]:
        raise PermissionError("Câmera desabilitada")
    name = stream_name(camera, quality)
    await go2rtc.ensure_stream(name, camera_source(cam, quality))
    return name


async def _resolve_kiosk_stream(kiosk, camera: int | None, quality: str) -> str:
    """Quiosque: só ao vivo e só as câmeras dos layouts vinculados ao link."""
    if camera is None or camera not in await kiosk_camera_ids(kiosk):
        raise PermissionError("Câmera fora dos layouts do quiosque")
    cam = await db.pool().fetchrow(
        """SELECT c.*, s.name AS server_name, s.host, s.api_port, s.rtsp_port, s.onvif_port AS server_onvif_port,
                  s.vendor, s.username_enc, s.password_enc, s.transport::text AS transport,
                  s.connection_mode::text AS connection_mode, s.timezone, s.enabled AS server_enabled,
                  s.auto_connect
           FROM cameras c JOIN servers s ON s.id = c.server_id WHERE c.id=$1""", camera)
    if not cam or not cam["enabled"] or not cam["server_enabled"]:
        raise PermissionError("Câmera desabilitada")
    name = stream_name(camera, quality)
    await go2rtc.ensure_stream(name, camera_source(dict(cam), quality))
    return name


@router.websocket("/ws")
async def stream_ws(ws: WebSocket, camera: int | None = None, quality: str = "sub", playback: str | None = None,
                    kt: str | None = None):
    # Aceita antes de recusar para que o navegador receba o código (4401/4403) no onclose;
    # recusar no handshake gera só um HTTP 403 indistinguível de falha de rede.
    await ws.accept()
    if not _origin_ok(ws):
        await ws.close(code=4403, reason="origin")
        return
    user = None if kt else await get_ws_user(ws)
    kiosk = await kiosk_from_session(kt, client_ip(ws)) if kt else None
    if not user and not kiosk:
        await ws.close(code=4401, reason="auth")
        return
    who = user.username if user else f"quiosque:{kiosk['name']}"
    try:
        q = "sub" if quality == "sub" else "main"
        if user:
            name = await _resolve_stream(user, camera, q, playback)
        else:
            name = await _resolve_kiosk_stream(kiosk, camera, q)
    except (PermissionError, HTTPException, ValueError) as e:
        log.info("stream negado para %s: %s", who, e)
        await ws.close(code=4403, reason="forbidden")
        return
    except NotSupported:
        # câmera sem URL RTSP (ex.: fabricante Genérico sem caminho cadastrado): não adianta reconectar
        await ws.close(code=4404, reason="sem URL RTSP")
        return
    except Exception as e:  # noqa: BLE001
        log.warning("falha ao preparar stream: %s", e)
        await ws.close(code=4502, reason="media gateway indisponivel")
        return

    try:
        async with websockets.connect(go2rtc.ws_url(name), max_size=None, open_timeout=5,
                                      ping_interval=20) as up:
            async def client_to_up():
                while True:
                    msg = await ws.receive()
                    if msg["type"] == "websocket.disconnect":
                        return
                    if msg.get("text") is not None:
                        await up.send(msg["text"])
                    elif msg.get("bytes") is not None:
                        await up.send(msg["bytes"])

            async def up_to_client():
                async for data in up:
                    if isinstance(data, bytes):
                        await ws.send_bytes(data)
                    else:
                        await ws.send_text(data)

            tasks = [asyncio.create_task(client_to_up()), asyncio.create_task(up_to_client())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                exc = t.exception()
                if exc and not isinstance(exc, (WebSocketDisconnect, websockets.ConnectionClosed)):
                    log.debug("relay encerrado: %r", exc)
    except (OSError, websockets.InvalidHandshake, asyncio.TimeoutError) as e:
        log.warning("go2rtc indisponível: %s", e)
        if ws.application_state != WebSocketState.DISCONNECTED:
            try:
                await ws.close(code=4502, reason="media gateway indisponivel")
            except RuntimeError:
                pass
    finally:
        if ws.application_state != WebSocketState.DISCONNECTED:
            try:
                await ws.close()
            except RuntimeError:
                pass


@router.get("/hls/{path:path}")
async def hls_proxy(path: str, request: Request, user: CurrentUser = Depends(require("live"))):
    """Proxy das playlists/segmentos HLS do go2rtc (fallback para Safari/iOS antigos).

    O `id` da sessão HLS é aleatório e só é obtido via WebSocket já autorizado.
    """
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+", path):
        raise HTTPException(400, "Caminho inválido")
    async with go2rtc.client(timeout=15) as c:
        r = await c.get(f"/api/hls/{path}", params=dict(request.query_params))
    ct = r.headers.get("content-type", "application/octet-stream")
    body = r.content
    if path.endswith(".m3u8"):
        # Reescreve URIs relativas para continuarem passando pelo proxy autenticado
        body = body.replace(b"hls/", b"")
    return Response(body, status_code=r.status_code, media_type=ct, headers={"Cache-Control": "no-store"})


@router.get("/snapshot/{camera_id}")
async def snapshot(camera_id: int, quality: str = Query("main", pattern="^(main|sub)$"),
                   user: CurrentUser = Depends(require("snapshot"))):
    cam = await get_camera_for_user(user, camera_id)
    name = stream_name(camera_id, quality)
    try:
        await go2rtc.ensure_stream(name, camera_source(cam, quality))
    except NotSupported as e:
        raise HTTPException(400, str(e)) from e
    try:
        jpg = await go2rtc.frame_jpeg(name)
    except httpx.HTTPError as e:
        raise HTTPException(502, "Não foi possível capturar o quadro") from e
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    await audit("snapshot", user, target_type="camera", target_id=camera_id)
    fname = f"{cam['server_name']}_{cam['name']}_{ts}.jpg".replace(" ", "_")
    return Response(jpg, media_type="image/jpeg",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"', "Cache-Control": "no-store"})


@router.post("/snapshot/{camera_id}/log")
async def snapshot_log(camera_id: int, user: CurrentUser = Depends(require("snapshot"))):
    """Snapshots feitos no navegador (canvas) também são auditados."""
    await get_camera_for_user(user, camera_id)
    await audit("snapshot", user, target_type="camera", target_id=camera_id, detail={"source": "browser"})
    return {"ok": True}
