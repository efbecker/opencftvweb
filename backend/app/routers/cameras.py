"""Câmeras, grupos de câmeras e árvore de navegação."""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..acl import camera_filter, get_camera_for_user
from ..config import get_settings
from ..drivers import NotSupported, camera_ctx, get_driver, server_ctx
from ..audit import audit
from ..go2rtc import go2rtc, stream_name
from ..security import CurrentUser, get_current_user, require

router = APIRouter(prefix="/api", tags=["cameras"])


class CameraIn(BaseModel):
    server_id: int
    group_id: Optional[int] = None
    channel: int = Field(ge=0, le=4096)
    name: str = Field(min_length=1, max_length=128)
    main_path: str = Field(default="", max_length=1024)
    sub_path: str = Field(default="", max_length=1024)
    has_ptz: bool = False
    has_audio: bool = False
    onvif_host: Optional[str] = Field(default=None, max_length=255)
    onvif_port: Optional[int] = Field(default=None, ge=1, le=65535)
    onvif_profile: Optional[str] = Field(default=None, max_length=128)
    sort_order: int = 0
    enabled: bool = True


class BulkIn(BaseModel):
    server_id: int
    group_id: Optional[int] = None
    channels: list[dict]  # [{channel, name}]


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)


CAM_COLS = """c.id, c.server_id, c.group_id, c.channel, c.name, c.has_ptz, c.has_audio, c.sort_order, c.enabled"""
CAM_ADMIN_COLS = CAM_COLS + ", c.main_path, c.sub_path, c.onvif_host, c.onvif_port, c.onvif_profile"


@router.get("/tree")
async def tree(user: CurrentUser = Depends(get_current_user)):
    """Árvore Servidor → Câmeras, filtrada pelo RBAC do usuário."""
    clause, params = camera_filter(user, 1)
    cams = await db.pool().fetch(
        f"""SELECT {CAM_COLS}, g.name AS group_name FROM cameras c
            LEFT JOIN camera_groups g ON g.id=c.group_id
            JOIN servers s ON s.id=c.server_id
            WHERE c.enabled AND s.enabled AND {clause}
            ORDER BY c.sort_order, c.channel""", *params)
    server_ids = sorted({c["server_id"] for c in cams})
    if user.is_admin:
        servers = await db.pool().fetch(
            """SELECT id, name, location, vendor, status::text AS status, latency_ms, auto_login, auto_connect
               FROM servers WHERE enabled ORDER BY name""")
    else:
        servers = await db.pool().fetch(
            """SELECT id, name, location, vendor, status::text AS status, latency_ms, auto_login, auto_connect
               FROM servers WHERE enabled AND id = ANY($1) ORDER BY name""", server_ids)
    by_server: dict[int, list] = {}
    for c in cams:
        by_server.setdefault(c["server_id"], []).append(dict(c))
    return [dict(s, cameras=by_server.get(s["id"], [])) for s in servers]


@router.get("/cameras")
async def list_cameras(server_id: Optional[int] = None, user: CurrentUser = Depends(require("servers.manage"))):
    if server_id:
        rows = await db.pool().fetch(f"SELECT {CAM_ADMIN_COLS} FROM cameras c WHERE server_id=$1 "
                                     "ORDER BY sort_order, channel", server_id)
    else:
        rows = await db.pool().fetch(f"SELECT {CAM_ADMIN_COLS} FROM cameras c ORDER BY server_id, sort_order, channel")
    return [dict(r) for r in rows]


@router.post("/cameras", status_code=201)
async def create_camera(body: CameraIn, user: CurrentUser = Depends(require("servers.manage"))):
    if not await db.pool().fetchval("SELECT 1 FROM servers WHERE id=$1", body.server_id):
        raise HTTPException(404, "Servidor não encontrado")
    if await db.pool().fetchval("SELECT 1 FROM cameras WHERE server_id=$1 AND channel=$2", body.server_id, body.channel):
        raise HTTPException(409, "Já existe câmera nesse canal deste servidor")
    d = body.model_dump()
    cid = await db.pool().fetchval(
        f"""INSERT INTO cameras ({', '.join(d)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(d)))})
            RETURNING id""", *d.values())
    await audit("camera.create", user, target_type="camera", target_id=cid, detail=d)
    return {"id": cid}


@router.post("/cameras/bulk", status_code=201)
async def bulk_create(body: BulkIn, user: CurrentUser = Depends(require("servers.manage"))):
    created = 0
    async with db.pool().acquire() as conn, conn.transaction():
        if not await conn.fetchval("SELECT 1 FROM servers WHERE id=$1", body.server_id):
            raise HTTPException(404, "Servidor não encontrado")
        for ch in body.channels[:1024]:
            try:
                num = int(ch["channel"])
            except (KeyError, ValueError, TypeError):
                continue
            name = str(ch.get("name") or f"Canal {num}")[:128]
            r = await conn.execute(
                """INSERT INTO cameras (server_id, group_id, channel, name, sort_order, has_ptz,
                                       main_path, sub_path, onvif_profile)
                   VALUES ($1,$2,$3,$4,$3,$5,$6,$7,$8) ON CONFLICT (server_id, channel) DO NOTHING""",
                body.server_id, body.group_id, num, name, bool(ch.get("has_ptz")),
                str(ch.get("main_path") or "")[:1024], str(ch.get("sub_path") or "")[:1024],
                (str(ch["onvif_profile"])[:128] if ch.get("onvif_profile") else None))
            created += r.endswith("1")
    await audit("camera.bulk_create", user, target_type="server", target_id=body.server_id,
                detail={"created": created})
    return {"created": created}


@router.put("/cameras/{cid}")
async def update_camera(cid: int, body: CameraIn, user: CurrentUser = Depends(require("servers.manage"))):
    d = body.model_dump()
    sets = ", ".join(f"{k}=${i + 2}" for i, k in enumerate(d))
    try:
        r = await db.pool().execute(f"UPDATE cameras SET {sets} WHERE id=$1", cid, *d.values())
    except Exception as e:  # noqa: BLE001
        if "unique" in str(e).lower():
            raise HTTPException(409, "Já existe câmera nesse canal deste servidor") from e
        raise
    if r.endswith("0"):
        raise HTTPException(404, "Câmera não encontrada")
    # força recriação no go2rtc na próxima visualização
    for q in ("main", "sub"):
        try:
            await go2rtc.delete_stream(stream_name(cid, q))
        except Exception:  # noqa: BLE001
            pass
    await audit("camera.update", user, target_type="camera", target_id=cid, detail=d)
    return {"ok": True}


@router.delete("/cameras/{cid}")
async def delete_camera(cid: int, user: CurrentUser = Depends(require("servers.manage"))):
    name = await db.pool().fetchval("DELETE FROM cameras WHERE id=$1 RETURNING name", cid)
    if not name:
        raise HTTPException(404, "Câmera não encontrada")
    for q in ("main", "sub"):
        try:
            await go2rtc.delete_stream(stream_name(cid, q))
        except Exception:  # noqa: BLE001
            pass
    await audit("camera.delete", user, target_type="camera", target_id=cid, detail={"name": name})
    return {"ok": True}


def _mask(url: str) -> str:
    return re.sub(r"(://)[^/@]*@", r"\1***:***@", url)


async def _ffprobe(url: str) -> dict:
    s = get_settings()
    ffprobe = os.path.join(os.path.dirname(s.ffmpeg_bin), "ffprobe")
    cmd = [ffprobe, "-v", "error", "-rtsp_transport", "tcp", "-timeout", "8000000",
           "-show_entries", "stream=codec_type,codec_name,width,height,avg_frame_rate", "-of", "json", url]
    try:
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), 15)
    except asyncio.TimeoutError:
        proc.kill()
        return {"ok": False, "error": "tempo esgotado (15 s) sem resposta RTSP"}
    except FileNotFoundError:
        return {"ok": False, "error": f"{ffprobe} não encontrado (instale o pacote ffmpeg)"}
    if proc.returncode != 0:
        msg = (err or b"").decode(errors="replace").replace(url, _mask(url)).strip()
        return {"ok": False, "error": msg[-400:] or f"ffprobe saiu com código {proc.returncode}"}
    streams = json.loads(out or b"{}").get("streams", [])
    return {"ok": bool(streams), "streams": streams}


@router.post("/cameras/{cid}/probe")
async def probe_camera(cid: int, user: CurrentUser = Depends(require("servers.manage"))):
    """Testa as URLs RTSP da câmera com ffprobe, a partir do servidor WebCFTV (diagnóstico)."""
    cam = await get_camera_for_user(user, cid)
    srv = server_ctx(cam)
    drv = get_driver(cam["vendor"])
    out = {}
    for q in ("main", "sub"):
        try:
            url = drv.live_url(srv, camera_ctx(cam), q)
        except NotSupported as e:
            out[q] = {"ok": False, "url": None, "error": str(e)}
            continue
        if q == "sub" and out.get("main", {}).get("url") == _mask(url):
            out[q] = dict(out["main"], same_as_main=True)
            continue
        out[q] = {"url": _mask(url), **await _ffprobe(url)}
    await audit("camera.probe", user, target_type="camera", target_id=cid,
                detail={q: v.get("ok") for q, v in out.items()})
    return out


# ---------------- Grupos ----------------
@router.get("/groups")
async def list_groups(user: CurrentUser = Depends(get_current_user)):
    rows = await db.pool().fetch(
        """SELECT g.id, g.name, g.description, count(c.id) AS cameras
           FROM camera_groups g LEFT JOIN cameras c ON c.group_id=g.id GROUP BY g.id ORDER BY g.name""")
    return [dict(r) for r in rows]


@router.post("/groups", status_code=201)
async def create_group(body: GroupIn, user: CurrentUser = Depends(require("servers.manage"))):
    try:
        gid = await db.pool().fetchval("INSERT INTO camera_groups (name, description) VALUES ($1,$2) RETURNING id",
                                       body.name, body.description)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(409, "Grupo já existe") from e
    await audit("group.create", user, target_type="group", target_id=gid, detail=body.model_dump())
    return {"id": gid}


@router.put("/groups/{gid}")
async def update_group(gid: int, body: GroupIn, user: CurrentUser = Depends(require("servers.manage"))):
    r = await db.pool().execute("UPDATE camera_groups SET name=$2, description=$3 WHERE id=$1",
                                gid, body.name, body.description)
    if r.endswith("0"):
        raise HTTPException(404, "Grupo não encontrado")
    await audit("group.update", user, target_type="group", target_id=gid, detail=body.model_dump())
    return {"ok": True}


@router.delete("/groups/{gid}")
async def delete_group(gid: int, user: CurrentUser = Depends(require("servers.manage"))):
    name = await db.pool().fetchval("DELETE FROM camera_groups WHERE id=$1 RETURNING name", gid)
    if not name:
        raise HTTPException(404, "Grupo não encontrado")
    await audit("group.delete", user, target_type="group", target_id=gid, detail={"name": name})
    return {"ok": True}
