"""Links de quiosque: modo NOC sem senha para telas de parede / gerenciadores de vídeo-wall.

O administrador gera um link com token aleatório (256 bits) vinculado a um ou mais layouts.
Quem abre o link só pode ASSISTIR às câmeras desses layouts: sem PTZ, playback, snapshot,
áudio ou administração. O link pode ser revogado, expirar e ser restrito por IP/faixa.

Fluxo: /kiosk.html#<token> → POST /api/kiosk/session troca o token por uma sessão curta
(JWT, 12 h, renovada pela página) → GET /api/kiosk/config e WebSocket de vídeo com `kt=`.
O token fica no fragmento (#) da URL e por isso nunca chega aos logs do Apache.
Não há cookie: funciona dentro de iframes de outros sistemas.
"""
from __future__ import annotations

import hashlib
import ipaddress
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from .. import db
from ..audit import audit
from ..config import get_settings
from ..security import CurrentUser, client_ip, decrypt, encrypt, require

router = APIRouter(prefix="/api/kiosk", tags=["kiosk"])

SESSION_HOURS = 12
_COLS = """id, name, layout_ids, rotation_s, fit, allowed_cidrs, expires_at, revoked_at,
           created_at, last_used_at, host(last_ip) AS last_ip, created_by"""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _ip_allowed(ip: Optional[str], cidrs: list[str]) -> bool:
    if not cidrs:
        return True
    if not ip:
        return False
    addr = ipaddress.ip_address(ip)
    return any(addr in ipaddress.ip_network(c, strict=False) for c in cidrs)


def _status(row) -> str:
    if row["revoked_at"]:
        return "revoked"
    if row["expires_at"] and row["expires_at"] <= datetime.now(timezone.utc):
        return "expired"
    return "active"


async def _valid_link(link_id: int, ip: Optional[str]):
    row = await db.pool().fetchrow(f"SELECT {_COLS} FROM kiosk_links WHERE id=$1", link_id)
    if not row or _status(row) != "active" or not _ip_allowed(ip, row["allowed_cidrs"]):
        return None
    return row


async def kiosk_from_session(token: Optional[str], ip: Optional[str]):
    """Valida a sessão de quiosque (JWT) e o link por trás dela a cada uso (revogação imediata)."""
    if not token:
        return None
    try:
        p = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
        if p.get("typ") != "kiosk":
            return None
        kid = int(p["kid"])
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        return None
    return await _valid_link(kid, ip)


async def kiosk_camera_ids(link) -> set[int]:
    rows = await db.pool().fetch("SELECT cells FROM layouts WHERE id = ANY($1::int[])", link["layout_ids"])
    return {c for r in rows for c in (r["cells"] or []) if isinstance(c, int)}


async def current_kiosk(request: Request):
    auth = request.headers.get("authorization", "")
    link = await kiosk_from_session(auth[7:] if auth.lower().startswith("bearer ") else None, client_ip(request))
    if not link:
        raise HTTPException(401, "Link de quiosque inválido, revogado, expirado ou IP não autorizado")
    return link


# ---------------------------------------------------------------------------
# Acesso público (pelo token)
# ---------------------------------------------------------------------------
class SessionIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    renew: bool = False


@router.post("/session")
async def open_session(body: SessionIn, request: Request):
    ip = client_ip(request)
    row = await db.pool().fetchrow(f"SELECT {_COLS} FROM kiosk_links WHERE token_hash=$1", _hash(body.token))
    if not row:
        await audit("kiosk.denied", ip=ip, detail={"reason": "token inválido"})
        raise HTTPException(401, "Link de quiosque inválido")
    st = _status(row)
    if st != "active" or not _ip_allowed(ip, row["allowed_cidrs"]):
        reason = {"revoked": "revogado", "expired": "expirado"}.get(st, "IP não autorizado")
        await audit("kiosk.denied", ip=ip, target_type="kiosk", target_id=row["id"],
                    detail={"name": row["name"], "reason": reason})
        raise HTTPException(403, f"Link de quiosque {reason}")
    await db.pool().execute("UPDATE kiosk_links SET last_used_at=now(), last_ip=$2 WHERE id=$1", row["id"], ip)
    if not body.renew:
        await audit("kiosk.access", ip=ip, username=f"quiosque:{row['name']}"[:64], target_type="kiosk",
                    target_id=row["id"], detail={"user_agent": (request.headers.get("user-agent") or "")[:200]})
    now = datetime.now(timezone.utc)
    exp = now + timedelta(hours=SESSION_HOURS)
    if row["expires_at"] and row["expires_at"] < exp:
        exp = row["expires_at"]
    tok = jwt.encode({"typ": "kiosk", "kid": row["id"], "iat": int(now.timestamp()), "exp": int(exp.timestamp())},
                     get_settings().jwt_secret, algorithm="HS256")
    return {"session": tok, "expires_in": int((exp - now).total_seconds())}


@router.get("/config")
async def kiosk_config(link=Depends(current_kiosk)):
    layouts = await db.pool().fetch(
        "SELECT id, name, grid, cells FROM layouts WHERE id = ANY($1::int[])", link["layout_ids"])
    by_id = {r["id"]: r for r in layouts}
    cam_ids = {c for r in layouts for c in (r["cells"] or []) if isinstance(c, int)}
    cams = await db.pool().fetch(
        """SELECT c.id, c.name, s.name AS server_name FROM cameras c JOIN servers s ON s.id=c.server_id
           WHERE c.id = ANY($1::int[]) AND c.enabled AND s.enabled""", list(cam_ids))
    cmap = {c["id"]: {"id": c["id"], "name": c["name"], "server": c["server_name"]} for c in cams}
    out = []
    for lid in link["layout_ids"]:  # mantém a ordem escolhida pelo administrador
        r = by_id.get(lid)
        if r:
            out.append({"id": r["id"], "name": r["name"], "grid": r["grid"],
                        "cells": [cmap.get(c) if isinstance(c, int) else None for c in (r["cells"] or [])]})
    return {"name": link["name"], "rotation_s": link["rotation_s"], "fit": link["fit"], "layouts": out}


# ---------------------------------------------------------------------------
# Administração
# ---------------------------------------------------------------------------
class KioskIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    layout_ids: list[int] = Field(min_length=1, max_length=20)
    rotation_s: int = Field(default=0, ge=0, le=3600)
    fit: Literal["cover", "contain"] = "cover"
    allowed_cidrs: list[str] = Field(default_factory=list, max_length=32)
    expires_at: Optional[datetime] = None

    @field_validator("allowed_cidrs")
    @classmethod
    def _cidrs(cls, v: list[str]) -> list[str]:
        out = []
        for c in (x.strip() for x in v):
            if not c:
                continue
            try:
                out.append(str(ipaddress.ip_network(c, strict=False)))
            except ValueError as e:
                raise ValueError(f"IP/faixa inválida: {c}") from e
        return out


def _link_out(row, request: Request) -> dict:
    d = dict(row)
    d["status"] = _status(row)
    d.pop("token_enc", None)
    d.pop("token_hash", None)
    return d


def _url(request: Request, token: str) -> str:
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost"
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    return f"{proto}://{host.split(',')[0].strip()}/kiosk.html#{token}"


async def _check_layouts(ids: list[int]) -> None:
    n = await db.pool().fetchval("SELECT count(*) FROM layouts WHERE id = ANY($1::int[])", ids)
    if n != len(set(ids)):
        raise HTTPException(400, "Layout não encontrado")


@router.get("/layouts")
async def all_layouts(user: CurrentUser = Depends(require("users.manage"))):
    rows = await db.pool().fetch(
        """SELECT l.id, l.name, l.grid, u.username AS owner FROM layouts l JOIN users u ON u.id=l.user_id
           ORDER BY u.username, l.name""")
    return [dict(r) for r in rows]


@router.get("/links")
async def list_links(request: Request, user: CurrentUser = Depends(require("users.manage"))):
    rows = await db.pool().fetch(f"SELECT {_COLS} FROM kiosk_links ORDER BY name")
    return [_link_out(r, request) for r in rows]


@router.post("/links")
async def create_link(body: KioskIn, request: Request, user: CurrentUser = Depends(require("users.manage"))):
    await _check_layouts(body.layout_ids)
    token = secrets.token_urlsafe(32)
    lid = await db.pool().fetchval(
        """INSERT INTO kiosk_links (name, token_hash, token_enc, layout_ids, rotation_s, fit, allowed_cidrs,
                                    expires_at, created_by)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id""",
        body.name, _hash(token), encrypt(token), body.layout_ids, body.rotation_s, body.fit, body.allowed_cidrs,
        body.expires_at, user.id)
    await audit("kiosk.create", user, target_type="kiosk", target_id=lid,
                detail={"name": body.name, "layouts": body.layout_ids, "cidrs": body.allowed_cidrs,
                        "expires_at": body.expires_at.isoformat() if body.expires_at else None})
    return {"id": lid, "url": _url(request, token)}


@router.put("/links/{lid}")
async def update_link(lid: int, body: KioskIn, user: CurrentUser = Depends(require("users.manage"))):
    await _check_layouts(body.layout_ids)
    r = await db.pool().execute(
        """UPDATE kiosk_links SET name=$2, layout_ids=$3, rotation_s=$4, fit=$5, allowed_cidrs=$6, expires_at=$7
           WHERE id=$1""", lid, body.name, body.layout_ids, body.rotation_s, body.fit, body.allowed_cidrs,
        body.expires_at)
    if r.endswith(" 0"):
        raise HTTPException(404, "Link não encontrado")
    await audit("kiosk.update", user, target_type="kiosk", target_id=lid, detail={"name": body.name})
    return {"ok": True}


@router.get("/links/{lid}/url")
async def link_url(lid: int, request: Request, user: CurrentUser = Depends(require("users.manage"))):
    enc = await db.pool().fetchval("SELECT token_enc FROM kiosk_links WHERE id=$1", lid)
    token = decrypt(enc) if enc else ""
    if not token:
        raise HTTPException(404, "Link não encontrado")
    await audit("kiosk.copy_url", user, target_type="kiosk", target_id=lid)
    return {"url": _url(request, token)}


@router.post("/links/{lid}/revoke")
async def revoke_link(lid: int, user: CurrentUser = Depends(require("users.manage"))):
    r = await db.pool().execute("UPDATE kiosk_links SET revoked_at=now() WHERE id=$1 AND revoked_at IS NULL", lid)
    if r.endswith(" 0"):
        raise HTTPException(404, "Link não encontrado ou já revogado")
    await audit("kiosk.revoke", user, target_type="kiosk", target_id=lid)
    return {"ok": True}


@router.delete("/links/{lid}")
async def delete_link(lid: int, user: CurrentUser = Depends(require("users.manage"))):
    r = await db.pool().execute("DELETE FROM kiosk_links WHERE id=$1", lid)
    if r.endswith(" 0"):
        raise HTTPException(404, "Link não encontrado")
    await audit("kiosk.delete", user, target_type="kiosk", target_id=lid)
    return {"ok": True}
