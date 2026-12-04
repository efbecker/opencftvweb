"""Registro de drivers por fabricante."""
from __future__ import annotations

from typing import Mapping

from .. import security
from .base import CameraCtx, Driver, NotSupported, ServerCtx
from .dahua import DahuaDriver
from .digifort import DigifortDriver
from .hikvision import HikvisionDriver

DRIVERS: dict[str, Driver] = {d.vendor: d for d in (Driver(), HikvisionDriver(), DahuaDriver(), DigifortDriver())}


def get_driver(vendor: str) -> Driver:
    return DRIVERS.get(vendor, DRIVERS["generic"])


def server_ctx(row: Mapping) -> ServerCtx:
    """Constrói o contexto a partir de uma linha de servers (ou do JOIN de acl.get_camera_for_user)."""
    return ServerCtx(
        id=row.get("server_id", row.get("id")),
        name=row.get("server_name", row.get("name")),
        host=row["host"], api_port=row["api_port"], rtsp_port=row["rtsp_port"],
        onvif_port=row.get("server_onvif_port", row.get("onvif_port")),
        vendor=row["vendor"],
        username=security.decrypt(row.get("username_enc")),
        password=security.decrypt(row.get("password_enc")),
        transport=row.get("transport") or "tcp",
        connection_mode=row.get("connection_mode") or "internal",
        timezone=row.get("timezone") or "America/Sao_Paulo",
    )


def camera_ctx(row: Mapping) -> CameraCtx:
    return CameraCtx(id=row["id"], channel=row["channel"], name=row["name"],
                     main_path=row.get("main_path") or "", sub_path=row.get("sub_path") or "")


__all__ = ["DRIVERS", "get_driver", "server_ctx", "camera_ctx", "NotSupported", "ServerCtx", "CameraCtx"]
