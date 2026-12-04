"""Interface comum dos drivers de fabricante (NVR/DVR/VMS)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx


class NotSupported(Exception):
    """Funcionalidade não suportada por este driver."""


@dataclass
class ServerCtx:
    id: int
    name: str
    host: str
    api_port: int
    rtsp_port: int
    onvif_port: Optional[int]
    vendor: str
    username: str
    password: str
    transport: str = "tcp"
    connection_mode: str = "internal"
    timezone: str = "America/Sao_Paulo"

    @property
    def tz(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.timezone)
        except Exception:
            return ZoneInfo("UTC")

    def local(self, dt: datetime) -> datetime:
        """Converte um datetime (com tz) para o horário local do NVR, sem tzinfo."""
        return dt.astimezone(self.tz).replace(tzinfo=None)

    def from_local(self, dt: datetime) -> datetime:
        return dt.replace(tzinfo=self.tz)

    @property
    def api_base(self) -> str:
        scheme = "https" if self.api_port in (443, 8443) else "http"
        return f"{scheme}://{self.host}:{self.api_port}"

    def http(self, timeout: float = 8.0) -> httpx.AsyncClient:
        auth = httpx.DigestAuth(self.username, self.password) if self.username else None
        return httpx.AsyncClient(base_url=self.api_base, auth=auth, timeout=timeout, verify=False)

    def rtsp(self, path: str) -> str:
        """Monta a URL RTSP com credenciais. `path` pode ser caminho ou URL completa."""
        if path.startswith(("rtsp://", "rtsps://", "http://", "https://", "rtmp://")):
            if self.username and "@" not in path.split("//", 1)[1].split("/", 1)[0]:
                scheme, rest = path.split("//", 1)
                return f"{scheme}//{self._userinfo()}@{rest}"
            return path
        if not path.startswith("/"):
            path = "/" + path
        auth = f"{self._userinfo()}@" if self.username else ""
        return f"rtsp://{auth}{self.host}:{self.rtsp_port}{path}"

    def _userinfo(self) -> str:
        return f"{quote(self.username, safe='')}:{quote(self.password, safe='')}"


@dataclass
class CameraCtx:
    id: int
    channel: int
    name: str
    main_path: str = ""
    sub_path: str = ""


class Driver:
    vendor = "generic"
    label = "Genérico (RTSP/ONVIF)"
    supports_playback = False
    supports_discovery = True  # via ONVIF

    # ---------------- Ao vivo ----------------
    def live_path(self, cam: CameraCtx, quality: str) -> str:
        raise NotSupported("Fabricante Genérico sem URL RTSP: informe o caminho em Administração → Câmeras → Editar, "
                           "ou use Descobrir câmeras (ONVIF) ou outro fabricante no servidor")

    def live_url(self, srv: ServerCtx, cam: CameraCtx, quality: str) -> str:
        explicit = cam.sub_path if quality == "sub" else cam.main_path
        if quality == "sub" and not explicit:
            # Sem sub-stream configurado: tenta o padrão do fabricante, senão usa o principal
            try:
                explicit = self.live_path(cam, "sub")
            except NotSupported:
                explicit = cam.main_path
        if not explicit:
            explicit = self.live_path(cam, quality)
        return srv.rtsp(explicit)

    # ---------------- Descoberta ----------------
    async def discover(self, srv: ServerCtx) -> list[dict]:
        """Padrão: ONVIF (GetProfiles + GetStreamUri), um canal por fonte de vídeo."""
        from ..onvif import OnvifClient, OnvifError
        cli = OnvifClient(srv.host, srv.onvif_port or srv.api_port, srv.username, srv.password)
        try:
            return await cli.discover_channels()
        except (OnvifError, httpx.HTTPError) as e:
            raise NotSupported(f"ONVIF indisponível em {srv.host}:{srv.onvif_port or srv.api_port} ({e})") from e

    # ---------------- Gravações ----------------
    async def search(self, srv: ServerCtx, cam: CameraCtx, start: datetime, end: datetime) -> dict:
        """Retorna {"segments": [{"start","end"}], "events": [{"start","end","type"}]} em ISO-8601 UTC."""
        raise NotSupported("Busca de gravações não suportada para este fabricante")

    def playback_url(self, srv: ServerCtx, cam: CameraCtx, start: datetime, end: datetime) -> str:
        raise NotSupported("Playback não suportado para este fabricante")

    # ---------------- PTZ via API HTTP do fabricante ----------------
    # pan/tilt/zoom em [-1, 1]; levantam NotSupported para cair no ONVIF.
    async def ptz_move(self, srv: ServerCtx, cam: CameraCtx, pan: float, tilt: float, zoom: float) -> None:
        raise NotSupported

    async def ptz_stop(self, srv: ServerCtx, cam: CameraCtx, pan: float = 0, tilt: float = 0,
                       zoom: float = 0, focus: float = 0) -> None:
        """pan/tilt/zoom/focus: o último movimento (alguns fabricantes exigem o mesmo código no stop)."""
        raise NotSupported

    async def ptz_focus(self, srv: ServerCtx, cam: CameraCtx, speed: float) -> None:
        raise NotSupported

    async def ptz_presets(self, srv: ServerCtx, cam: CameraCtx) -> list[dict]:
        raise NotSupported

    async def ptz_goto(self, srv: ServerCtx, cam: CameraCtx, preset: str) -> None:
        raise NotSupported
