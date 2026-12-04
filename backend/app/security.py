"""Autenticação, sessões, RBAC e criptografia de credenciais."""
from __future__ import annotations

import ipaddress
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, HTTPException, Request, WebSocket, status
from pydantic import BaseModel

from . import db
from .config import get_settings

# ---------------------------------------------------------------------------
# Senhas (Argon2id)
# ---------------------------------------------------------------------------
_ph = PasswordHasher()  # Argon2id, parâmetros padrão recomendados (RFC 9106)
# Hash fixo usado para equalizar o tempo de resposta quando o usuário não existe
_DUMMY_HASH = _ph.hash("webcftv-dummy-password")


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, hashed: Optional[str]) -> bool:
    try:
        return _ph.verify(hashed or _DUMMY_HASH, password) and hashed is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def validate_password_strength(pw: str) -> None:
    if len(pw) < 10:
        raise HTTPException(400, "A senha deve ter pelo menos 10 caracteres")
    classes = sum([any(c.islower() for c in pw), any(c.isupper() for c in pw),
                   any(c.isdigit() for c in pw), any(not c.isalnum() for c in pw)])
    if classes < 3:
        raise HTTPException(400, "A senha deve combinar ao menos 3 entre: minúsculas, maiúsculas, números e símbolos")


# ---------------------------------------------------------------------------
# Criptografia de credenciais dos servidores (Fernet)
# ---------------------------------------------------------------------------
def _fernet() -> Fernet:
    return Fernet(get_settings().fernet_key.encode())


def encrypt(value: Optional[str]) -> Optional[str]:
    if value is None or value == "":
        return None
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        return ""


# ---------------------------------------------------------------------------
# Papéis e permissões
# ---------------------------------------------------------------------------
ROLE_LABELS = {"admin": "Administrador", "operator": "Operador NOC", "viewer": "Visualizador"}

PERMISSIONS: dict[str, set[str]] = {
    "admin": {"live", "snapshot", "audio", "ptz", "playback", "export", "layouts",
              "servers.manage", "users.manage", "audit.read"},
    "operator": {"live", "snapshot", "audio", "ptz", "playback", "export", "layouts"},
    "viewer": {"live", "snapshot", "layouts"},
}


class CurrentUser(BaseModel):
    id: int
    username: str
    full_name: str
    role: str
    session_id: str
    ip: Optional[str] = None
    must_change_pw: bool = False

    def can(self, perm: str) -> bool:
        return perm in PERMISSIONS.get(self.role, set())

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


# ---------------------------------------------------------------------------
# Sessões (JWT HS256 dentro de cookie HttpOnly + linha na tabela sessions)
# ---------------------------------------------------------------------------
def client_ip(request: Request | WebSocket) -> Optional[str]:
    # O Apache é o único cliente do uvicorn (127.0.0.1) e acrescenta o IP real ao fim do X-Forwarded-For.
    fwd = request.headers.get("x-forwarded-for")
    raw = fwd.split(",")[-1].strip() if fwd else (request.client.host if request.client else None)
    try:
        return str(ipaddress.ip_address(raw)) if raw else None
    except ValueError:
        return None


async def create_session(user_id: int, request: Request, remember: bool) -> tuple[str, datetime]:
    s = get_settings()
    now = datetime.now(timezone.utc)
    expires = now + (timedelta(days=s.remember_days) if remember else timedelta(hours=s.session_hours))
    sid = str(uuid.uuid4())
    await db.pool().execute(
        "INSERT INTO sessions (id, user_id, ip, user_agent, expires_at) VALUES ($1,$2,$3,$4,$5)",
        uuid.UUID(sid), user_id, client_ip(request), (request.headers.get("user-agent") or "")[:512], expires)
    token = jwt.encode({"sub": str(user_id), "sid": sid, "iat": int(now.timestamp()),
                        "exp": int(expires.timestamp())}, s.jwt_secret, algorithm="HS256")
    return token, expires


async def destroy_session(sid: str) -> None:
    await db.pool().execute("DELETE FROM sessions WHERE id=$1", uuid.UUID(sid))


async def _user_from_token(token: Optional[str], ip: Optional[str]) -> Optional[CurrentUser]:
    if not token:
        return None
    s = get_settings()
    try:
        payload = jwt.decode(token, s.jwt_secret, algorithms=["HS256"])
        sid = uuid.UUID(payload["sid"])
        uid = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None
    row = await db.pool().fetchrow(
        """UPDATE sessions SET last_seen = now()
           WHERE id=$1 AND user_id=$2 AND expires_at > now()
           RETURNING user_id""", sid, uid)
    if not row:
        return None
    u = await db.pool().fetchrow(
        "SELECT id, username, full_name, role::text AS role, must_change_pw FROM users WHERE id=$1 AND is_active",
        uid)
    if not u:
        return None
    return CurrentUser(id=u["id"], username=u["username"], full_name=u["full_name"], role=u["role"],
                       must_change_pw=u["must_change_pw"], session_id=str(sid), ip=ip)


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSRF_HEADER = "x-webcftv"


async def get_current_user(request: Request) -> CurrentUser:
    # Proteção CSRF: cookie SameSite=Strict + cabeçalho customizado obrigatório
    # em requisições que alteram estado (formulários de outros sites não conseguem enviá-lo).
    if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Cabeçalho anti-CSRF ausente")
    user = await _user_from_token(request.cookies.get(get_settings().cookie_name), client_ip(request))
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sessão inválida ou expirada")
    return user


async def get_ws_user(ws: WebSocket) -> Optional[CurrentUser]:
    return await _user_from_token(ws.cookies.get(get_settings().cookie_name), client_ip(ws))


def require(perm: str):
    async def dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if not user.can(perm):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Permissão negada")
        return user
    return dep
