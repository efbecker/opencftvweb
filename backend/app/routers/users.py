"""Gestão de usuários e permissões de acesso (somente Administrador)."""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..audit import audit
from ..security import CurrentUser, hash_password, require, validate_password_strength

LDAP_PW_MARK = "!ldap"  # igual ao de routers/ldap.py: nunca confere com senha local

router = APIRouter(prefix="/api/users", tags=["users"])
Role = Literal["admin", "operator", "viewer"]


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._@-]+$")
    full_name: str = Field(default="", max_length=128)
    password: str = Field(default="", max_length=256)
    auth_source: Literal["local", "ldap"] = "local"
    role_from_groups: bool = False   # só AD: False = perfil fixo definido aqui
    role: Role = "viewer"
    is_active: bool = True
    must_change_pw: bool = True
    server_ids: list[int] = []
    group_ids: list[int] = []


class UserUpdate(BaseModel):
    full_name: Optional[str] = Field(default=None, max_length=128)
    password: Optional[str] = Field(default=None, max_length=256)
    auth_source: Optional[Literal["local", "ldap"]] = None
    role_from_groups: Optional[bool] = None
    role: Optional[Role] = None
    is_active: Optional[bool] = None
    must_change_pw: Optional[bool] = None
    server_ids: Optional[list[int]] = None
    group_ids: Optional[list[int]] = None


async def _set_access(conn, uid: int, server_ids: Optional[list[int]], group_ids: Optional[list[int]]):
    if server_ids is not None:
        await conn.execute("DELETE FROM user_server_access WHERE user_id=$1", uid)
        await conn.executemany("INSERT INTO user_server_access (user_id, server_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
                               [(uid, s) for s in set(server_ids)])
    if group_ids is not None:
        await conn.execute("DELETE FROM user_group_access WHERE user_id=$1", uid)
        await conn.executemany("INSERT INTO user_group_access (user_id, group_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
                               [(uid, g) for g in set(group_ids)])


@router.get("")
async def list_users(user: CurrentUser = Depends(require("users.manage"))):
    rows = await db.pool().fetch(
        """SELECT u.id, u.username, u.full_name, u.role::text AS role, u.is_active, u.must_change_pw, u.auth_source, u.role_from_groups,
                  u.last_login_at, u.created_at,
                  COALESCE((SELECT array_agg(server_id) FROM user_server_access WHERE user_id=u.id), '{}') AS server_ids,
                  COALESCE((SELECT array_agg(group_id) FROM user_group_access WHERE user_id=u.id), '{}') AS group_ids
           FROM users u ORDER BY u.username""")
    return [dict(r) for r in rows]


@router.post("", status_code=201)
async def create_user(body: UserIn, user: CurrentUser = Depends(require("users.manage"))):
    ldap = body.auth_source == "ldap"
    if not ldap:
        validate_password_strength(body.password)
    async with db.pool().acquire() as conn, conn.transaction():
        if await conn.fetchval("SELECT 1 FROM users WHERE lower(username)=lower($1)", body.username):
            raise HTTPException(409, "Usuário já existe")
        uid = await conn.fetchval(
            """INSERT INTO users (username, full_name, password_hash, role, is_active, must_change_pw,
                                  auth_source, role_from_groups)
               VALUES (lower($1),$2,$3,$4,$5,$6,$7,$8) RETURNING id""",
            body.username, body.full_name, LDAP_PW_MARK if ldap else hash_password(body.password), body.role,
            body.is_active, False if ldap else body.must_change_pw, body.auth_source, body.role_from_groups if ldap else True)
        await _set_access(conn, uid, body.server_ids, body.group_ids)
    await audit("user.create", user, target_type="user", target_id=uid,
                detail={"username": body.username, "role": body.role, "auth_source": body.auth_source,
                        **({"role_from_groups": body.role_from_groups} if ldap else {})})
    return {"id": uid}


@router.put("/{uid}")
async def update_user(uid: int, body: UserUpdate, user: CurrentUser = Depends(require("users.manage"))):
    if uid == user.id and (body.role not in (None, "admin") or body.is_active is False):
        raise HTTPException(400, "Você não pode rebaixar ou desativar a própria conta")
    data = body.model_dump(exclude_unset=True)
    async with db.pool().acquire() as conn, conn.transaction():
        src = await conn.fetchval("SELECT auth_source FROM users WHERE id=$1", uid)
        if not src:
            raise HTTPException(404, "Usuário não encontrado")
        new_src = data.get("auth_source") or src
        if new_src == "ldap" and data.get("password"):
            raise HTTPException(400, "Usuário do AD: a senha é a do Active Directory")
        if src == "ldap" and new_src == "local" and not data.get("password"):
            raise HTTPException(400, "Para converter para Local, defina uma senha")
        if uid == user.id and new_src != src:
            raise HTTPException(400, "Você não pode mudar a origem da própria conta")
        sets, args = [], [uid]
        if new_src != src:
            args.append(new_src)
            sets.append(f"auth_source=${len(args)}")
            if new_src == "ldap":
                args.append(LDAP_PW_MARK)
                sets.append(f"password_hash=${len(args)}")
                sets.append("must_change_pw=FALSE")
            else:
                sets.append("ldap_dn=NULL")
        if new_src == "ldap":
            data.pop("must_change_pw", None)
        for k in ("full_name", "role", "is_active", "must_change_pw", "role_from_groups"):
            if k in data and data[k] is not None:
                args.append(data[k])
                sets.append(f"{k}=${len(args)}")
        if data.get("password"):
            validate_password_strength(data["password"])
            args.append(hash_password(data["password"]))
            sets.append(f"password_hash=${len(args)}")
        if sets:
            await conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=$1", *args)
        await _set_access(conn, uid, body.server_ids, body.group_ids)
        if data.get("password") or data.get("is_active") is False or new_src != src:
            await conn.execute("DELETE FROM sessions WHERE user_id=$1", uid)
    detail = {k: v for k, v in data.items() if k != "password"}
    if data.get("password"):
        detail["password_reset"] = True
    await audit("user.update", user, target_type="user", target_id=uid, detail=detail)
    return {"ok": True}


@router.delete("/{uid}")
async def delete_user(uid: int, user: CurrentUser = Depends(require("users.manage"))):
    if uid == user.id:
        raise HTTPException(400, "Você não pode excluir a própria conta")
    name = await db.pool().fetchval("DELETE FROM users WHERE id=$1 RETURNING username", uid)
    if not name:
        raise HTTPException(404, "Usuário não encontrado")
    await audit("user.delete", user, target_type="user", target_id=uid, detail={"username": name})
    return {"ok": True}
