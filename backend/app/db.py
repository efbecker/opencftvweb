"""Pool de conexões asyncpg."""
from __future__ import annotations

import json
from typing import Optional

import asyncpg

from .config import get_settings

_pool: Optional[asyncpg.Pool] = None


async def _init_conn(conn: asyncpg.Connection) -> None:
    for t in ("json", "jsonb"):
        await conn.set_type_codec(t, encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def connect() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(get_settings().database_url, min_size=1, max_size=10,
                                          init=_init_conn)
    return _pool


async def close() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Pool do banco não inicializado")
    return _pool


async def apply_schema(path: str) -> None:
    with open(path, encoding="utf-8") as f:
        sql = f.read()
    async with pool().acquire() as conn:
        await conn.execute(sql)
