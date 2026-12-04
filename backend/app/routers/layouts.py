"""Layouts de Matriz Virtual salvos por operador."""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..audit import audit
from ..security import CurrentUser, require

router = APIRouter(prefix="/api/layouts", tags=["layouts"])
GRIDS = Literal["1x1", "2x2", "3x3", "4x4", "1+5", "1+7"]


class LayoutIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    grid: GRIDS = "2x2"
    cells: list[Optional[int]] = Field(default_factory=list, max_length=16)
    rotation_s: int = Field(default=0, ge=0, le=3600)
    is_default: bool = False


@router.get("")
async def list_layouts(user: CurrentUser = Depends(require("layouts"))):
    rows = await db.pool().fetch(
        "SELECT id, name, grid, cells, rotation_s, is_default, updated_at FROM layouts WHERE user_id=$1 ORDER BY name",
        user.id)
    return [dict(r) for r in rows]


async def _clear_default(conn, user_id: int, keep: int | None = None):
    await conn.execute("UPDATE layouts SET is_default=FALSE WHERE user_id=$1 AND id IS DISTINCT FROM $2",
                       user_id, keep)


@router.post("", status_code=201)
async def create_layout(body: LayoutIn, user: CurrentUser = Depends(require("layouts"))):
    async with db.pool().acquire() as conn, conn.transaction():
        lid = await conn.fetchval(
            """INSERT INTO layouts (user_id, name, grid, cells, rotation_s, is_default) VALUES ($1,$2,$3,$4,$5,$6)
               ON CONFLICT (user_id, name) DO UPDATE SET grid=EXCLUDED.grid, cells=EXCLUDED.cells,
                   rotation_s=EXCLUDED.rotation_s, is_default=EXCLUDED.is_default
               RETURNING id""", user.id, body.name, body.grid, body.cells, body.rotation_s, body.is_default)
        if body.is_default:
            await _clear_default(conn, user.id, lid)
    await audit("layout.save", user, target_type="layout", target_id=lid, detail={"name": body.name})
    return {"id": lid}


@router.put("/{lid}")
async def update_layout(lid: int, body: LayoutIn, user: CurrentUser = Depends(require("layouts"))):
    async with db.pool().acquire() as conn, conn.transaction():
        r = await conn.execute(
            """UPDATE layouts SET name=$3, grid=$4, cells=$5, rotation_s=$6, is_default=$7
               WHERE id=$1 AND user_id=$2""", lid, user.id, body.name, body.grid, body.cells, body.rotation_s,
            body.is_default)
        if r.endswith("0"):
            raise HTTPException(404, "Layout não encontrado")
        if body.is_default:
            await _clear_default(conn, user.id, lid)
    return {"ok": True}


@router.delete("/{lid}")
async def delete_layout(lid: int, user: CurrentUser = Depends(require("layouts"))):
    r = await db.pool().execute("DELETE FROM layouts WHERE id=$1 AND user_id=$2", lid, user.id)
    if r.endswith("0"):
        raise HTTPException(404, "Layout não encontrado")
    await audit("layout.delete", user, target_type="layout", target_id=lid)
    return {"ok": True}
