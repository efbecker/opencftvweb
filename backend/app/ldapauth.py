"""Autenticação por Active Directory / LDAP (ldap3, síncrono, executado em thread).

Fluxo de login de um usuário do AD:
  1. conecta no primeiro servidor que responder (failover na ordem cadastrada), com StartTLS/LDAPS;
  2. faz bind com a conta de serviço e busca o usuário pelo filtro ({username} escapado);
  3. faz bind com o DN do usuário e a senha digitada (senha vazia é recusada: evita bind anônimo);
  4. lê os grupos: memberOf direto e, se ligado, aninhados via LDAP_MATCHING_RULE_IN_CHAIN;
  5. o perfil vem do mapeamento grupo DN -> perfil (vale o mais alto); sem grupo mapeado, o perfil padrão.
"""
from __future__ import annotations

import asyncio
import re
import ssl
from dataclasses import dataclass, field
from typing import Callable, Optional

import ldap3
from ldap3.core.exceptions import LDAPException, LDAPKeyError, LDAPSocketOpenError, LDAPStartTLSError
from ldap3.utils.conv import escape_filter_chars

ROLE_RANK = {"viewer": 1, "operator": 2, "admin": 3}
IN_CHAIN = "1.2.840.113556.1.4.1941"
USER_ATTRS = ["sAMAccountName", "userPrincipalName", "displayName", "cn", "mail", "memberOf"]


class LdapError(Exception):
    """Falha de configuração/conexão (o AD não pôde ser consultado)."""


class LdapAuthFailed(Exception):
    """Usuário não encontrado ou senha incorreta."""


@dataclass
class LdapConfig:
    servers: list[str]
    starttls: bool = False
    verify_cert: bool = True
    ca_pem: str = ""
    bind_dn: str = ""
    bind_pw: str = ""
    user_base: str = ""
    user_filter: str = "(&(objectClass=user)(sAMAccountName={username}))"
    group_base: str = ""
    nested: bool = True
    timeout_s: int = 5
    default_role: str = "deny"
    enabled: bool = False


@dataclass
class LdapUser:
    dn: str
    username: str
    display_name: str
    email: str = ""
    groups: list[str] = field(default_factory=list)


@dataclass
class Decision:
    role: Optional[str]                 # None = acesso negado
    server_ids: set[int] = field(default_factory=set)
    group_ids: set[int] = field(default_factory=set)
    matched: list[str] = field(default_factory=list)
    by_default: bool = False


def parse_servers(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"[\n,;]+", text or "") if s.strip()]


def _server_parts(spec: str) -> tuple[str, int, bool]:
    m = re.match(r"^(?:(ldaps?)://)?([^/:\s]+)(?::(\d+))?/?$", spec.strip(), re.I)
    if not m:
        raise LdapError(f"Servidor inválido: {spec}")
    scheme = (m.group(1) or "ldap").lower()
    use_ssl = scheme == "ldaps"
    port = int(m.group(3) or (636 if use_ssl else 389))
    return m.group(2), port, use_ssl


def insecure_servers(cfg: LdapConfig) -> list[str]:
    """Servidores em que a senha trafegaria sem criptografia (ldap:// sem StartTLS)."""
    if cfg.starttls:
        return []
    out = []
    for s in cfg.servers:
        try:
            if not _server_parts(s)[2]:
                out.append(s)
        except LdapError:
            pass
    return out


def normalize_username(username: str) -> str:
    u = (username or "").strip()
    if "\\" in u:  # DOMINIO\\usuario
        u = u.split("\\", 1)[1]
    return u


def open_conn(cfg: LdapConfig, user: Optional[str], password: Optional[str]) -> tuple[ldap3.Connection, str]:
    """Abre e autentica uma conexão, tentando os servidores na ordem (failover só em erro de rede)."""
    if not cfg.servers:
        raise LdapError("Nenhum servidor LDAP configurado")
    tls = ldap3.Tls(validate=ssl.CERT_REQUIRED if cfg.verify_cert else ssl.CERT_NONE,
                    ca_certs_data=cfg.ca_pem.strip() or None)
    errors = []
    for spec in cfg.servers:
        host, port, use_ssl = _server_parts(spec)
        label = f"{'ldaps' if use_ssl else 'ldap'}://{host}:{port}"
        srv = ldap3.Server(host, port=port, use_ssl=use_ssl, tls=tls, get_info=ldap3.NONE,
                           connect_timeout=cfg.timeout_s)
        conn = ldap3.Connection(srv, user=user, password=password, authentication=ldap3.SIMPLE,
                                receive_timeout=cfg.timeout_s, raise_exceptions=False, auto_referrals=False)
        try:
            conn.open()
            if cfg.starttls and not use_ssl:
                if not conn.start_tls():
                    raise LDAPStartTLSError(conn.result.get("description") or "StartTLS recusado")
        except (LDAPSocketOpenError, LDAPStartTLSError, LDAPException, OSError) as e:
            errors.append(f"{label}: {e}")
            try:
                conn.unbind()
            except Exception:  # noqa: BLE001
                pass
            continue
        if not conn.bind():
            desc = conn.result.get("description") or "bind recusado"
            msg = conn.result.get("message") or ""
            conn.unbind()
            raise LdapAuthFailed(f"{label}: {desc} {msg}".strip())
        return conn, label
    raise LdapError("Nenhum servidor LDAP respondeu: " + " | ".join(errors))


# Ponto de troca para testes (ldap3 MOCK_SYNC)
CONNECT: Callable[[LdapConfig, Optional[str], Optional[str]], tuple[ldap3.Connection, str]] = open_conn


def _service(cfg: LdapConfig) -> tuple[ldap3.Connection, str]:
    if not cfg.bind_dn:
        raise LdapError("Informe a conta de serviço (bind DN ou UPN)")
    try:
        return CONNECT(cfg, cfg.bind_dn, cfg.bind_pw)
    except LdapAuthFailed as e:
        raise LdapError(f"A conta de serviço foi recusada pelo AD ({e})") from e


def _attr(entry, name: str) -> str:
    try:
        v = entry[name].value
    except (KeyError, IndexError, LDAPKeyError):
        return ""
    if isinstance(v, list):
        v = v[0] if v else ""
    return str(v or "")


def _find_user(conn: ldap3.Connection, cfg: LdapConfig, username: str):
    if "{username}" not in cfg.user_filter:
        raise LdapError("O filtro de usuário precisa conter {username}")
    flt = cfg.user_filter.replace("{username}", escape_filter_chars(username))
    ok = conn.search(cfg.user_base, flt, search_scope=ldap3.SUBTREE, attributes=USER_ATTRS, size_limit=2)
    if not ok and conn.result.get("result") not in (0, 4, 32):
        raise LdapError(f"Busca de usuário falhou: {conn.result.get('description')} {conn.result.get('message', '')}")
    entries = [e for e in conn.entries if e.entry_dn]
    if not entries:
        raise LdapAuthFailed("usuário não encontrado no AD")
    if len(entries) > 1:
        raise LdapError("O filtro encontrou mais de um usuário; ajuste o filtro de usuário")
    return entries[0]


def _groups(conn: ldap3.Connection, cfg: LdapConfig, entry) -> list[str]:
    try:
        direct = [str(g) for g in (entry["memberOf"].values or [])]
    except (KeyError, LDAPKeyError):
        direct = []
    groups = {g.lower(): g for g in direct}
    if cfg.nested and cfg.group_base:
        flt = f"(member:{IN_CHAIN}:={escape_filter_chars(entry.entry_dn)})"
        if conn.search(cfg.group_base, flt, search_scope=ldap3.SUBTREE, attributes=[]):
            for e in conn.entries:
                groups.setdefault(e.entry_dn.lower(), e.entry_dn)
    return sorted(groups.values(), key=str.lower)


def _to_user(entry, username: str, groups: list[str]) -> LdapUser:
    sam = _attr(entry, "sAMAccountName") or username
    return LdapUser(dn=entry.entry_dn, username=sam.lower(),
                    display_name=_attr(entry, "displayName") or _attr(entry, "cn") or sam,
                    email=_attr(entry, "mail"), groups=groups)


def lookup_sync(cfg: LdapConfig, username: str) -> LdapUser:
    """Dados e grupos de um usuário, sem a senha dele (usa a conta de serviço)."""
    username = normalize_username(username)
    conn, _ = _service(cfg)
    try:
        entry = _find_user(conn, cfg, username)
        return _to_user(entry, username, _groups(conn, cfg, entry))
    finally:
        conn.unbind()


def authenticate_sync(cfg: LdapConfig, username: str, password: str) -> LdapUser:
    username = normalize_username(username)
    if not username or not password:
        raise LdapAuthFailed("usuário e senha são obrigatórios")  # senha vazia = bind anônimo no AD
    conn, _ = _service(cfg)
    try:
        entry = _find_user(conn, cfg, username)
        user_conn, _ = CONNECT(cfg, entry.entry_dn, password)
        user_conn.unbind()
        return _to_user(entry, username, _groups(conn, cfg, entry))
    except LdapAuthFailed as e:
        raise LdapAuthFailed(f"usuário ou senha inválidos no AD ({e})") from e
    finally:
        conn.unbind()


def test_sync(cfg: LdapConfig) -> dict:
    conn, label = _service(cfg)
    try:
        who = conn.extend.standard.who_am_i() if conn.strategy.__class__.__name__ != "MockSyncStrategy" else cfg.bind_dn
        base_ok = conn.search(cfg.user_base, "(objectClass=*)", search_scope=ldap3.BASE, attributes=[]) \
            if cfg.user_base else None
        return {"server": label, "bound_as": str(who or cfg.bind_dn),
                "user_base_ok": bool(base_ok) if base_ok is not None else None,
                "tls": label.startswith("ldaps") or cfg.starttls}
    finally:
        conn.unbind()


def decide(groups: list[str], maps: list[dict], default_role: str) -> Decision:
    lower = {g.lower() for g in groups}
    d = Decision(role=None)
    for m in maps:
        if m["group_dn"].strip().lower() in lower:
            d.matched.append(m["group_dn"])
            if d.role is None or ROLE_RANK[m["role"]] > ROLE_RANK[d.role]:
                d.role = m["role"]
            d.server_ids |= set(m.get("server_ids") or [])
            d.group_ids |= set(m.get("group_ids") or [])
    if d.role is None and default_role in ROLE_RANK:
        d.role, d.by_default = default_role, True
    return d


async def lookup(cfg: LdapConfig, username: str) -> LdapUser:
    return await asyncio.to_thread(lookup_sync, cfg, username)


async def authenticate(cfg: LdapConfig, username: str, password: str) -> LdapUser:
    return await asyncio.to_thread(authenticate_sync, cfg, username, password)


async def test_connection(cfg: LdapConfig) -> dict:
    return await asyncio.to_thread(test_sync, cfg)
