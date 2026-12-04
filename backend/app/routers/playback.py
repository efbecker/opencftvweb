"""Busca de gravações, sessões de playback e exportação em MP4."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import db
from ..acl import get_camera_for_user
from ..audit import audit
from ..config import get_settings
from ..drivers import NotSupported, camera_ctx, get_driver, server_ctx
from ..go2rtc import build_source, go2rtc, playback_stream_name
from ..security import CurrentUser, require

router = APIRouter(prefix="/api", tags=["playback"])


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@router.get("/playback/search")
async def search(camera_id: int, start: datetime, end: datetime, user: CurrentUser = Depends(require("playback"))):
    start, end = _aware(start), _aware(end)
    if end <= start or end - start > timedelta(days=7):
        raise HTTPException(400, "Intervalo inválido (máximo 7 dias)")
    cam = await get_camera_for_user(user, camera_id)
    drv = get_driver(cam["vendor"])
    try:
        res = await drv.search(server_ctx(cam), camera_ctx(cam), start, end)
    except NotSupported as e:
        raise HTTPException(501, str(e)) from e
    except httpx.HTTPError as e:
        raise HTTPException(502, f"O servidor CFTV não respondeu à busca: {type(e).__name__}") from e
    await audit("playback.search", user, target_type="camera", target_id=camera_id,
                detail={"start": start.isoformat(), "end": end.isoformat(), "segments": len(res["segments"])})
    return res


class SessionIn(BaseModel):
    camera_id: int
    start: datetime
    end: datetime | None = None


@router.post("/playback/sessions", status_code=201)
async def start_session(body: SessionIn, user: CurrentUser = Depends(require("playback"))):
    start = _aware(body.start)
    end = _aware(body.end) if body.end else start + timedelta(hours=2)
    if end <= start:
        raise HTTPException(400, "Intervalo inválido")
    cam = await get_camera_for_user(user, body.camera_id)
    srv = server_ctx(cam)
    try:
        url = get_driver(cam["vendor"]).playback_url(srv, camera_ctx(cam), start, end)
    except NotSupported as e:
        raise HTTPException(501, str(e)) from e
    sid = await db.pool().fetchval(
        """INSERT INTO playback_sessions (user_id, camera_id, starts_at, ends_at, expires_at)
           VALUES ($1,$2,$3,$4, now() + interval '4 hours') RETURNING id""", user.id, body.camera_id, start, end)
    # playback sempre via TCP (gravação não é multicast)
    srv.transport = "tcp"
    await go2rtc.put_stream(playback_stream_name(str(sid)), build_source(srv, url))
    await audit("playback.start", user, target_type="camera", target_id=body.camera_id,
                detail={"start": start.isoformat(), "end": end.isoformat()})
    return {"session_id": str(sid)}


@router.delete("/playback/sessions/{sid}")
async def stop_session(sid: uuid.UUID, user: CurrentUser = Depends(require("playback"))):
    r = await db.pool().execute("DELETE FROM playback_sessions WHERE id=$1 AND user_id=$2", sid, user.id)
    if r.endswith("1"):
        try:
            await go2rtc.delete_stream(playback_stream_name(str(sid)))
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True}


class ExportIn(BaseModel):
    camera_id: int
    start: datetime
    end: datetime


@router.post("/exports", status_code=201)
async def create_export(body: ExportIn, user: CurrentUser = Depends(require("export"))):
    start, end = _aware(body.start), _aware(body.end)
    maxm = get_settings().export_max_minutes
    if end <= start or end - start > timedelta(minutes=maxm):
        raise HTTPException(400, f"Trecho inválido (máximo {maxm} minutos)")
    cam = await get_camera_for_user(user, body.camera_id)
    if not get_driver(cam["vendor"]).supports_playback:
        raise HTTPException(501, "Exportação não suportada para este fabricante")
    pending = await db.pool().fetchval(
        "SELECT count(*) FROM exports WHERE user_id=$1 AND status IN ('pending','running')", user.id)
    if pending >= 3:
        raise HTTPException(429, "Você já tem 3 exportações em andamento")
    eid = await db.pool().fetchval(
        "INSERT INTO exports (user_id, camera_id, starts_at, ends_at) VALUES ($1,$2,$3,$4) RETURNING id",
        user.id, body.camera_id, start, end)
    await audit("export.create", user, target_type="camera", target_id=body.camera_id,
                detail={"export_id": str(eid), "start": start.isoformat(), "end": end.isoformat()})
    return {"id": str(eid)}


@router.get("/exports")
async def list_exports(user: CurrentUser = Depends(require("export"))):
    q = """SELECT e.id, e.camera_id, c.name AS camera_name, u.username, e.starts_at, e.ends_at,
                  e.status::text AS status, e.file_size, e.error, e.created_at, e.finished_at
           FROM exports e LEFT JOIN cameras c ON c.id=e.camera_id JOIN users u ON u.id=e.user_id"""
    if user.is_admin:
        rows = await db.pool().fetch(q + " ORDER BY e.created_at DESC LIMIT 200")
    else:
        rows = await db.pool().fetch(q + " WHERE e.user_id=$1 ORDER BY e.created_at DESC LIMIT 100", user.id)
    return [dict(r, id=str(r["id"])) for r in rows]


@router.get("/exports/{eid}/download")
async def download_export(eid: uuid.UUID, user: CurrentUser = Depends(require("export"))):
    row = await db.pool().fetchrow(
        """SELECT e.*, c.name AS camera_name FROM exports e LEFT JOIN cameras c ON c.id=e.camera_id
           WHERE e.id=$1 AND (e.user_id=$2 OR $3)""", eid, user.id, user.is_admin)
    if not row or row["status"] != "done" or not row["file_path"]:
        raise HTTPException(404, "Exportação não disponível")
    path = os.path.realpath(row["file_path"])
    if not path.startswith(os.path.realpath(get_settings().export_dir) + os.sep) or not os.path.exists(path):
        raise HTTPException(404, "Arquivo não encontrado")
    await audit("export.download", user, target_type="export", target_id=str(eid))
    fname = f"{(row['camera_name'] or 'camera').replace(' ', '_')}_{row['starts_at']:%Y%m%d_%H%M%S}.mp4"
    return FileResponse(path, media_type="video/mp4", filename=fname)
