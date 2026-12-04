"""CRUD de servidores CFTV, teste de conexão e descoberta de canais."""
from __future__ import annotations

import logging
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from .. import db, wsdiscovery
from ..acl import accessible_server_ids
from ..audit import audit
from ..drivers import DRIVERS, NotSupported, get_driver, server_ctx
from ..go2rtc import camera_source, go2rtc, stream_name
from ..health import check_and_store
from ..security import CurrentUser, encrypt, get_current_user, require

log = logging.getLogger("webcftv.servers")
router = APIRouter(prefix="/api/servers", tags=["servers"])

PUBLIC_COLS = """id, name, host, api_port, rtsp_port, onvif_port, description, location, vendor, timezone,
    connection_mode::text AS connection_mode, transport::text AS transport, auto_login, auto_connect, enabled,
    status::text AS status, latency_ms, last_check_at, last_status_change, created_at, updated_at,
    (username_enc IS NOT NULL) AS has_credentials"""

HOST_RE = r"^[A-Za-z0-9]([A-Za-z0-9.\-:\[\]]{0,253})$"


class ServerIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    host: str = Field(min_length=1, max_length=255, pattern=HOST_RE)
    api_port: int = Field(default=80, ge=1, le=65535)
    rtsp_port: int = Field(default=554, ge=1, le=65535)
    onvif_port: Optional[int] = Field(default=None, ge=1, le=65535)
    description: str = Field(default="", max_length=2000)
    location: str = Field(default="", max_length=255)
    vendor: str = "generic"
    timezone: str = "America/Sao_Paulo"
    username: Optional[str] = Field(default=None, max_length=128)
    password: Optional[str] = Field(default=None, max_length=256)
    connection_mode: Literal["internal", "external"] = "internal"
    transport: Literal["tcp", "udp", "multicast"] = "tcp"
    auto_login: bool = True
    auto_connect: bool = True
    enabled: bool = True

    @field_validator("vendor")
    @classmethod
    def _vendor(cls, v: str) -> str:
        if v not in DRIVERS:
            raise ValueError(f"fabricante inválido; use: {', '.join(DRIVERS)}")
        return v

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except Exception as e:
            raise ValueError("fuso horário inválido") from e
        return v


class ServerUpdate(ServerIn):
    # Credenciais: None = manter as atuais; "" = remover
    clear_credentials: bool = False


@router.get("/vendors")
async def vendors(user: CurrentUser = Depends(get_current_user)):
    return [{"id": d.vendor, "label": d.label, "playback": d.supports_playback, "discovery": d.supports_discovery}
            for d in DRIVERS.values()]


class ScanIn(BaseModel):
    cidr: Optional[str] = Field(default=None, max_length=43)


@router.post("/scan")
async def scan_network(body: ScanIn, user: CurrentUser = Depends(require("servers.manage"))):
    """Procura câmeras/NVRs ONVIF na rede (WS-Discovery)."""
    try:
        found = await wsdiscovery.scan(body.cidr or None)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    hosts = {r["host"] for r in await db.pool().fetch("SELECT host FROM servers")}
    for f in found:
        f["registered"] = f["ip"] in hosts
    await audit("server.scan", user, detail={"cidr": body.cidr, "found": len(found)})
    return found


@router.get("")
async def list_servers(user: CurrentUser = Depends(get_current_user)):
    ids = await accessible_server_ids(user)
    if ids is None:
        rows = await db.pool().fetch(f"SELECT {PUBLIC_COLS} FROM servers ORDER BY name")
    else:
        rows = await db.pool().fetch(f"SELECT {PUBLIC_COLS} FROM servers WHERE id = ANY($1) ORDER BY name", list(ids))
    out = [dict(r) for r in rows]
    if not user.is_admin:  # operadores não precisam ver detalhes de rede
        for r in out:
            for k in ("host", "api_port", "rtsp_port", "onvif_port", "has_credentials"):
                r.pop(k, None)
    return out


@router.get("/{sid}")
async def get_server(sid: int, user: CurrentUser = Depends(require("servers.manage"))):
    row = await db.pool().fetchrow(f"SELECT {PUBLIC_COLS} FROM servers WHERE id=$1", sid)
    if not row:
        raise HTTPException(404, "Servidor não encontrado")
    return dict(row)


@router.post("", status_code=201)
async def create_server(body: ServerIn, user: CurrentUser = Depends(require("servers.manage"))):
    if await db.pool().fetchval("SELECT 1 FROM servers WHERE lower(name)=lower($1)", body.name):
        raise HTTPException(409, "Já existe um servidor com esse nome")
    sid = await db.pool().fetchval(
        """INSERT INTO servers (name, host, api_port, rtsp_port, onvif_port, description, location, vendor, timezone,
               username_enc, password_enc, connection_mode, transport, auto_login, auto_connect, enabled)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16) RETURNING id""",
        body.name, body.host, body.api_port, body.rtsp_port, body.onvif_port, body.description, body.location,
        body.vendor, body.timezone, encrypt(body.username), encrypt(body.password), body.connection_mode,
        body.transport, body.auto_login, body.auto_connect, body.enabled)
    await audit("server.create", user, target_type="server", target_id=sid,
                detail=body.model_dump(exclude={"username", "password"}))
    return {"id": sid}


async def refresh_streams(server_id: int) -> None:
    """Recria no go2rtc os streams das câmeras do servidor (após mudança de host/credenciais/transporte)."""
    rows = await db.pool().fetch(
        """SELECT c.*, s.name AS server_name, s.host, s.api_port, s.rtsp_port, s.onvif_port AS server_onvif_port,
                  s.vendor, s.username_enc, s.password_enc, s.transport::text AS transport, s.timezone,
                  s.connection_mode::text AS connection_mode
           FROM cameras c JOIN servers s ON s.id=c.server_id WHERE c.server_id=$1""", server_id)
    for r in rows:
        for q in ("main", "sub"):
            try:
                await go2rtc.delete_stream(stream_name(r["id"], q))
                if r["enabled"]:
                    await go2rtc.put_stream(stream_name(r["id"], q), camera_source(r, q))
            except Exception as e:  # noqa: BLE001
                log.warning("go2rtc: falha ao atualizar stream da câmera %s: %s", r["id"], e)


@router.put("/{sid}")
async def update_server(sid: int, body: ServerUpdate, user: CurrentUser = Depends(require("servers.manage"))):
    cur = await db.pool().fetchrow("SELECT * FROM servers WHERE id=$1", sid)
    if not cur:
        raise HTTPException(404, "Servidor não encontrado")
    if await db.pool().fetchval("SELECT 1 FROM servers WHERE lower(name)=lower($1) AND id<>$2", body.name, sid):
        raise HTTPException(409, "Já existe um servidor com esse nome")
    user_enc, pass_enc = cur["username_enc"], cur["password_enc"]
    if body.clear_credentials:
        user_enc = pass_enc = None
    else:
        if body.username is not None:
            user_enc = encrypt(body.username)
        if body.password:
            pass_enc = encrypt(body.password)
    await db.pool().execute(
        """UPDATE servers SET name=$2, host=$3, api_port=$4, rtsp_port=$5, onvif_port=$6, description=$7,
               location=$8, vendor=$9, timezone=$10, username_enc=$11, password_enc=$12, connection_mode=$13,
               transport=$14, auto_login=$15, auto_connect=$16, enabled=$17 WHERE id=$1""",
        sid, body.name, body.host, body.api_port, body.rtsp_port, body.onvif_port, body.description, body.location,
        body.vendor, body.timezone, user_enc, pass_enc, body.connection_mode, body.transport, body.auto_login,
        body.auto_connect, body.enabled)
    detail = body.model_dump(exclude={"username", "password"})
    detail["credentials_changed"] = bool(body.username is not None or body.password or body.clear_credentials)
    await audit("server.update", user, target_type="server", target_id=sid, detail=detail)
    await refresh_streams(sid)
    return {"ok": True}


@router.delete("/{sid}")
async def delete_server(sid: int, user: CurrentUser = Depends(require("servers.manage"))):
    cams = await db.pool().fetch("SELECT id FROM cameras WHERE server_id=$1", sid)
    name = await db.pool().fetchval("DELETE FROM servers WHERE id=$1 RETURNING name", sid)
    if not name:
        raise HTTPException(404, "Servidor não encontrado")
    for c in cams:
        for q in ("main", "sub"):
            try:
                await go2rtc.delete_stream(stream_name(c["id"], q))
            except Exception:  # noqa: BLE001
                pass
    await audit("server.delete", user, target_type="server", target_id=sid, detail={"name": name})
    return {"ok": True}


@router.post("/{sid}/check")
async def check_now(sid: int, user: CurrentUser = Depends(require("servers.manage"))):
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow("SELECT *, status::text AS status, connection_mode::text AS connection_mode "
                                  "FROM servers WHERE id=$1", sid)
        if not row:
            raise HTTPException(404, "Servidor não encontrado")
        return await check_and_store(conn, row)


@router.post("/{sid}/discover")
async def discover(sid: int, user: CurrentUser = Depends(require("servers.manage"))):
    row = await db.pool().fetchrow("SELECT *, transport::text AS transport, connection_mode::text AS connection_mode "
                                   "FROM servers WHERE id=$1", sid)
    if not row:
        raise HTTPException(404, "Servidor não encontrado")
    srv = server_ctx(row)
    try:
        channels = await get_driver(row["vendor"]).discover(srv)
    except NotSupported as e:
        if row["vendor"] in ("generic", "digifort"):
            raise HTTPException(501, str(e) or "Descoberta não suportada") from e
        # API do fabricante falhou: tenta ONVIF antes de desistir
        try:
            channels = await get_driver("generic").discover(srv)
        except NotSupported as e2:
            raise HTTPException(501, f"{e} / {e2}") from e2
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Falha ao consultar o equipamento: {type(e).__name__}: {e}") from e
    existing = {r["channel"] for r in await db.pool().fetch("SELECT channel FROM cameras WHERE server_id=$1", sid)}
    for ch in channels:
        ch["exists"] = ch["channel"] in existing
    return channels
