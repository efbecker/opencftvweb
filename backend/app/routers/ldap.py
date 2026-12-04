"""Administração → Active Directory / LDAP: configuração, mapeamento grupo → perfil e testes."""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..audit import audit
from ..ldapauth import (LdapAuthFailed, LdapConfig, LdapError, LdapUser, authenticate, decide, insecure_servers,
                        lookup, parse_servers, test_connection)
from ..security import CurrentUser, decrypt, encrypt, require

router = APIRouter(prefix="/api/ldap", tags=["ldap"])
ROLES = Literal["admin", "operator", "viewer"]
LDAP_PW_MARK = "!ldap"  # password_hash de usuários do AD: nunca confere com senha local


class GroupMap(BaseModel):
    group_dn: str = Field(min_length=3, max_length=1024)
    role: ROLES
    server_ids: list[int] = Field(default_factory=list)
    group_ids: list[int] = Field(default_factory=list)


class LdapIn(BaseModel):
    enabled: bool = False
    servers: str = Field(default="", max_length=4000)
    starttls: bool = False
    verify_cert: bool = True
    ca_pem: str = Field(default="", max_length=64 * 1024)
    bind_dn: str = Field(default="", max_length=1024)
    bind_password: Optional[str] = Field(default=None, max_length=512)  # None = mantém a atual
    user_base: str = Field(default="", max_length=1024)
    user_filter: str = Field(default="(&(objectClass=user)(sAMAccountName={username}))", max_length=1024)
    group_base: str = Field(default="", max_length=1024)
    nested: bool = True
    timeout_s: int = Field(default=5, ge=1, le=60)
    default_role: Literal["deny", "viewer", "operator", "admin"] = "deny"
    maps: list[GroupMap] = Field(default_factory=list, max_length=200)


# ---------------------------------------------------------------------------
# Leitura da configuração (também usada pelo login)
# ---------------------------------------------------------------------------
async def load_config() -> tuple[Optional[LdapConfig], list[dict]]:
    row = await db.pool().fetchrow("SELECT * FROM ldap_settings WHERE id=1")
    maps = [dict(r) for r in await db.pool().fetch(
        "SELECT id, group_dn, role::text AS role, server_ids, group_ids FROM ldap_group_maps ORDER BY id")]
    if not row:
        return None, maps
    return LdapConfig(
        enabled=row["enabled"], servers=parse_servers(row["servers"]), starttls=row["starttls"],
        verify_cert=row["verify_cert"], ca_pem=row["ca_pem"], bind_dn=row["bind_dn"],
        bind_pw=decrypt(row["bind_pw_enc"]), user_base=row["user_base"], user_filter=row["user_filter"],
        group_base=row["group_base"], nested=row["nested"], timeout_s=row["timeout_s"],
        default_role=row["default_role"]), maps


async def _merged(body: Optional[LdapIn]) -> tuple[LdapConfig, list[dict]]:
    """Configuração do formulário (ainda não salva) com a senha guardada quando não informada."""
    saved, maps = await load_config()
    if body is None:
        if not saved:
            raise HTTPException(400, "Configure e salve o AD primeiro")
        return saved, maps
    pw = body.bind_password if body.bind_password else (saved.bind_pw if saved else "")
    cfg = LdapConfig(enabled=body.enabled, servers=parse_servers(body.servers), starttls=body.starttls,
                     verify_cert=body.verify_cert, ca_pem=body.ca_pem, bind_dn=body.bind_dn.strip(), bind_pw=pw,
                     user_base=body.user_base.strip(), user_filter=body.user_filter.strip(),
                     group_base=body.group_base.strip(), nested=body.nested, timeout_s=body.timeout_s,
                     default_role=body.default_role)
    return cfg, [m.model_dump() for m in body.maps]


# ---------------------------------------------------------------------------
# Provisionamento do usuário do AD no login
# ---------------------------------------------------------------------------
class ProvisionError(Exception):
    pass


async def provision(u: LdapUser, role: str, server_ids: set[int], group_ids: set[int]) -> int:
    async with db.pool().acquire() as conn, conn.transaction():
        clash = await conn.fetchrow(
            "SELECT id, auth_source, is_active, role_from_groups FROM users WHERE lower(username)=$1", u.username)
        if clash and clash["auth_source"] != "ldap":
            raise ProvisionError(f"Já existe um usuário local chamado {u.username}; renomeie-o ou exclua-o")
        if clash and not clash["is_active"]:
            raise ProvisionError("Usuário desativado no WebCFTV")
        if clash and not clash["role_from_groups"]:
            # pré-cadastro com perfil fixo: o AD só confirma a senha; perfil e escopo ficam como o admin definiu
            await conn.execute("UPDATE users SET full_name=COALESCE(NULLIF($2,''), full_name), ldap_dn=$3 WHERE id=$1",
                               clash["id"], u.display_name[:128], u.dn)
            return clash["id"]
        uid = await conn.fetchval(
            """INSERT INTO users (username, full_name, password_hash, role, auth_source, ldap_dn, must_change_pw)
               VALUES ($1,$2,$3,$4,'ldap',$5,FALSE)
               ON CONFLICT (username) DO UPDATE SET full_name=EXCLUDED.full_name, role=EXCLUDED.role,
                   ldap_dn=EXCLUDED.ldap_dn, auth_source='ldap', password_hash=EXCLUDED.password_hash,
                   must_change_pw=FALSE
               RETURNING id""", u.username[:64], u.display_name[:128], LDAP_PW_MARK, role, u.dn)
        # escopo recalculado a cada login a partir dos grupos (ids que não existem mais são ignorados)
        await conn.execute("DELETE FROM user_server_access WHERE user_id=$1", uid)
        await conn.execute("DELETE FROM user_group_access WHERE user_id=$1", uid)
        await conn.execute("""INSERT INTO user_server_access (user_id, server_id)
                              SELECT $1, id FROM servers WHERE id = ANY($2::int[])""", uid, list(server_ids))
        await conn.execute("""INSERT INTO user_group_access (user_id, group_id)
                              SELECT $1, id FROM camera_groups WHERE id = ANY($2::int[])""", uid, list(group_ids))
    return uid


# ---------------------------------------------------------------------------
# Administração
# ---------------------------------------------------------------------------
@router.get("")
async def get_ldap(user: CurrentUser = Depends(require("users.manage"))):
    row = await db.pool().fetchrow("SELECT * FROM ldap_settings WHERE id=1")
    _, maps = await load_config()
    d = LdapIn().model_dump()
    if row:
        d.update({k: row[k] for k in ("enabled", "servers", "starttls", "verify_cert", "ca_pem", "bind_dn",
                                      "user_base", "user_filter", "group_base", "nested", "timeout_s",
                                      "default_role")})
        d.update(updated_by=row["updated_by"], updated_at=row["updated_at"])
    d.pop("bind_password")
    d["bind_password_set"] = bool(row and row["bind_pw_enc"])
    d["maps"] = maps
    d["ldap_users"] = await db.pool().fetchval("SELECT count(*) FROM users WHERE auth_source='ldap'")
    return d


@router.put("")
async def save_ldap(body: LdapIn, user: CurrentUser = Depends(require("users.manage"))):
    if body.enabled:
        if not parse_servers(body.servers):
            raise HTTPException(400, "Informe ao menos um servidor")
        if not body.bind_dn.strip() or not body.user_base.strip():
            raise HTTPException(400, "Informe a conta de serviço e a base de busca de usuários")
    if "{username}" not in body.user_filter:
        raise HTTPException(400, "O filtro de usuário precisa conter {username}")
    seen = set()
    for m in body.maps:
        k = m.group_dn.strip().lower()
        if k in seen:
            raise HTTPException(400, f"Grupo repetido no mapeamento: {m.group_dn}")
        seen.add(k)
    async with db.pool().acquire() as conn, conn.transaction():
        await conn.execute("INSERT INTO ldap_settings (id) VALUES (1) ON CONFLICT DO NOTHING")
        await conn.execute(
            """UPDATE ldap_settings SET enabled=$1, servers=$2, starttls=$3, verify_cert=$4, ca_pem=$5, bind_dn=$6,
                   user_base=$7, user_filter=$8, group_base=$9, nested=$10, timeout_s=$11, default_role=$12,
                   updated_by=$13, updated_at=now() WHERE id=1""",
            body.enabled, "\n".join(parse_servers(body.servers)), body.starttls, body.verify_cert, body.ca_pem.strip(),
            body.bind_dn.strip(), body.user_base.strip(), body.user_filter.strip(), body.group_base.strip(),
            body.nested, body.timeout_s, body.default_role, user.username)
        if body.bind_password:
            await conn.execute("UPDATE ldap_settings SET bind_pw_enc=$1 WHERE id=1", encrypt(body.bind_password))
        await conn.execute("DELETE FROM ldap_group_maps")
        for m in body.maps:
            await conn.execute(
                "INSERT INTO ldap_group_maps (group_dn, role, server_ids, group_ids) VALUES ($1,$2,$3,$4)",
                m.group_dn.strip(), m.role, m.server_ids, m.group_ids)
    await audit("ldap.update", user, target_type="ldap", detail={
        "enabled": body.enabled, "servers": parse_servers(body.servers), "starttls": body.starttls,
        "verify_cert": body.verify_cert, "default_role": body.default_role, "maps": len(body.maps),
        "bind_password_changed": bool(body.bind_password)})
    return await get_ldap(user)


class TestIn(BaseModel):
    config: Optional[LdapIn] = None
    username: Optional[str] = Field(default=None, max_length=256)
    password: Optional[str] = Field(default=None, max_length=256)


def _user_out(u: LdapUser, maps: list[dict], default_role: str) -> dict:
    d = decide(u.groups, maps, default_role)
    mapped = {m["group_dn"].strip().lower(): m["role"] for m in maps}
    return {"dn": u.dn, "username": u.username, "display_name": u.display_name, "email": u.email,
            "groups": [{"dn": g, "role": mapped.get(g.lower())} for g in u.groups],
            "role": d.role, "by_default": d.by_default, "matched": d.matched}


@router.post("/test")
async def test_ldap(body: TestIn, user: CurrentUser = Depends(require("users.manage"))):
    cfg, _ = await _merged(body.config)
    try:
        r = await test_connection(cfg)
    except (LdapError, LdapAuthFailed) as e:
        raise HTTPException(400, str(e)) from e
    r["insecure"] = insecure_servers(cfg)
    return r


@router.post("/lookup")
async def lookup_user(body: TestIn, user: CurrentUser = Depends(require("users.manage"))):
    if not body.username:
        raise HTTPException(400, "Informe o usuário")
    cfg, maps = await _merged(body.config)
    try:
        u = await lookup(cfg, body.username)
    except (LdapError, LdapAuthFailed) as e:
        raise HTTPException(400, str(e)) from e
    return _user_out(u, maps, cfg.default_role)


@router.post("/test-login")
async def test_login(body: TestIn, user: CurrentUser = Depends(require("users.manage"))):
    if not body.username or not body.password:
        raise HTTPException(400, "Informe usuário e senha")
    cfg, maps = await _merged(body.config)
    try:
        u = await authenticate(cfg, body.username, body.password)
    except (LdapError, LdapAuthFailed) as e:
        await audit("ldap.test_login", user, target_type="ldap", target_id=body.username,
                    detail={"ok": False, "error": str(e)})
        raise HTTPException(400, str(e)) from e
    out = _user_out(u, maps, cfg.default_role)
    await audit("ldap.test_login", user, target_type="ldap", target_id=body.username,
                detail={"ok": True, "role": out["role"]})
    return out
