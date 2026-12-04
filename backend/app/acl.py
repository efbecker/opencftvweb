"""Controle de acesso a servidores/câmeras (RBAC por servidor e grupo)."""
from __future__ import annotations

from typing import Optional

from fastapi import HTTPException

from . import db
from .security import CurrentUser

# Uma câmera é visível para um não-admin se o servidor dela estiver liberado
# para o usuário OU se o grupo da câmera estiver liberado.
CAMERA_ACL_SQL = """
    (EXISTS (SELECT 1 FROM user_server_access a WHERE a.user_id = {uid} AND a.server_id = c.server_id)
     OR EXISTS (SELECT 1 FROM user_group_access g WHERE g.user_id = {uid} AND g.group_id = c.group_id))
"""


def camera_filter(user: CurrentUser, param_index: int) -> tuple[str, list]:
    """Retorna (cláusula SQL, parâmetros) para filtrar a tabela cameras (alias c)."""
    if user.is_admin:
        return "TRUE", []
    return CAMERA_ACL_SQL.format(uid=f"${param_index}"), [user.id]


async def get_camera_for_user(user: CurrentUser, camera_id: int) -> dict:
    clause, params = camera_filter(user, 2)
    row = await db.pool().fetchrow(
        f"""SELECT c.*, s.name AS server_name, s.host, s.api_port, s.rtsp_port, s.onvif_port AS server_onvif_port,
                   s.vendor, s.username_enc, s.password_enc, s.transport::text AS transport,
                   s.connection_mode::text AS connection_mode, s.timezone, s.enabled AS server_enabled,
                   s.auto_connect
            FROM cameras c JOIN servers s ON s.id = c.server_id
            WHERE c.id = $1 AND {clause}""", camera_id, *params)
    if not row:
        raise HTTPException(404, "Câmera não encontrada")
    return dict(row)


async def accessible_server_ids(user: CurrentUser) -> Optional[set[int]]:
    """None = todos (admin)."""
    if user.is_admin:
        return None
    rows = await db.pool().fetch(
        f"SELECT DISTINCT c.server_id FROM cameras c WHERE {CAMERA_ACL_SQL.format(uid='$1')}", user.id)
    direct = await db.pool().fetch("SELECT server_id FROM user_server_access WHERE user_id=$1", user.id)
    return {r["server_id"] for r in rows} | {r["server_id"] for r in direct}
