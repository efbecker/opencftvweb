"""Descoberta: ONVIF (GetProfiles/GetStreamUri), Digifort e WS-Discovery."""
import asyncio
import socket

import httpx
import pytest

from app import onvif, wsdiscovery
from app.drivers import get_driver
from app.drivers.base import ServerCtx


def srv(**kw):
    base = dict(id=1, name="CFTV03", host="192.168.10.251", api_port=80, rtsp_port=554, onvif_port=None,
                vendor="generic", username="admin", password="x")
    base.update(kw)
    return ServerCtx(**base)


ENV = '<?xml version="1.0"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" ' \
      'xmlns:tt="http://www.onvif.org/ver10/schema" xmlns:trt="http://www.onvif.org/ver10/media/wsdl" ' \
      'xmlns:tds="http://www.onvif.org/ver10/device/wsdl"><s:Body>{}</s:Body></s:Envelope>'

CAPS = ENV.format('<tds:GetCapabilitiesResponse><tds:Capabilities>'
                  '<tt:Media><tt:XAddr>http://10.0.0.9/onvif/Media</tt:XAddr></tt:Media>'
                  '<tt:PTZ><tt:XAddr>http://10.0.0.9/onvif/PTZ</tt:XAddr></tt:PTZ>'
                  '</tds:Capabilities></tds:GetCapabilitiesResponse>')


def _profile(token, name, src, ptz=False):
    return (f'<trt:Profiles token="{token}"><tt:Name>{name}</tt:Name>'
            f'<tt:VideoSourceConfiguration token="v{src}"><tt:SourceToken>src{src}</tt:SourceToken></tt:VideoSourceConfiguration>'
            + ('<tt:PTZConfiguration token="p"/>' if ptz else '') + '</trt:Profiles>')


PROFILES = ENV.format('<trt:GetProfilesResponse>' + _profile("m1", "Portaria", 1) + _profile("s1", "Portaria_sub", 1)
                      + _profile("m2", "Doca", 2, ptz=True) + '</trt:GetProfilesResponse>')


def uri(token):
    return ENV.format(f'<trt:GetStreamUriResponse><trt:MediaUri><tt:Uri>rtsp://10.0.0.9:554/{token}?a=1</tt:Uri>'
                      '</trt:MediaUri></trt:GetStreamUriResponse>')


@pytest.mark.asyncio
async def test_onvif_discovery_groups_by_source(monkeypatch):
    onvif._CACHE.clear()

    def handler(req):
        body = req.content.decode()
        if "GetCapabilities" in body:
            return httpx.Response(200, text=CAPS)
        if "GetProfiles" in body:
            assert req.url.host == "192.168.10.251"  # XAddr interno reescrito para o host configurado
            return httpx.Response(200, text=PROFILES)
        tok = body.split("<trt:ProfileToken>")[1].split("<")[0]
        return httpx.Response(200, text=uri(tok))

    real = httpx.AsyncClient
    monkeypatch.setattr(onvif.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    chans = await get_driver("generic").discover(srv())
    assert len(chans) == 2
    assert chans[0]["main_path"] == "rtsp://192.168.10.251:554/m1?a=1"
    assert chans[0]["sub_path"] == "rtsp://192.168.10.251:554/s1?a=1"
    assert chans[0]["onvif_profile"] == "m1" and not chans[0]["has_ptz"]
    assert chans[1]["sub_path"] == "" and chans[1]["has_ptz"]


def test_fix_host_strips_credentials():
    c = onvif.OnvifClient("cftv.local", 80, "", "")
    assert c._fix_host("rtsp://u:p@192.168.0.5:8554/live") == "rtsp://cftv.local:8554/live"
    assert c._fix_host("rtsp://192.168.0.5/live") == "rtsp://cftv.local/live"


@pytest.mark.asyncio
async def test_digifort_discovery(monkeypatch):
    xml = b"""<?xml version="1.0"?><Response><Code>0</Code><Message>OK</Message><Data><Cameras><Count>2</Count>
      <Camera><Name>0001</Name><Description>Portaria Norte</Description><Model>Uniview</Model>
      <MediaProfiles>Gravacao,Visualizacao,Lr</MediaProfiles></Camera>
      <Camera><Name>Doca 2</Name><Description></Description><MediaProfiles>Padrao</MediaProfiles></Camera>
      </Cameras></Data></Response>"""
    seen = {}

    def handler(req):
        seen.update(dict(req.url.params))
        return httpx.Response(200, content=xml)

    monkeypatch.setattr(ServerCtx, "http", lambda self, timeout=8.0: httpx.AsyncClient(
        base_url=self.api_base, transport=httpx.MockTransport(handler)))
    chans = await get_driver("digifort").discover(srv(vendor="digifort", api_port=8601))
    assert seen["AuthUser"] == "admin" and seen["ResponseFormat"] == "XML"
    assert chans[0]["name"] == "Portaria Norte"
    assert chans[0]["main_path"] == "/Interface/Cameras/Media?Camera=0001&Profile=Recording"
    assert chans[0]["sub_path"].endswith("Camera=0001&Profile=Visualization")
    assert chans[1]["main_path"] == "/Interface/Cameras/Media?Camera=Doca%202" and chans[1]["sub_path"] == ""
    assert [c["channel"] for c in chans] == [1, 2]  # números do nome (0001, 2)
    # URL final com credenciais
    from app.drivers import camera_ctx
    cam = camera_ctx({"id": 1, "channel": 1, "name": "x", "main_path": chans[0]["main_path"]})
    assert get_driver("digifort").live_url(srv(vendor="digifort"), cam, "main") == \
        "rtsp://admin:x@192.168.10.251:554/Interface/Cameras/Media?Camera=0001&Profile=Recording"


@pytest.mark.asyncio
async def test_digifort_real_response_format(monkeypatch):
    # formato exato retornado por um Digifort em produção (resumido)
    xml = ('<?xml version="1.0" encoding="UTF-8" ?><Response><Code>0</Code><Message>OK</Message><Data><Cameras>'
           '<Count>2</Count><Camera><Name>CAMERA 52</Name><Description>RECEPÇÃO BALCÃO ATENDIMENTO</Description>'
           '<Model>Pelco Sarix IM10C10</Model><DeviceType>1</DeviceType><MediaProfiles>Gravacao,Visualizacao'
           '</MediaProfiles></Camera><Camera><Name>CAMERA 97</Name><Description>SPEED DOME</Description>'
           '<Model>Intelbras Cam 18X IP LT</Model><DeviceType>1</DeviceType><MediaProfiles>Gravacao,Visualizacao'
           '</MediaProfiles></Camera></Cameras></Data></Response>').encode("utf-8")
    monkeypatch.setattr(ServerCtx, "http", lambda self, timeout=8.0: httpx.AsyncClient(
        base_url=self.api_base, transport=httpx.MockTransport(lambda req: httpx.Response(200, content=xml))))
    chans = await get_driver("digifort").discover(srv(vendor="digifort", api_port=8601))
    assert [(c["channel"], c["name"]) for c in chans] == [(52, "RECEPÇÃO BALCÃO ATENDIMENTO"), (97, "SPEED DOME")]
    assert chans[0]["main_path"] == "/Interface/Cameras/Media?Camera=CAMERA%2052&Profile=Recording"
    assert chans[0]["sub_path"] == "/Interface/Cameras/Media?Camera=CAMERA%2052&Profile=Visualization"


MATCH = b"""<?xml version="1.0"?><e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope"
 xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"><e:Body><d:ProbeMatches><d:ProbeMatch>
 <d:Scopes>onvif://www.onvif.org/name/HIKVISION%20DS-7616 onvif://www.onvif.org/hardware/DS-7616NI onvif://www.onvif.org/type/video_encoder</d:Scopes>
 <d:XAddrs>http://127.0.0.1:8000/onvif/device_service http://[fe80::1]/onvif/device_service</d:XAddrs>
 </d:ProbeMatch></d:ProbeMatches></e:Body></e:Envelope>"""


def test_parse_probe_match():
    r = wsdiscovery.parse_probe_match(MATCH, "127.0.0.1")
    assert r["port"] == 8000 and r["name"] == "HIKVISION DS-7616" and r["vendor"] == "hikvision"
    assert wsdiscovery.parse_probe_match(b"lixo", "1.2.3.4") is None


@pytest.mark.asyncio
async def test_unicast_scan_loopback():
    # responde a Probes em 127.0.0.1:3702 como uma câmera faria
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("127.0.0.1", 3702))
    except OSError:
        pytest.skip("porta 3702 ocupada")
    s.setblocking(False)
    loop = asyncio.get_running_loop()

    async def responder():
        data, addr = await loop.sock_recvfrom(s, 65535)
        assert b"Probe" in data
        await loop.sock_sendto(s, MATCH, addr)

    task = asyncio.create_task(responder())
    found = await wsdiscovery.scan("127.0.0.1/32", timeout=0.5)
    await task
    s.close()
    assert [f["ip"] for f in found] == ["127.0.0.1"]


@pytest.mark.asyncio
async def test_scan_rejects_large_range():
    with pytest.raises(ValueError):
        await wsdiscovery.scan("10.0.0.0/16")
