import pytest

from app.ldapauth import (LdapAuthFailed, LdapConfig, _server_parts, authenticate_sync, decide, insecure_servers,
                          lookup_sync, normalize_username)
from tests import ldapmock


def cfg(**kw):
    c = dict(servers=["ldaps://ad01"], bind_dn=ldapmock.SVC, bind_pw="Svc#123", user_base=ldapmock.BASE)
    c.update(kw)
    return LdapConfig(**c)


def test_server_parsing_and_insecure_warning():
    assert _server_parts("ad01.armazemdc.com.br") == ("ad01.armazemdc.com.br", 389, False)
    assert _server_parts("ldaps://ad01:3269") == ("ad01", 3269, True)
    c = LdapConfig(servers=["ad01", "ldaps://ad02"])
    assert insecure_servers(c) == ["ad01"]
    c.starttls = True
    assert insecure_servers(c) == []
    assert normalize_username("ARMAZEM\\joao.silva") == "joao.silva"


def test_authenticate_and_groups(monkeypatch):
    ldapmock.install(monkeypatch)
    u = authenticate_sync(cfg(), "ARMAZEM\\Joao.Silva", "Joao#123")
    assert u.username == "joao.silva" and u.display_name == "João Silva" and u.groups == [ldapmock.G_NOC]
    with pytest.raises(LdapAuthFailed):
        authenticate_sync(cfg(), "joao.silva", "errada")
    with pytest.raises(LdapAuthFailed):
        authenticate_sync(cfg(), "joao.silva", "")  # nunca faz bind anônimo
    with pytest.raises(LdapAuthFailed):
        authenticate_sync(cfg(), "ninguem", "x")
    # injeção no filtro é escapada
    with pytest.raises(LdapAuthFailed):
        authenticate_sync(cfg(), "*)(sAMAccountName=*", "x")
    assert lookup_sync(cfg(), "ana").groups == sorted([ldapmock.G_NOC, ldapmock.G_TI], key=str.lower)


def test_decide_highest_role_and_scope():
    maps = [{"group_dn": ldapmock.G_NOC, "role": "operator", "server_ids": [1], "group_ids": [7]},
            {"group_dn": ldapmock.G_TI.lower(), "role": "admin", "server_ids": [2], "group_ids": []}]
    d = decide([ldapmock.G_NOC, ldapmock.G_TI], maps, "deny")
    assert d.role == "admin" and d.server_ids == {1, 2} and d.group_ids == {7}
    assert decide([], maps, "deny").role is None
    d = decide([], maps, "viewer")
    assert d.role == "viewer" and d.by_default
