"""Login, logout, sessão atual e troca de senha."""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import db
from ..audit import audit
from ..config import get_settings
from ..security import (PERMISSIONS, ROLE_LABELS, CurrentUser, client_ip, create_session, destroy_session,
                        get_current_user, hash_password, validate_password_strength, verify_password)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    remember: bool = False


async def _locked(username: str, ip: str | None) -> bool:
    s = get_settings()
    n = await db.pool().fetchval(
        """SELECT count(*) FROM login_attempts
           WHERE NOT success AND created_at > now() - make_interval(mins => $3)
             AND (username = $1 OR ($2::inet IS NOT NULL AND ip = $2::inet))""",
        username, ip, s.login_lock_minutes)
    # limite por IP é mais alto para não bloquear NOCs atrás de NAT
    return n >= s.login_max_failures * 3 or (await db.pool().fetchval(
        """SELECT count(*) FROM login_attempts WHERE NOT success AND username=$1
           AND created_at > now() - make_interval(mins => $2)""", username, s.login_lock_minutes)
    ) >= s.login_max_failures


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response):
    ip = client_ip(request)
    username = body.username.strip().lower()
    if await _locked(username, ip):
        await audit("login_blocked", username=username, ip=ip)
        raise HTTPException(429, "Muitas tentativas. Aguarde alguns minutos e tente novamente.")
    row = await db.pool().fetchrow(
        "SELECT id, password_hash, is_active FROM users WHERE lower(username)=$1", username)
    ok = verify_password(body.password, row["password_hash"] if row else None) and bool(row and row["is_active"])
    await db.pool().execute("INSERT INTO login_attempts (username, ip, success) VALUES ($1,$2,$3)",
                            username, ip, ok)
    if not ok:
        await audit("login_failed", username=username, ip=ip)
        raise HTTPException(401, "Usuário ou senha inválidos")
    token, expires = await create_session(row["id"], request, body.remember)
    await db.pool().execute("UPDATE users SET last_login_at=now() WHERE id=$1", row["id"])
    s = get_settings()
    response.set_cookie(s.cookie_name, token, httponly=True, secure=s.cookie_secure, samesite="strict",
                        path="/", max_age=int(expires.timestamp() - time.time()) if body.remember else None)
    await audit("login", user=None, username=username, ip=ip, target_type="user", target_id=row["id"])
    return {"ok": True}


@router.post("/logout")
async def logout(response: Response, user: CurrentUser = Depends(get_current_user)):
    await destroy_session(user.session_id)
    response.delete_cookie(get_settings().cookie_name, path="/")
    await audit("logout", user)
    return {"ok": True}


@router.get("/me")
async def me(user: CurrentUser = Depends(get_current_user)):
    prefs = await db.pool().fetchval("SELECT preferences FROM users WHERE id=$1", user.id)
    return {"id": user.id, "username": user.username, "full_name": user.full_name, "role": user.role,
            "role_label": ROLE_LABELS.get(user.role, user.role), "must_change_pw": user.must_change_pw,
            "permissions": sorted(PERMISSIONS.get(user.role, set())), "preferences": prefs or {}}


class PrefsIn(BaseModel):
    preferences: dict


@router.put("/me/preferences")
async def save_prefs(body: PrefsIn, user: CurrentUser = Depends(get_current_user)):
    if len(str(body.preferences)) > 20000:
        raise HTTPException(400, "Preferências muito grandes")
    await db.pool().execute("UPDATE users SET preferences=$2 WHERE id=$1", user.id, body.preferences)
    return {"ok": True}


class PasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(max_length=256)


@router.post("/password")
async def change_password(body: PasswordIn, user: CurrentUser = Depends(get_current_user)):
    h = await db.pool().fetchval("SELECT password_hash FROM users WHERE id=$1", user.id)
    if not verify_password(body.current_password, h):
        raise HTTPException(400, "Senha atual incorreta")
    validate_password_strength(body.new_password)
    await db.pool().execute("UPDATE users SET password_hash=$2, must_change_pw=FALSE WHERE id=$1",
                            user.id, hash_password(body.new_password))
    # encerra as outras sessões do usuário
    await db.pool().execute("DELETE FROM sessions WHERE user_id=$1 AND id::text <> $2", user.id, user.session_id)
    await audit("password_change", user, target_type="user", target_id=user.id)
    return {"ok": True}
