"""Driver Digifort (VMS): lista de câmeras pela API HTTP e vídeo pelo servidor RTSP do Digifort.

Requisitos no Digifort:
- API HTTP habilitada (padrão: porta 8601) → informe em "Porta de controle / API".
- Servidor RTSP habilitado (Administração → Servidor RTSP) → informe em "Porta RTSP".
A porta 8600 é a do protocolo proprietário cliente/servidor do Digifort e não é usada aqui.
"""
from __future__ import annotations

import re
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
        cams = []
        for cam in root.iter("Camera"):
            name = (cam.findtext("Name") or "").strip()
            if name:
                cams.append((name, (cam.findtext("Description") or "").strip(), (cam.findtext("Model") or "").strip(),
                             [p.strip() for p in (cam.findtext("MediaProfiles") or "").split(",") if p.strip()]))
        # Canal estável: o número do nome ("CAMERA 52" -> 52) quando todos são distintos; senão, a ordem
        nums = [re.findall(r"\d+", n) for n, *_ in cams]
        flat = [int(x[-1]) for x in nums if x]
        use_num = len(flat) == len(cams) and len(set(flat)) == len(flat)
        out = []
        for i, (name, desc, model, profiles) in enumerate(cams, start=1):
            main, sub = self._paths(name, profiles)
            out.append({"channel": flat[i - 1] if use_num else i, "name": desc or name,
                        "main_path": main, "sub_path": sub,
                        "detail": f"{name} · {model or '—'} · perfis: {', '.join(profiles) or '—'}"})
        return out

    @staticmethod
    def _paths(name: str, profiles: list[str]) -> tuple[str, str]:
        """Main = perfil de gravação (maior qualidade); sub = perfil de visualização.

        O Digifort aceita Profile=Recording / Visualization (tipos padrão da câmera) ou
        Profile=Custom&CustomProfile=<nome> para perfis personalizados.
        """
        base = f"/Interface/Cameras/Media?Camera={quote(name, safe='')}"

        def kind(p: str) -> str:
            n = p.lower()
            if "grava" in n or "record" in n:
                return "Recording"
            if "visual" in n or "view" in n:
                return "Visualization"
            return ""

        kinds = {kind(p): p for p in profiles}
        custom = [p for p in profiles if not kind(p)]
        main = f"{base}&Profile=Recording" if "Recording" in kinds else base
        if "Visualization" in kinds:
            sub = f"{base}&Profile=Visualization"
        elif custom and len(profiles) > 1:
            # perfil personalizado (ex.: "Lr", "Mobile") costuma ser o de baixa resolução
            sub = f"{base}&Profile=Custom&CustomProfile={quote(custom[-1], safe='')}"
        else:
            sub = ""
        return main, sub
