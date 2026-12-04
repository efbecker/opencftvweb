"""Integração com o go2rtc (media gateway) via API HTTP local."""
from __future__ import annotations

import logging
from typing import Mapping, Optional

import httpx

from .config import get_settings
from .drivers import camera_ctx, get_driver, server_ctx
from .drivers.base import ServerCtx

log = logging.getLogger("webcftv.go2rtc")


def stream_name(camera_id: int, quality: str) -> str:
    return f"cam{camera_id}_{'sub' if quality == 'sub' else 'main'}"


def playback_stream_name(session_id: str) -> str:
    return f"pb_{session_id.replace('-', '')}"


def build_source(srv: ServerCtx, url: str) -> str:
    """Converte a URL RTSP em uma fonte go2rtc conforme o transporte configurado.

    - TCP (padrão): cliente RTSP nativo do go2rtc (interleaved TCP, mais robusto em WAN/NAT).
    - UDP: via FFmpeg (`#input=rtsp/udp`), sem transcodificação.
    - Multicast: via FFmpeg com `-rtsp_transport udp_multicast`, republicado ao go2rtc.
    Conexão Externa (WAN/NAT) força TCP, pois UDP raramente atravessa NAT.
    """
    transport = srv.transport
    if srv.connection_mode == "external" and transport != "tcp":
        transport = "tcp"
    if not url.startswith(("rtsp://", "rtsps://")) or transport == "tcp":
        return url
    if transport == "udp":
        return f"ffmpeg:{url}#input=rtsp/udp#video=copy#audio=copy"
    # multicast
    return ("exec:ffmpeg -hide_banner -loglevel error -rtsp_transport udp_multicast -i "
            f"{url} -c copy -rtsp_transport tcp -f rtsp {{output}}")


def camera_source(row: Mapping, quality: str) -> str:
    srv = server_ctx(row)
    url = get_driver(srv.vendor).live_url(srv, camera_ctx(row), quality)
    return build_source(srv, url)


class Go2RTC:
    def __init__(self, base_url: Optional[str] = None):
        self._base = base_url

    @property
    def base(self) -> str:
        return (self._base or get_settings().go2rtc_url).rstrip("/")

    def client(self, timeout: float = 5.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base, timeout=timeout)

    async def list_streams(self) -> dict:
        async with self.client() as c:
            r = await c.get("/api/streams")
            r.raise_for_status()
            return r.json() or {}

    async def put_stream(self, name: str, src: str) -> None:
        async with self.client() as c:
            r = await c.put("/api/streams", params={"name": name, "src": src})
            if r.status_code >= 400:
                raise RuntimeError(f"go2rtc recusou o stream {name}: {r.text.strip()}")

    async def delete_stream(self, name: str) -> None:
        async with self.client() as c:
            await c.delete("/api/streams", params={"src": name})

    async def ensure_stream(self, name: str, src: str, existing: Optional[dict] = None,
                            force: bool = False) -> None:
        """Cria o stream se ainda não existir no go2rtc.

        O go2rtc mascara credenciais nas respostas da API, então não dá para
        comparar a fonte atual; alterações de servidor/câmera chamam com force=True.
        """
        if not force:
            if existing is None:
                try:
                    existing = await self.list_streams()
                except httpx.HTTPError:
                    existing = {}
            if name in existing:
                return
        await self.put_stream(name, src)

    async def frame_jpeg(self, name: str) -> bytes:
        async with self.client(timeout=10) as c:
            r = await c.get("/api/frame.jpeg", params={"src": name})
            r.raise_for_status()
            return r.content

    def ws_url(self, name: str) -> str:
        return self.base.replace("http", "ws", 1) + f"/api/ws?src={name}"


go2rtc = Go2RTC()
