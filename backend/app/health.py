"""Healthcheck de servidores CFTV: TCP connect + RTSP OPTIONS."""
from __future__ import annotations

import asyncio
import time
from typing import Mapping

from .config import get_settings


async def _tcp_rtt(host: str, port: int, timeout: float) -> float:
    t0 = time.perf_counter()
    _, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    rtt = (time.perf_counter() - t0) * 1000
    w.close()
    try:
        await w.wait_closed()
    except Exception:
        pass
    return rtt


async def _rtsp_options(host: str, port: int, timeout: float) -> float:
    """Envia RTSP OPTIONS (não exige autenticação na maioria dos equipamentos)."""
    t0 = time.perf_counter()
    r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    try:
        w.write(f"OPTIONS rtsp://{host}:{port}/ RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: WebCFTV-Health\r\n\r\n".encode())
        await w.drain()
        line = await asyncio.wait_for(r.readline(), timeout)
        if not line.startswith(b"RTSP/1."):
            raise ConnectionError("resposta não-RTSP")
        return (time.perf_counter() - t0) * 1000
    finally:
        w.close()


async def check_server(row: Mapping) -> dict:
    """Retorna {status, latency_ms, detail}."""
    s = get_settings()
    host, timeout = row["host"], s.health_timeout_s
    warn = s.latency_warn_ms_external if row.get("connection_mode") == "external" else s.latency_warn_ms_internal
    detail = []
    latency = None
    rtsp_ok = False
    try:
        latency = await _rtsp_options(host, row["rtsp_port"], timeout)
        rtsp_ok = True
        detail.append("RTSP ok")
    except Exception:  # noqa: BLE001
        try:
            latency = await _tcp_rtt(host, row["rtsp_port"], timeout)
            detail.append(f"porta {row['rtsp_port']} aberta, mas NÃO respondeu como RTSP (porta errada ou servidor RTSP desligado?)")
        except Exception:
            detail.append(f"porta RTSP {row['rtsp_port']} fechada")
    try:
        api_rtt = await _tcp_rtt(host, row["api_port"], timeout)
        detail.append("API ok")
        latency = api_rtt if latency is None else min(latency, api_rtt)
    except Exception as e:  # noqa: BLE001
        detail.append(f"porta API {row['api_port']} fechada ({type(e).__name__})")
    if latency is None:
        status = "offline"
    elif not rtsp_ok:
        status = "degraded"
    elif latency > warn:
        status = "high_latency"
    else:
        status = "online"
    return {"status": status, "latency_ms": None if latency is None else int(round(latency)),
            "detail": ", ".join(detail)}


async def check_and_store(conn, row: Mapping) -> dict:
    res = await check_server(row)
    changed = res["status"] != row.get("status")
    await conn.execute(
        """UPDATE servers SET status=$2, latency_ms=$3, last_check_at=now(),
                  last_status_change = CASE WHEN $4 THEN now() ELSE last_status_change END
           WHERE id=$1""", row["id"], res["status"], res["latency_ms"], changed)
    if changed:
        await conn.execute("INSERT INTO server_status_log (server_id, status, latency_ms, detail) VALUES ($1,$2,$3,$4)",
                           row["id"], res["status"], res["latency_ms"], res["detail"])
    return res
