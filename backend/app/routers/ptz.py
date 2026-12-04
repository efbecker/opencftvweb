"""Controle PTZ (pan/tilt/zoom, foco e presets)."""
from __future__ import annotations

from typing import Literal, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import ptz
from ..acl import get_camera_for_user
from ..audit import audit
from ..drivers import NotSupported
from ..onvif import OnvifError
from ..security import CurrentUser, require

router = APIRouter(prefix="/api/cameras/{camera_id}/ptz", tags=["ptz"])


class PtzIn(BaseModel):
    action: Literal["move", "stop", "focus", "preset"]
    pan: float = Field(default=0, ge=-1, le=1)
    tilt: float = Field(default=0, ge=-1, le=1)
    zoom: float = Field(default=0, ge=-1, le=1)
    focus: float = Field(default=0, ge=-1, le=1)
    preset: Optional[str] = Field(default=None, max_length=64)


async def _cam(user: CurrentUser, camera_id: int) -> dict:
    cam = await get_camera_for_user(user, camera_id)
    if not cam["has_ptz"]:
        raise HTTPException(400, "Câmera sem PTZ habilitado")
    return cam


def _err(e: Exception) -> HTTPException:
    if isinstance(e, NotSupported):
        return HTTPException(501, "PTZ não suportado por este equipamento")
    if isinstance(e, OnvifError):
        return HTTPException(502, str(e))
    if isinstance(e, httpx.HTTPError):
        return HTTPException(502, f"Equipamento não respondeu: {type(e).__name__}")
    if isinstance(e, ValueError):
        return HTTPException(400, str(e))
    return HTTPException(500, "Falha no comando PTZ")


@router.post("")
async def command(camera_id: int, body: PtzIn, user: CurrentUser = Depends(require("ptz"))):
    cam = await _cam(user, camera_id)
    try:
        if body.action == "move":
            via = await ptz.move(cam, body.pan, body.tilt, body.zoom)
            await audit("ptz.move", user, target_type="camera", target_id=camera_id,
                        detail={"pan": body.pan, "tilt": body.tilt, "zoom": body.zoom, "via": via})
        elif body.action == "stop":
            await ptz.stop(cam, body.pan, body.tilt, body.zoom, body.focus)
        elif body.action == "focus":
            await ptz.focus(cam, body.focus)
            await audit("ptz.focus", user, target_type="camera", target_id=camera_id, detail={"focus": body.focus})
        elif body.action == "preset":
            if not body.preset:
                raise HTTPException(400, "Preset não informado")
            await ptz.goto(cam, body.preset)
            await audit("ptz.preset", user, target_type="camera", target_id=camera_id, detail={"preset": body.preset})
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise _err(e) from e
    return {"ok": True}


@router.get("/presets")
async def presets(camera_id: int, user: CurrentUser = Depends(require("ptz"))):
    cam = await _cam(user, camera_id)
    try:
        return await ptz.presets(cam)
    except Exception as e:  # noqa: BLE001
        raise _err(e) from e
