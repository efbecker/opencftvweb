"""Registro de auditoria."""
from __future__ import annotations

import logging
from typing import Any, Optional

from . import db
from .security import CurrentUser

log = logging.getLogger("webcftv.audit")


async def audit(action: str, user: Optional[CurrentUser] = None, *, target_type: str | None = None,
                target_id: Any = None, detail: Optional[dict] = None, ip: Optional[str] = None,
                username: Optional[str] = None) -> None:
    try:
        await db.pool().execute(
            """INSERT INTO audit_log (user_id, username, action, target_type, target_id, detail, ip)
               VALUES ($1,$2,$3,$4,$5,$6,$7)""",
            user.id if user else None,
            username or (user.username if user else None),
            action, target_type, None if target_id is None else str(target_id),
            detail or {}, ip or (user.ip if user else None))
    except Exception:  # auditoria nunca deve derrubar a requisição
        log.exception("falha ao gravar auditoria %s", action)
