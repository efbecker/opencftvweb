"""Testes de integração da API (requer PostgreSQL).

Defina WEBCFTV_TEST_DATABASE_URL apontando para um banco DESCARTÁVEL:
    WEBCFTV_TEST_DATABASE_URL=postgresql://webcftv:webcftv@127.0.0.1:5432/webcftv_test pytest
O go2rtc é substituído por um dublê em memória.
"""
import os

import pytest

DB = os.getenv("WEBCFTV_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB, reason="WEBCFTV_TEST_DATABASE_URL não definido")

H = {"X-WebCFTV": "1"}


@pytest.fixture(scope="module")
def client():
    os.environ["WEBCFTV_DATABASE_URL"] = DB
    import asyncio

    import asyncpg
    from fastapi.testclient import TestClient

    from app import go2rtc as g2
    from app.main import app
    from app.security import hash_password

    schema = os.path.join(os.path.dirname(__file__), "..", "..", "db", "schema.sql")

    async def reset():
        conn = await asyncpg.connect(DB)
        await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        await conn.execute("DROP TYPE IF EXISTS user_role, connection_mode, media_transport, server_status, export_status CASCADE")
        await conn.execute(open(schema, encoding="utf-8").read())
        await conn.execute("INSERT INTO users (username, password_hash, role) VALUES ('admin', $1, 'admin')",
                           hash_password("Admin@12345"))
        await conn.close()
    asyncio.run(reset())

    streams = {}

    class FakeGo2RTC:
        base = "http://fake"
        async def list_streams(self): return streams
        async def put_stream(self, name, src): streams[name] = src
        async def delete_stream(self, name): streams.pop(name, None)
        async def ensure_stream(self, name, src, existing=None, force=False): streams.setdefault(name, src)
        async def frame_jpeg(self, name): return b"\xff\xd8jpeg\xff\xd9"
        def ws_url(self, name): return "ws://127.0.0.1:9/api/ws"

    fake = FakeGo2RTC()
    for mod in ("app.go2rtc", "app.routers.servers", "app.routers.cameras", "app.routers.stream",
                "app.routers.playback", "app.routers.system", "app.routers.kiosk"):
        __import__(mod)
        import sys
        setattr(sys.modules[mod], "go2rtc", fake)
    g2.go2rtc = fake
    with TestClient(app, base_url="http://testserver") as c:
        c.fake_streams = streams
        yield c


def login(c, user, pw):
    c.cookies.clear()
    r = c.post("/api/auth/login", json={"username": user, "password": pw}, headers=H)
    assert r.status_code == 200, r.text


def test_auth_and_csrf(client):
    r = client.post("/api/auth/login", json={"username": "admin", "password": "x"}, headers=H)
    assert r.status_code == 401
    login(client, "admin", "Admin@12345")
    assert client.get("/api/auth/me").json()["role"] == "admin"
    # sem o cabeçalho anti-CSRF, mutações são recusadas
    assert client.post("/api/groups", json={"name": "x"}).status_code == 403


def test_full_flow_and_rbac(client):
    login(client, "admin", "Admin@12345")
    r = client.post("/api/servers", headers=H, json={
        "name": "CFTV03", "host": "192.168.10.251", "api_port": 8600, "vendor": "hikvision",
        "username": "admin", "password": "segredo"})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    sid2 = client.post("/api/servers", headers=H, json={"name": "OUTRO", "host": "10.0.0.2"}).json()["id"]
    assert "segredo" not in client.get("/api/servers").text
    gid = client.post("/api/groups", headers=H, json={"name": "Portaria"}).json()["id"]
    assert client.post("/api/cameras/bulk", headers=H, json={
        "server_id": sid, "group_id": gid, "channels": [{"channel": 1, "name": "Entrada"}, {"channel": 2, "name": "Pátio"}]
    }).json()["created"] == 2
    other = client.post("/api/cameras", headers=H, json={
        "server_id": sid2, "channel": 1, "name": "Restrita", "main_path": "/live"}).json()["id"]
    cams = [c["id"] for s in client.get("/api/tree").json() for c in s["cameras"]]
    assert len(cams) == 3
    assert client.post("/api/users", headers=H, json={
        "username": "op1", "password": "Operador@123", "role": "operator", "group_ids": [gid],
        "must_change_pw": False}).status_code == 201
    r = client.get(f"/api/stream/snapshot/{cams[0]}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert "cam%d_main" % cams[0] in client.fake_streams
    actions = [a["action"] for a in client.get("/api/audit").json()["items"]]
    assert {"server.create", "user.create", "snapshot", "login"} <= set(actions)

    # operador: só enxerga o grupo liberado
    login(client, "op1", "Operador@123")
    tree = client.get("/api/tree").json()
    names = [c["name"] for s in tree for c in s["cameras"]]
    assert sorted(names) == ["Entrada", "Pátio"]
    assert client.get(f"/api/stream/snapshot/{other}").status_code == 404
    assert client.post("/api/servers", headers=H, json={"name": "x", "host": "1.1.1.1"}).status_code == 403
    assert client.get("/api/audit").status_code == 403
    # layouts são por usuário
    r = client.post("/api/layouts", headers=H, json={"name": "Turno A", "grid": "1+5", "cells": cams[:2]})
    assert r.status_code == 201
    assert len(client.get("/api/layouts").json()) == 1


def test_websocket_requires_auth(client):
    from starlette.websockets import WebSocketDisconnect
    client.cookies.clear()
    with client.websocket_connect("/api/stream/ws?camera=1") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 4401


def test_camera_without_rtsp_url_reports_clearly(client):
    from starlette.websockets import WebSocketDisconnect
    login(client, "admin", "Admin@12345")
    sid = client.post("/api/servers", headers=H, json={"name": "GEN", "host": "10.9.9.9"}).json()["id"]
    cid = client.post("/api/cameras", headers=H, json={"server_id": sid, "channel": 1, "name": "Sem URL"}).json()["id"]
    r = client.post(f"/api/cameras/{cid}/probe", headers=H).json()
    assert r["main"]["ok"] is False and "URL RTSP" in r["main"]["error"]
    assert client.get(f"/api/stream/snapshot/{cid}").status_code == 400
    with client.websocket_connect(f"/api/stream/ws?camera={cid}") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 4404


def test_kiosk_links(client):
    from starlette.websockets import WebSocketDisconnect
    login(client, "admin", "Admin@12345")
    sid = client.post("/api/servers", headers=H, json={"name": "KSK", "host": "10.7.7.7", "vendor": "hikvision"}).json()["id"]
    client.post("/api/cameras/bulk", headers=H, json={
        "server_id": sid, "channels": [{"channel": 1, "name": "Doca"}, {"channel": 2, "name": "Cofre"}]})
    cams = {c["name"]: c["id"] for s in client.get("/api/tree").json() for c in s["cameras"]}
    lid = client.post("/api/layouts", headers=H, json={"name": "Parede", "grid": "2x2",
                                                       "cells": [cams["Doca"], None]}).json()["id"]
    assert any(l["id"] == lid for l in client.get("/api/kiosk/layouts").json())
    r = client.post("/api/kiosk/links", headers=H, json={"name": "TV NOC", "layout_ids": [lid]})
    assert r.status_code == 200, r.text
    kid, url = r.json()["id"], r.json()["url"]
    token = url.split("#", 1)[1]
    assert "/kiosk.html#" in url and len(token) >= 40
    assert token not in client.get("/api/kiosk/links").text
    assert client.get(f"/api/kiosk/links/{kid}/url").json()["url"] == url
    assert client.post("/api/kiosk/links", headers=H, json={
        "name": "x", "layout_ids": [lid], "allowed_cidrs": ["999.1.1.1"]}).status_code == 422

    client.cookies.clear()  # o quiosque não usa a sessão de ninguém
    assert client.post("/api/kiosk/session", json={"token": "x" * 43}).status_code == 401
    s = client.post("/api/kiosk/session", json={"token": token}).json()["session"]
    auth = {"Authorization": f"Bearer {s}"}
    cfg = client.get("/api/kiosk/config", headers=auth).json()
    assert cfg["fit"] == "cover" and cfg["layouts"][0]["cells"][0]["name"] == "Doca"
    assert cfg["layouts"][0]["cells"][1] is None
    # sessão de quiosque não abre a API normal
    assert client.get("/api/tree", headers=auth).status_code == 401
    # câmera fora do layout: negada
    with client.websocket_connect(f"/api/stream/ws?camera={cams['Cofre']}&kt={s}") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 4403
    # câmera do layout: autorizada (o dublê do go2rtc não aceita WS => 4502, depois da autorização)
    with client.websocket_connect(f"/api/stream/ws?camera={cams['Doca']}&kt={s}") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 4502

    login(client, "admin", "Admin@12345")
    assert client.post(f"/api/kiosk/links/{kid}/revoke", headers=H).status_code == 200
    actions = [a["action"] for a in client.get("/api/audit").json()["items"]]
    assert {"kiosk.create", "kiosk.access", "kiosk.revoke"} <= set(actions)
    client.cookies.clear()
    assert client.get("/api/kiosk/config", headers=auth).status_code == 401
    assert client.post("/api/kiosk/session", json={"token": token}).status_code == 403

    # restrição por IP (o cliente de teste não tem IP => recusado)
    login(client, "admin", "Admin@12345")
    url2 = client.post("/api/kiosk/links", headers=H, json={
        "name": "TV 2", "layout_ids": [lid], "allowed_cidrs": ["10.20.0.0/24"]}).json()["url"]
    client.cookies.clear()
    assert client.post("/api/kiosk/session", json={"token": url2.split("#")[1]}).status_code == 403


def test_tls_upload_flow(client, monkeypatch):
    from app.routers import tls as tls_router
    from tests.test_tls import make_chain
    calls = []

    async def fake_helper(action, **payload):
        calls.append((action, payload))
        if payload.get("domain") == "falha.armazem.cloud":
            raise tls_router.HelperError("configtest do Apache falhou: teste")
        return "ok"
    monkeypatch.setattr(tls_router, "run_helper", fake_helper)

    login(client, "admin", "Admin@12345")
    assert client.get("/api/system/tls").json()["active"] is False
    leaf, key, ca = make_chain()
    bad = client.post("/api/system/tls", headers=H, json={"domain": "cftv.outro.com", "certificate": leaf,
                                                          "private_key": key})
    assert bad.status_code == 400 and "não cobre" in bad.json()["detail"] and not calls
    r = client.post("/api/system/tls", headers=H, json={"domain": "cftv.armazem.cloud", "certificate": leaf,
                                                        "private_key": key, "chain": ca})
    assert r.status_code == 200, r.text
    st = client.get("/api/system/tls").json()
    assert st["active"] and st["domain"] == "cftv.armazem.cloud" and st["chain_count"] == 2
    assert st["uploaded_by"] == "admin" and "fullchain_pem" not in st and "key_enc" not in st
    assert calls[-1][0] == "apply" and "PRIVATE KEY" in calls[-1][1]["key"]

    # falha no Apache: o certificado anterior continua valendo no banco
    r = client.post("/api/system/tls", headers=H, json={"domain": "falha.armazem.cloud", "certificate": leaf,
                                                        "private_key": key})
    assert r.status_code == 502 and "configtest" in r.json()["detail"]
    assert client.get("/api/system/tls").json()["domain"] == "cftv.armazem.cloud"

    assert client.post("/api/system/tls/reapply", headers=H).status_code == 200
    assert client.delete("/api/system/tls", headers=H).status_code == 200
    assert calls[-1][0] == "reset" and client.get("/api/system/tls").json()["active"] is False
    actions = {a["action"] for a in client.get("/api/audit").json()["items"]}
    assert {"tls.apply", "tls.apply_failed", "tls.reapply", "tls.remove"} <= actions

    login(client, "op1", "Operador@123")
    assert client.get("/api/system/tls").status_code == 403


def test_ldap_login_flow(client, monkeypatch):
    from tests import ldapmock
    ldapmock.install(monkeypatch)
    login(client, "admin", "Admin@12345")
    gid = client.post("/api/groups", headers=H, json={"name": "Docas AD"}).json()["id"]
    cfg = ldapmock.config()
    cfg["maps"][0]["group_ids"] = [gid]
    r = client.put("/api/ldap", headers=H, json=cfg)
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["bind_password_set"] and "Svc#123" not in r.text and len(st["maps"]) == 2

    # senha da conta de serviço "mantida" quando não reenviada
    cfg2 = dict(cfg, bind_password=None, timeout_s=7)
    assert client.put("/api/ldap", headers=H, json=cfg2).json()["bind_password_set"]
    assert client.post("/api/ldap/test", headers=H, json={}).json()["server"] == "ldaps://fake-ad:636"
    look = client.post("/api/ldap/lookup", headers=H, json={"username": "ana"}).json()
    assert look["role"] == "admin" and {g["role"] for g in look["groups"]} == {"operator", "admin"}
    assert client.post("/api/ldap/test-login", headers=H, json={"username": "ana", "password": "x"}).status_code == 400
    assert client.post("/api/ldap/test", headers=H,
                       json={"config": dict(cfg, servers="down.example")}).status_code == 400

    # login de usuário do AD: provisionado como operador com o escopo do grupo mapeado
    client.cookies.clear()
    r = client.post("/api/auth/login", headers=H, json={"username": "ARMAZEM\\joao.silva", "password": "Joao#123"})
    assert r.status_code == 200, r.text
    me = client.get("/api/auth/me").json()
    assert me["username"] == "joao.silva" and me["role"] == "operator" and me["auth_source"] == "ldap"
    assert client.post("/api/auth/password", headers=H, json={"current_password": "Joao#123",
                                                              "new_password": "Nova#Senha123"}).status_code == 400
    # senha errada e usuário sem grupo mapeado
    client.cookies.clear()
    assert client.post("/api/auth/login", headers=H, json={"username": "joao.silva", "password": "x"}).status_code == 401
    r = client.post("/api/auth/login", headers=H, json={"username": "semgrupo", "password": "Sem#1234"})
    assert r.status_code == 403 and "grupo" in r.json()["detail"]
    # o admin local continua local mesmo existindo "admin" no AD com outra senha
    assert client.post("/api/auth/login", headers=H, json={"username": "admin", "password": "Outra#123"}).status_code == 401
    login(client, "admin", "Admin@12345")
    users = {u["username"]: u for u in client.get("/api/users").json()}
    assert users["joao.silva"]["auth_source"] == "ldap" and users["joao.silva"]["group_ids"] == [gid]
    assert users["admin"]["auth_source"] == "local"
    uid = users["joao.silva"]["id"]
    assert client.put(f"/api/users/{uid}", headers=H, json={"password": "Qualquer#123"}).status_code == 400

    # usuário do AD desativado no WebCFTV não entra
    client.put(f"/api/users/{uid}", headers=H, json={"is_active": False})
    client.cookies.clear()
    assert client.post("/api/auth/login", headers=H, json={"username": "joao.silva", "password": "Joao#123"}).status_code == 403
    # AD fora do ar: 503 claro; usuário local segue entrando
    login(client, "admin", "Admin@12345")
    client.put("/api/ldap", headers=H, json=dict(cfg, servers="down.example", bind_password=None))
    client.cookies.clear()
    assert client.post("/api/auth/login", headers=H, json={"username": "ana", "password": "Ana#1234"}).status_code == 503
    login(client, "admin", "Admin@12345")
    actions = [a for a in client.get("/api/audit").json()["items"]]
    kinds = {a["action"] for a in actions}
    assert {"ldap.update", "ldap.test_login", "login", "login_failed"} <= kinds
    assert any(a["action"] == "login" and (a.get("detail") or {}).get("method") == "ldap" for a in actions)
    client.put("/api/ldap", headers=H, json=dict(cfg, enabled=False, bind_password=None))


def test_user_password_source(client, monkeypatch):
    from tests import ldapmock
    ldapmock.install(monkeypatch)
    login(client, "admin", "Admin@12345")
    assert client.put("/api/ldap", headers=H, json=ldapmock.config()).status_code == 200
    gid = client.post("/api/groups", headers=H, json={"name": "Pré-cadastro"}).json()["id"]
    # local exige senha; AD não
    assert client.post("/api/users", headers=H, json={"username": "loc1", "role": "viewer"}).status_code == 400
    r = client.post("/api/users", headers=H, json={"username": "semgrupo", "auth_source": "ldap", "role": "viewer",
                                                   "role_from_groups": False, "group_ids": [gid]})
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    u = {x["username"]: x for x in client.get("/api/users").json()}["semgrupo"]
    assert u["auth_source"] == "ldap" and u["role_from_groups"] is False and not u["must_change_pw"]

    # sem grupo mapeado no AD, mas pré-cadastrado com perfil fixo: entra como visualizador com o escopo definido
    client.cookies.clear()
    assert client.post("/api/auth/login", headers=H, json={"username": "semgrupo", "password": "x"}).status_code == 401
    assert client.post("/api/auth/login", headers=H, json={"username": "semgrupo", "password": "Sem#1234"}).status_code == 200
    me = client.get("/api/auth/me").json()
    assert me["role"] == "viewer" and me["auth_source"] == "ldap"
    login(client, "admin", "Admin@12345")
    u = {x["username"]: x for x in client.get("/api/users").json()}["semgrupo"]
    assert u["group_ids"] == [gid]

    # passa a seguir os grupos do AD: sem grupo mapeado => negado
    client.put(f"/api/users/{uid}", headers=H, json={"role_from_groups": True})
    client.cookies.clear()
    assert client.post("/api/auth/login", headers=H, json={"username": "semgrupo", "password": "Sem#1234"}).status_code == 403

    # converter AD -> Local exige senha; depois entra com a senha local
    login(client, "admin", "Admin@12345")
    assert client.put(f"/api/users/{uid}", headers=H, json={"auth_source": "local"}).status_code == 400
    assert client.put(f"/api/users/{uid}", headers=H, json={"auth_source": "local", "password": "Local#Senha1",
                                                            "must_change_pw": False}).status_code == 200
    client.cookies.clear()
    assert client.post("/api/auth/login", headers=H, json={"username": "semgrupo", "password": "Local#Senha1"}).status_code == 200
    # e de volta para AD: a senha local deixa de valer
    login(client, "admin", "Admin@12345")
    assert client.put(f"/api/users/{uid}", headers=H, json={"auth_source": "ldap", "role_from_groups": False}).status_code == 200
    client.cookies.clear()
    assert client.post("/api/auth/login", headers=H, json={"username": "semgrupo", "password": "Local#Senha1"}).status_code == 401
    assert client.post("/api/auth/login", headers=H, json={"username": "semgrupo", "password": "Sem#1234"}).status_code == 200
    login(client, "admin", "Admin@12345")
    me_id = client.get("/api/auth/me").json()["id"]
    assert client.put(f"/api/users/{me_id}", headers=H, json={"auth_source": "ldap"}).status_code == 400
    client.put("/api/ldap", headers=H, json=dict(ldapmock.config(), enabled=False, bind_password=None))
