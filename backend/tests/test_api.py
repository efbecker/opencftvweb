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

    fake = FakeGo2RTC()
    for mod in ("app.go2rtc", "app.routers.servers", "app.routers.cameras", "app.routers.stream",
                "app.routers.playback", "app.routers.system"):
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
