"""Auditoria e status do sistema."""
from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from .. import __version__, db
from ..go2rtc import go2rtc
from ..security import CurrentUser, require

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health")
async def health():
    """Usado por monitoramento externo (sem autenticação, sem dados sensíveis)."""
    ok_db = ok_media = False
    try:
        ok_db = await db.pool().fetchval("SELECT 1") == 1
    except Exception:  # noqa: BLE001
        pass
    try:
        await go2rtc.list_streams()
        ok_media = True
    except Exception:  # noqa: BLE001
        pass
    return {"status": "ok" if ok_db and ok_media else "degraded", "database": ok_db, "media_gateway": ok_media,
            "version": __version__}


@router.get("/system/status")
async def status(user: CurrentUser = Depends(require("servers.manage"))):
    counts = await db.pool().fetchrow(
        """SELECT (SELECT count(*) FROM servers) AS servers,
                  (SELECT count(*) FROM servers WHERE status='online') AS online,
                  (SELECT count(*) FROM servers WHERE status='offline') AS offline,
                  (SELECT count(*) FROM servers WHERE status='high_latency') AS high_latency,
                  (SELECT count(*) FROM servers WHERE status='degraded') AS degraded,
                  (SELECT count(*) FROM cameras) AS cameras,
                  (SELECT count(*) FROM users WHERE is_active) AS users,
                  (SELECT count(*) FROM sessions WHERE expires_at > now()) AS sessions""")
    try:
        streams = await go2rtc.list_streams()
        active = sum(1 for s in streams.values() if s and s.get("consumers"))
        media = {"ok": True, "streams": len(streams), "active": active}
    except Exception as e:  # noqa: BLE001
        media = {"ok": False, "error": str(e)}
    return {"version": __version__, **dict(counts), "media_gateway": media}


def _audit_query(user_id, action, start, end):
    where, args = ["TRUE"], []
    if user_id:
        args.append(user_id)
        where.append(f"user_id=${len(args)}")
    if action:
        args.append(action + "%")
        where.append(f"action LIKE ${len(args)}")
    if start:
        args.append(start)
        where.append(f"created_at >= ${len(args)}")
    if end:
        args.append(end)
        where.append(f"created_at <= ${len(args)}")
    return " AND ".join(where), args


@router.get("/audit")
async def audit_list(user_id: Optional[int] = None, action: Optional[str] = None,
                     start: Optional[datetime] = None, end: Optional[datetime] = None,
                     limit: int = Query(100, le=1000), offset: int = Query(0, ge=0),
                     user: CurrentUser = Depends(require("audit.read"))):
    where, args = _audit_query(user_id, action, start, end)
    total = await db.pool().fetchval(f"SELECT count(*) FROM audit_log WHERE {where}", *args)
    rows = await db.pool().fetch(
        f"""SELECT id, user_id, username, action, target_type, target_id, detail, host(ip) AS ip, created_at
            FROM audit_log WHERE {where} ORDER BY created_at DESC LIMIT {limit} OFFSET {offset}""", *args)
    return {"total": total, "items": [dict(r) for r in rows]}


@router.get("/audit.csv")
async def audit_csv(user_id: Optional[int] = None, action: Optional[str] = None,
                    start: Optional[datetime] = None, end: Optional[datetime] = None,
                    user: CurrentUser = Depends(require("audit.read"))):
    where, args = _audit_query(user_id, action, start, end)
    rows = await db.pool().fetch(
        f"""SELECT created_at, username, action, target_type, target_id, host(ip) AS ip, detail::text AS detail
            FROM audit_log WHERE {where} ORDER BY created_at DESC LIMIT 100000""", *args)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["data_hora", "usuario", "acao", "alvo_tipo", "alvo_id", "ip", "detalhe"])
    for r in rows:
        w.writerow([r["created_at"].isoformat(), r["username"], r["action"], r["target_type"], r["target_id"],
                    r["ip"], r["detail"]])
    return Response(buf.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="auditoria.csv"'})
