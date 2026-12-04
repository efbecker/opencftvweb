"""Driver Digifort (VMS): lista de câmeras pela API HTTP e vídeo pelo servidor RTSP do Digifort.

Requisitos no Digifort:
- API HTTP habilitada (padrão: porta 8601) → informe em "Porta de controle / API".
- Servidor RTSP habilitado (Administração → Servidor RTSP) → informe em "Porta RTSP".
A porta 8600 é a do protocolo proprietário cliente/servidor do Digifort e não é usada aqui.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from urllib.parse import quote

from .base import CameraCtx, Driver, NotSupported, ServerCtx


class DigifortDriver(Driver):
    vendor = "digifort"
    label = "Digifort (API HTTP + RTSP)"
    supports_playback = False
    supports_discovery = True

    def live_path(self, cam: CameraCtx, quality: str) -> str:
        # Sem perfil explícito o Digifort usa o perfil de visualização padrão da câmera.
        # O cadastro da câmera guarda o nome original do Digifort em main_path na descoberta.
        return f"/Interface/Cameras/Media?Camera={quote(cam.name, safe='')}"

    async def discover(self, srv: ServerCtx) -> list[dict]:
        params = {"ResponseFormat": "XML"}
        if srv.username:
            params.update(AuthUser=srv.username, AuthPass=srv.password)
        async with srv.http() as c:
            r = await c.get("/Interface/Cameras/GetCameras", params=params)
        if r.status_code == 404:
            raise NotSupported("API HTTP do Digifort não encontrada nesta porta (o padrão é 8601)")
        r.raise_for_status()
        root = ET.fromstring(r.content)
        code = root.findtext("Code")
        if code not in (None, "0"):
            raise NotSupported(f"Digifort recusou a listagem: {root.findtext('Message') or code}")
        out = []
        for i, cam in enumerate(root.iter("Camera"), start=1):
            name = (cam.findtext("Name") or "").strip()
            if not name:
                continue
            desc = (cam.findtext("Description") or "").strip()
            profiles = [p.strip() for p in (cam.findtext("MediaProfiles") or "").split(",") if p.strip()]
            q = quote(name, safe="")
            main = f"/Interface/Cameras/Media?Camera={q}"
            sub = ""
            if len(profiles) > 1:
                # perfis personalizados: o último costuma ser o de menor resolução (ex.: "Lr", "Mobile")
                sub = f"/Interface/Cameras/Media?Camera={q}&Profile=Custom&CustomProfile={quote(profiles[-1], safe='')}"
            out.append({"channel": i, "name": desc or name, "main_path": main, "sub_path": sub,
                        "detail": f"{name} · {cam.findtext('Model') or ''} · perfis: {', '.join(profiles) or '—'}"})
        return out
