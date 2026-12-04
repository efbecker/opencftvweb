"""Cliente ONVIF mínimo (SOAP + WS-Security UsernameToken digest) para PTZ e foco.

Implementado direto com httpx para evitar dependências pesadas (zeep/onvif-zeep).
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import httpx

NS = {
    "s": "http://www.w3.org/2003/05/soap-envelope",
    "tds": "http://www.onvif.org/ver10/device/wsdl",
    "trt": "http://www.onvif.org/ver10/media/wsdl",
    "tptz": "http://www.onvif.org/ver20/ptz/wsdl",
    "timg": "http://www.onvif.org/ver20/imaging/wsdl",
    "tt": "http://www.onvif.org/ver10/schema",
}


class OnvifError(Exception):
    pass


def _security_header(user: str, password: str) -> str:
    if not user:
        return ""
    nonce = os.urandom(16)
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()
    return f"""<s:Header><Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">
<UsernameToken><Username>{_esc(user)}</Username>
<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</Password>
<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{base64.b64encode(nonce).decode()}</Nonce>
<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">{created}</Created>
</UsernameToken></Security></s:Header>"""


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


@dataclass
class _Caps:
    media: str
    ptz: Optional[str]
    imaging: Optional[str]
    profiles: list[dict] = field(default_factory=list)
    fetched: float = field(default_factory=time.time)


# Cache de capacidades por endpoint (evita GetCapabilities/GetProfiles a cada comando)
_CACHE: dict[str, _Caps] = {}
_CACHE_TTL = 600


class OnvifClient:
    def __init__(self, host: str, port: int, user: str, password: str):
        self.host, self.port, self.user, self.password = host, port, user, password
        self.device_url = f"http://{host}:{port}/onvif/device_service"

    async def _call(self, url: str, body: str) -> ET.Element:
        env = (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="{NS["s"]}" '
               f'xmlns:tt="{NS["tt"]}">{_security_header(self.user, self.password)}<s:Body>{body}</s:Body></s:Envelope>')
        # Alguns equipamentos retornam XAddr com IP interno; reescreve para o host configurado (NAT)
        url = re.sub(r"^(https?://)[^/]+", rf"\g<1>{self.host}:{self.port}", url)
        async with httpx.AsyncClient(timeout=6, verify=False) as c:
            r = await c.post(url, content=env.encode(),
                             headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError as e:
            raise OnvifError(f"Resposta ONVIF inválida (HTTP {r.status_code})") from e
        fault = root.find(".//s:Fault", NS)
        if fault is not None or r.status_code >= 400:
            reason = "".join(fault.itertext()).strip() if fault is not None else r.text[:200]
            raise OnvifError(f"Falha ONVIF: {reason or r.status_code}")
        return root

    async def caps(self) -> _Caps:
        key = f"{self.host}:{self.port}:{self.user}"
        c = _CACHE.get(key)
        if c and time.time() - c.fetched < _CACHE_TTL:
            return c
        root = await self._call(self.device_url,
                                '<tds:GetCapabilities xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
                                '<tds:Category>All</tds:Category></tds:GetCapabilities>')

        def xaddr(tag: str) -> Optional[str]:
            el = root.find(f".//tt:{tag}/tt:XAddr", NS)
            return el.text.strip() if el is not None and el.text else None

        media = xaddr("Media") or self.device_url
        caps = _Caps(media=media, ptz=xaddr("PTZ"), imaging=xaddr("Imaging"))
        prof = await self._call(media, '<trt:GetProfiles xmlns:trt="http://www.onvif.org/ver10/media/wsdl"/>')
        for p in prof.findall(".//trt:Profiles", NS):
            src = p.find(".//tt:VideoSourceConfiguration/tt:SourceToken", NS)
            caps.profiles.append({
                "token": p.get("token"),
                "name": (p.findtext("tt:Name", default="", namespaces=NS) or ""),
                "source": src.text if src is not None else None,
                "has_ptz": p.find("tt:PTZConfiguration", NS) is not None,
            })
        _CACHE[key] = caps
        return caps

    async def profile(self, token: Optional[str], channel: int = 1) -> dict:
        caps = await self.caps()
        if not caps.profiles:
            raise OnvifError("Nenhum perfil ONVIF encontrado")
        if token:
            for p in caps.profiles:
                if p["token"] == token:
                    return p
            raise OnvifError(f"Perfil ONVIF '{token}' não encontrado")
        # Heurística para NVRs: um perfil principal por canal, na ordem dos canais
        sources: list[str] = []
        for p in caps.profiles:
            if p["source"] and p["source"] not in sources:
                sources.append(p["source"])
        if len(sources) >= channel:
            wanted = sources[channel - 1]
            for p in caps.profiles:
                if p["source"] == wanted:
                    return p
        return caps.profiles[0]

    async def stream_uri(self, token: str) -> str:
        caps = await self.caps()
        root = await self._call(caps.media, f"""<trt:GetStreamUri xmlns:trt="{NS['trt']}">
<trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport><tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>
<trt:ProfileToken>{_esc(token)}</trt:ProfileToken></trt:GetStreamUri>""")
        uri = root.find(".//tt:Uri", NS)
        if uri is None or not uri.text:
            raise OnvifError(f"Sem URI RTSP para o perfil {token}")
        return uri.text.strip()

    async def discover_channels(self) -> list[dict]:
        """Agrupa os perfis por fonte de vídeo (canal): 1º perfil = main, 2º = sub."""
        caps = await self.caps()
        by_source: dict[str, list[dict]] = {}
        for p in caps.profiles:
            by_source.setdefault(p["source"] or p["token"], []).append(p)
        out = []
        for idx, (_src, profs) in enumerate(by_source.items(), start=1):
            main = profs[0]
            sub = profs[1] if len(profs) > 1 else None
            main_uri = await self.stream_uri(main["token"])
            sub_uri = await self.stream_uri(sub["token"]) if sub else ""
            out.append({"channel": idx, "name": main["name"] or f"Canal {idx}",
                        "main_path": self._fix_host(main_uri), "sub_path": self._fix_host(sub_uri) if sub_uri else "",
                        "has_ptz": any(p["has_ptz"] for p in profs), "onvif_profile": main["token"]})
        return out

    def _fix_host(self, uri: str) -> str:
        """Remove credenciais e troca o host pelo configurado (equipamentos atrás de NAT/VPN
        costumam anunciar o IP interno). A porta anunciada é mantida."""
        m = re.match(r"^(rtsps?://)(?:[^@/]*@)?([^/:]+|\[[^\]]+\])(:\d+)?(.*)$", uri)
        if not m:
            return uri
        return f"{m.group(1)}{self.host}{m.group(3) or ''}{m.group(4)}"

    async def _ptz_url(self) -> str:
        caps = await self.caps()
        if not caps.ptz:
            raise OnvifError("Dispositivo sem serviço PTZ ONVIF")
        return caps.ptz

    async def continuous_move(self, token: str, pan: float, tilt: float, zoom: float) -> None:
        url = await self._ptz_url()
        await self._call(url, f"""<tptz:ContinuousMove xmlns:tptz="{NS['tptz']}">
<tptz:ProfileToken>{_esc(token)}</tptz:ProfileToken>
<tptz:Velocity><tt:PanTilt x="{pan:.2f}" y="{tilt:.2f}"/><tt:Zoom x="{zoom:.2f}"/></tptz:Velocity>
</tptz:ContinuousMove>""")

    async def stop(self, token: str) -> None:
        url = await self._ptz_url()
        await self._call(url, f"""<tptz:Stop xmlns:tptz="{NS['tptz']}"><tptz:ProfileToken>{_esc(token)}</tptz:ProfileToken>
<tptz:PanTilt>true</tptz:PanTilt><tptz:Zoom>true</tptz:Zoom></tptz:Stop>""")

    async def presets(self, token: str) -> list[dict]:
        url = await self._ptz_url()
        root = await self._call(url, f'<tptz:GetPresets xmlns:tptz="{NS["tptz"]}"><tptz:ProfileToken>'
                                     f'{_esc(token)}</tptz:ProfileToken></tptz:GetPresets>')
        return [{"token": p.get("token"), "name": p.findtext("tt:Name", default="", namespaces=NS) or p.get("token")}
                for p in root.findall(".//tptz:Preset", NS)]

    async def goto_preset(self, token: str, preset: str) -> None:
        url = await self._ptz_url()
        await self._call(url, f"""<tptz:GotoPreset xmlns:tptz="{NS['tptz']}"><tptz:ProfileToken>{_esc(token)}</tptz:ProfileToken>
<tptz:PresetToken>{_esc(preset)}</tptz:PresetToken></tptz:GotoPreset>""")

    async def focus(self, source_token: str, speed: float) -> None:
        caps = await self.caps()
        if not caps.imaging:
            raise OnvifError("Dispositivo sem serviço Imaging ONVIF (foco)")
        if speed == 0:
            await self._call(caps.imaging, f'<timg:Stop xmlns:timg="{NS["timg"]}"><timg:VideoSourceToken>'
                                           f'{_esc(source_token)}</timg:VideoSourceToken></timg:Stop>')
            return
        await self._call(caps.imaging, f"""<timg:Move xmlns:timg="{NS['timg']}">
<timg:VideoSourceToken>{_esc(source_token)}</timg:VideoSourceToken>
<timg:Focus><tt:Continuous><tt:Speed>{speed:.2f}</tt:Speed></tt:Continuous></timg:Focus></timg:Move>""")
