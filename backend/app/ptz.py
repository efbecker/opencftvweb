"""Fachada de PTZ: tenta a API HTTP do fabricante e cai para ONVIF."""
from __future__ import annotations

from typing import Mapping

from .drivers import NotSupported, camera_ctx, get_driver, server_ctx
from .onvif import OnvifClient


def _use_onvif_first(row: Mapping) -> bool:
    # Câmera com endpoint ONVIF próprio (PTZ direto na câmera) ou driver genérico
    return bool(row.get("onvif_host")) or row["vendor"] == "generic"


def _onvif(row: Mapping) -> OnvifClient:
    srv = server_ctx(row)
    host = row.get("onvif_host") or srv.host
    port = row.get("onvif_port") or srv.onvif_port or (80 if row.get("onvif_host") else srv.api_port)
    return OnvifClient(host, port, srv.username, srv.password)


async def _onvif_profile(row: Mapping) -> tuple[OnvifClient, dict]:
    cli = _onvif(row)
    channel = 1 if row.get("onvif_host") else row["channel"]
    return cli, await cli.profile(row.get("onvif_profile"), channel)


async def _vendor(row: Mapping, method: str, *args):
    drv = get_driver(row["vendor"])
    return await getattr(drv, method)(server_ctx(row), camera_ctx(row), *args)


async def move(row: Mapping, pan: float, tilt: float, zoom: float) -> str:
    if not _use_onvif_first(row):
        try:
            await _vendor(row, "ptz_move", pan, tilt, zoom)
            return "vendor"
        except NotSupported:
            pass
    cli, prof = await _onvif_profile(row)
    await cli.continuous_move(prof["token"], pan, tilt, zoom)
    return "onvif"


async def stop(row: Mapping, pan: float = 0, tilt: float = 0, zoom: float = 0, focus: float = 0) -> None:
    if not _use_onvif_first(row):
        try:
            return await _vendor(row, "ptz_stop", pan, tilt, zoom, focus)
        except NotSupported:
            pass
    cli, prof = await _onvif_profile(row)
    if focus:
        return await cli.focus(prof["source"] or prof["token"], 0)
    await cli.stop(prof["token"])


async def focus(row: Mapping, speed: float) -> None:
    if not _use_onvif_first(row):
        try:
            return await _vendor(row, "ptz_focus", speed)
        except NotSupported:
            pass
    cli, prof = await _onvif_profile(row)
    await cli.focus(prof["source"] or prof["token"], speed)


async def presets(row: Mapping) -> list[dict]:
    if not _use_onvif_first(row):
        try:
            return await _vendor(row, "ptz_presets")
        except NotSupported:
            pass
    cli, prof = await _onvif_profile(row)
    return await cli.presets(prof["token"])


async def goto(row: Mapping, preset: str) -> None:
    if not _use_onvif_first(row):
        try:
            return await _vendor(row, "ptz_goto", preset)
        except NotSupported:
            pass
    cli, prof = await _onvif_profile(row)
    await cli.goto_preset(prof["token"], preset)
