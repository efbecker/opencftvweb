"""Testes unitários (sem banco, sem rede)."""
from datetime import datetime, timezone

import httpx
import pytest

from app import security
from app.drivers import get_driver
from app.drivers.base import CameraCtx, NotSupported, ServerCtx
from app.go2rtc import build_source, playback_stream_name, stream_name
from app.onvif import _security_header


def srv(**kw):
    base = dict(id=1, name="CFTV03", host="192.168.10.251", api_port=80, rtsp_port=554, onvif_port=None,
                vendor="hikvision", username="admin", password="p@ss:w/rd", timezone="America/Sao_Paulo")
    base.update(kw)
    return ServerCtx(**base)


CAM = CameraCtx(id=7, channel=3, name="Portaria")


# ---------------------------------------------------------------- segurança
def test_password_hash_roundtrip():
    h = security.hash_password("Senha@Forte1")
    assert h.startswith("$argon2id$")
    assert security.verify_password("Senha@Forte1", h)
    assert not security.verify_password("errada", h)
    assert not security.verify_password("qualquer", None)


def test_password_strength():
    with pytest.raises(Exception):
        security.validate_password_strength("curta")
    with pytest.raises(Exception):
        security.validate_password_strength("somenteminusculas")
    security.validate_password_strength("Operador@123")


def test_fernet_roundtrip():
    enc = security.encrypt("segredo")
    assert enc and "segredo" not in enc
    assert security.decrypt(enc) == "segredo"
    assert security.encrypt("") is None
    assert security.decrypt("lixo") == ""


def test_permissions_matrix():
    assert "ptz" in security.PERMISSIONS["operator"]
    assert "ptz" not in security.PERMISSIONS["viewer"]
    assert "servers.manage" not in security.PERMISSIONS["operator"]
    assert security.PERMISSIONS["viewer"] <= security.PERMISSIONS["operator"] <= security.PERMISSIONS["admin"]


# ---------------------------------------------------------------- drivers
def test_hikvision_live_urls_and_credential_escaping():
    d = get_driver("hikvision")
    assert d.live_url(srv(), CAM, "main") == "rtsp://admin:p%40ss%3Aw%2Frd@192.168.10.251:554/Streaming/Channels/301"
    assert d.live_url(srv(), CAM, "sub").endswith("/Streaming/Channels/302")


def test_dahua_live_urls():
    d = get_driver("dahua")
    assert d.live_url(srv(vendor="dahua"), CAM, "sub").endswith("/cam/realmonitor?channel=3&subtype=1")


def test_custom_paths_override_vendor_default():
    cam = CameraCtx(id=1, channel=1, name="x", main_path="rtsp://10.0.0.5:8554/live", sub_path="")
    d = get_driver("generic")
    assert d.live_url(srv(vendor="generic"), cam, "main") == "rtsp://admin:p%40ss%3Aw%2Frd@10.0.0.5:8554/live"
    # sem sub-stream configurado no genérico: usa o principal
    assert d.live_url(srv(vendor="generic"), cam, "sub").endswith("10.0.0.5:8554/live")
    with pytest.raises(NotSupported):
        d.live_url(srv(vendor="generic"), CameraCtx(id=2, channel=1, name="y"), "main")


def test_playback_urls_use_nvr_local_time():
    start = datetime(2026, 12, 4, 13, 0, 0, tzinfo=timezone.utc)  # 10:00 em São Paulo
    end = datetime(2026, 12, 4, 14, 0, 0, tzinfo=timezone.utc)
    hik = get_driver("hikvision").playback_url(srv(), CAM, start, end)
    assert "/Streaming/tracks/301?starttime=20261204T100000Z&endtime=20261204T110000Z" in hik
    dah = get_driver("dahua").playback_url(srv(vendor="dahua"), CAM, start, end)
    assert "/cam/playback?channel=3&starttime=2026_12_04_10_00_00&endtime=2026_12_04_11_00_00" in dah


def _mock_http(handler):
    def http(self, timeout=8.0):
        return httpx.AsyncClient(base_url=self.api_base, transport=httpx.MockTransport(handler))
    return http


@pytest.mark.asyncio
async def test_hikvision_search_parses_isapi(monkeypatch):
    xml = b"""<?xml version="1.0"?><CMSearchResult xmlns="http://www.hikvision.com/ver20/XMLSchema">
      <responseStatusStrg>OK</responseStatusStrg><matchList>
      <searchMatchItem><timeSpan><startTime>2026-12-04T08:00:00Z</startTime><endTime>2026-12-04T09:30:00Z</endTime></timeSpan></searchMatchItem>
      </matchList></CMSearchResult>"""
    monkeypatch.setattr(ServerCtx, "http", _mock_http(lambda req: httpx.Response(200, content=xml)))
    res = await get_driver("hikvision").search(srv(), CAM, datetime(2026, 12, 4, tzinfo=timezone.utc),
                                               datetime(2026, 12, 5, tzinfo=timezone.utc))
    assert res["segments"] == [{"start": "2026-12-04T11:00:00+00:00", "end": "2026-12-04T12:30:00+00:00"}]
    assert res["events"][0]["type"] == "motion"


@pytest.mark.asyncio
async def test_dahua_search_parses_mediafilefind(monkeypatch):
    def handler(req):
        a = req.url.params.get("action")
        if a == "factory.create":
            return httpx.Response(200, text="result=12345\r\n")
        if a == "findNextFile":
            return httpx.Response(200, text="found=1\r\nitems[0].StartTime=2026-12-04 08:00:00\r\n"
                                            "items[0].EndTime=2026-12-04 08:10:00\r\nitems[0].Events[0]=VideoMotion\r\n")
        return httpx.Response(200, text="OK\r\n")
    monkeypatch.setattr(ServerCtx, "http", _mock_http(handler))
    res = await get_driver("dahua").search(srv(vendor="dahua"), CAM, datetime(2026, 12, 4, tzinfo=timezone.utc),
                                           datetime(2026, 12, 5, tzinfo=timezone.utc))
    assert res["segments"][0]["start"] == "2026-12-04T11:00:00+00:00"
    assert res["events"] and res["events"][0]["type"] == "motion"


def test_dahua_ptz_codes():
    from app.drivers.dahua import DahuaDriver
    assert DahuaDriver._code(1, 1, 0, 0)[0] == "RightUp"
    assert DahuaDriver._code(-0.5, 0, 0, 0) == ("Left", 4)
    assert DahuaDriver._code(0, 0, 1, 0)[0] == "ZoomTele"
    assert DahuaDriver._code(0, 0, 0, -1)[0] == "FocusNear"


# ---------------------------------------------------------------- go2rtc
def test_build_source_by_transport():
    url = "rtsp://u:p@h:554/x"
    assert build_source(srv(transport="tcp"), url) == url
    assert build_source(srv(transport="udp"), url) == f"ffmpeg:{url}#input=rtsp/udp#video=copy#audio=copy"
    mc = build_source(srv(transport="multicast"), url)
    assert mc.startswith("exec:ffmpeg") and "udp_multicast" in mc and "{output}" in mc
    # conexão externa força TCP
    assert build_source(srv(transport="udp", connection_mode="external"), url) == url


def test_stream_names():
    assert stream_name(5, "sub") == "cam5_sub"
    assert stream_name(5, "main") == "cam5_main"
    assert playback_stream_name("1234-abcd") == "pb_1234abcd"


def test_onvif_security_header():
    hdr = _security_header("admin", "senha")
    assert "PasswordDigest" in hdr and "<Username>admin</Username>" in hdr and "senha" not in hdr
    assert _security_header("", "") == ""
