"""Administração → Domínio & HTTPS.

O certificado fica no banco (a chave, cifrada com Fernet) e volta sozinho numa reinstalação
que use o mesmo banco. Quem mexe no Apache é o auxiliar root `webcftv-tls`, acionado pelo
systemd quando a API deixa um pedido no spool; a API não tem sudo nem privilégio extra.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..audit import audit
from ..security import CurrentUser, decrypt, encrypt, require
from ..tlsutil import MAX_PEM, TLSError, validate

router = APIRouter(prefix="/api/system/tls", tags=["tls"])

SPOOL = os.getenv("WEBCFTV_TLS_SPOOL", "/var/lib/webcftv/tls")
TIMEOUT = float(os.getenv("WEBCFTV_TLS_TIMEOUT", "45"))


class HelperError(Exception):
    pass


async def run_helper(action: str, **payload) -> str:
    """Deixa o pedido no spool e espera o resultado do webcftv-tls (systemd .path)."""
    if not os.path.isdir(SPOOL):
        raise HelperError(f"Auxiliar de HTTPS não instalado ({SPOOL} ausente). Rode o install.sh atualizado.")
    rid = secrets.token_urlsafe(12)
    tmp = os.path.join(SPOOL, f".req-{rid}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"id": rid, "action": action, **payload}, f)
    os.replace(tmp, os.path.join(SPOOL, "request.json"))
    result = os.path.join(SPOOL, f"result-{rid}.json")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TIMEOUT
    while loop.time() < deadline:
        await asyncio.sleep(0.5)
        if os.path.exists(result):
            with open(result, encoding="utf-8") as f:
                r = json.load(f)
            try:
                os.unlink(result)
            except OSError:
                pass
            if not r.get("ok"):
                raise HelperError(r.get("message") or "falha ao aplicar")
            return r.get("message") or "ok"
    try:
        os.unlink(os.path.join(SPOOL, "request.json"))
    except OSError:
        pass
    raise HelperError("O auxiliar de HTTPS não respondeu. Verifique: systemctl status webcftv-tls.path")


async def _row():
    return await db.pool().fetchrow("SELECT * FROM tls_settings WHERE id=1")


def _out(row) -> dict:
    if not row:
        return {"active": False}
    from datetime import datetime, timezone
    d = {k: row[k] for k in ("domain", "chain_count", "issuer", "subject", "names", "not_before", "not_after",
                             "sha256", "uploaded_by", "uploaded_at", "active", "last_apply_ok", "last_apply_msg",
                             "last_apply_at")}
    d["days_left"] = (row["not_after"] - datetime.now(timezone.utc)).days
    return d


@router.get("")
async def get_tls(user: CurrentUser = Depends(require("users.manage"))):
    return {"helper": os.path.isdir(SPOOL), **_out(await _row())}


class TLSIn(BaseModel):
    domain: str = Field(min_length=3, max_length=253)
    certificate: str = Field(min_length=20, max_length=MAX_PEM)
    private_key: str = Field(min_length=20, max_length=MAX_PEM)
    chain: Optional[str] = Field(default="", max_length=MAX_PEM)


async def _mark(ok: bool, msg: str) -> None:
    await db.pool().execute(
        "UPDATE tls_settings SET last_apply_ok=$1, last_apply_msg=$2, last_apply_at=now() WHERE id=1", ok, msg)


@router.post("")
async def upload_tls(body: TLSIn, user: CurrentUser = Depends(require("users.manage"))):
    try:
        info = validate(body.domain, body.certificate, body.private_key, body.chain or "")
    except TLSError as e:
        raise HTTPException(400, str(e)) from e
    # aplica primeiro; só grava no banco se o Apache aceitou (o certificado anterior continua valendo)
    try:
        msg = await run_helper("apply", domain=info.domain, fullchain=info.fullchain_pem, key=info.key_pem)
    except HelperError as e:
        await audit("tls.apply_failed", user, target_type="tls", target_id=info.domain, detail={"error": str(e)})
        raise HTTPException(502, str(e)) from e
    await db.pool().execute(
        """INSERT INTO tls_settings (id, domain, fullchain_pem, key_enc, chain_count, issuer, subject, names,
                                     not_before, not_after, sha256, uploaded_by, uploaded_at, active,
                                     last_apply_ok, last_apply_msg, last_apply_at)
           VALUES (1,$1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,now(),TRUE,TRUE,$12,now())
           ON CONFLICT (id) DO UPDATE SET domain=EXCLUDED.domain, fullchain_pem=EXCLUDED.fullchain_pem,
               key_enc=EXCLUDED.key_enc, chain_count=EXCLUDED.chain_count, issuer=EXCLUDED.issuer,
               subject=EXCLUDED.subject, names=EXCLUDED.names, not_before=EXCLUDED.not_before,
               not_after=EXCLUDED.not_after, sha256=EXCLUDED.sha256, uploaded_by=EXCLUDED.uploaded_by,
               uploaded_at=now(), active=TRUE, last_apply_ok=TRUE, last_apply_msg=EXCLUDED.last_apply_msg,
               last_apply_at=now()""",
        info.domain, info.fullchain_pem, encrypt(info.key_pem), info.chain_count, info.issuer, info.subject,
        info.names, info.not_before, info.not_after, info.sha256, user.username, msg)
    await audit("tls.apply", user, target_type="tls", target_id=info.domain,
                detail={"issuer": info.issuer, "names": info.names, "sha256": info.sha256,
                        "not_after": info.not_after.isoformat()})
    return {"message": msg, **_out(await _row())}


@router.post("/reapply")
async def reapply_tls(user: CurrentUser = Depends(require("users.manage"))):
    row = await _row()
    if not row or not row["active"]:
        raise HTTPException(404, "Nenhum certificado ativo")
    try:
        msg = await run_helper("apply", domain=row["domain"], fullchain=row["fullchain_pem"],
                               key=decrypt(row["key_enc"]))
    except HelperError as e:
        await _mark(False, str(e))
        await audit("tls.apply_failed", user, target_type="tls", target_id=row["domain"], detail={"error": str(e)})
        raise HTTPException(502, str(e)) from e
    await _mark(True, msg)
    await audit("tls.reapply", user, target_type="tls", target_id=row["domain"])
    return {"message": msg, **_out(await _row())}


@router.delete("")
async def remove_tls(user: CurrentUser = Depends(require("users.manage"))):
    row = await _row()
    try:
        msg = await run_helper("reset")
    except HelperError as e:
        raise HTTPException(502, str(e)) from e
    await db.pool().execute("DELETE FROM tls_settings WHERE id=1")
    await audit("tls.remove", user, target_type="tls", target_id=row["domain"] if row else None)
    return {"message": msg, "active": False}
