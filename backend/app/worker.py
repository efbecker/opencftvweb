"""Worker em background (serviço systemd separado da API):

- healthcheck contínuo dos servidores CFTV;
- sincronização dos streams com o go2rtc (pré-registro das câmeras);
- processamento das exportações .mp4 (FFmpeg);
- limpeza de sessões, playbacks expirados, exportações antigas e auditoria.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import time

from . import db
from .config import get_settings
from .drivers import NotSupported, camera_ctx, get_driver, server_ctx
from .go2rtc import camera_source, go2rtc, playback_stream_name, stream_name
from .health import check_and_store

log = logging.getLogger("webcftv.worker")

CAMERA_JOIN = """SELECT c.*, s.name AS server_name, s.host, s.api_port, s.rtsp_port, s.onvif_port AS server_onvif_port,
       s.vendor, s.username_enc, s.password_enc, s.transport::text AS transport, s.timezone,
       s.connection_mode::text AS connection_mode
FROM cameras c JOIN servers s ON s.id=c.server_id"""


async def health_loop(stop: asyncio.Event) -> None:
    s = get_settings()
    sem = asyncio.Semaphore(32)

    async def one(row):
        async with sem, db.pool().acquire() as conn:
            try:
                await check_and_store(conn, row)
            except Exception:  # noqa: BLE001
                log.exception("healthcheck falhou para %s", row["name"])

    while not stop.is_set():
        rows = await db.pool().fetch("SELECT *, status::text AS status, connection_mode::text AS connection_mode "
                                     "FROM servers WHERE enabled")
        await asyncio.gather(*(one(r) for r in rows))
        try:
            await asyncio.wait_for(stop.wait(), s.health_interval_s)
        except asyncio.TimeoutError:
            pass


async def go2rtc_sync_loop(stop: asyncio.Event) -> None:
    """Garante que os streams das câmeras existam no go2rtc (ex.: após reinício)."""
    while not stop.is_set():
        try:
            existing = await go2rtc.list_streams()
            rows = await db.pool().fetch(CAMERA_JOIN + " WHERE c.enabled AND s.enabled AND s.auto_login")
            for r in rows:
                for q in ("sub", "main"):
                    try:
                        await go2rtc.ensure_stream(stream_name(r["id"], q), camera_source(r, q), existing)
                    except NotSupported:
                        pass
                    except Exception as e:  # noqa: BLE001
                        log.warning("go2rtc sync câmera %s/%s: %s", r["id"], q, e)
        except Exception as e:  # noqa: BLE001
            log.warning("go2rtc indisponível para sincronização: %s", e)
        try:
            await asyncio.wait_for(stop.wait(), 60)
        except asyncio.TimeoutError:
            pass


async def run_export(row) -> None:
    s = get_settings()
    eid = str(row["id"])
    cam = await db.pool().fetchrow(CAMERA_JOIN + " WHERE c.id=$1", row["camera_id"])
    if not cam:
        raise RuntimeError("câmera removida")
    srv = server_ctx(cam)
    url = get_driver(cam["vendor"]).playback_url(srv, camera_ctx(cam), row["starts_at"], row["ends_at"])
    os.makedirs(s.export_dir, exist_ok=True)
    out = os.path.join(s.export_dir, f"{eid}.mp4")
    tmp = out + ".part.mp4"
    duration = (row["ends_at"] - row["starts_at"]).total_seconds()
    cmd = [s.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-rtsp_transport", "tcp",
           "-timeout", "15000000", "-i", url, "-t", str(int(duration)), "-map", "0:v:0", "-map", "0:a?",
           "-c", "copy", "-movflags", "+faststart", tmp]
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL,
                                                stderr=asyncio.subprocess.PIPE)
    try:
        # gravações via RTSP chegam em tempo real: dá margem de 50% + 2 min
        _, err = await asyncio.wait_for(proc.communicate(), timeout=duration * 1.5 + 120)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError("tempo limite excedido ao baixar a gravação")
    if proc.returncode != 0 or not os.path.exists(tmp) or os.path.getsize(tmp) < 1024:
        msg = (err or b"").decode(errors="replace").replace(url, "<url>")[-500:]
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError(f"ffmpeg falhou: {msg or proc.returncode}")
    os.replace(tmp, out)
    os.chmod(out, 0o640)
    await db.pool().execute(
        "UPDATE exports SET status='done', file_path=$2, file_size=$3, finished_at=now() WHERE id=$1",
        row["id"], out, os.path.getsize(out))


async def export_loop(stop: asyncio.Event) -> None:
    await db.pool().execute("UPDATE exports SET status='pending' WHERE status='running'")  # retomada após crash
    running: set[asyncio.Task] = set()
    while not stop.is_set():
        if len(running) < 2:
            row = await db.pool().fetchrow(
                """UPDATE exports SET status='running' WHERE id = (
                       SELECT id FROM exports WHERE status='pending' ORDER BY created_at
                       FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *""")
            if row:
                async def job(r=row):
                    try:
                        await run_export(r)
                        log.info("exportação %s concluída", r["id"])
                    except Exception as e:  # noqa: BLE001
                        log.warning("exportação %s falhou: %s", r["id"], e)
                        await db.pool().execute(
                            "UPDATE exports SET status='failed', error=$2, finished_at=now() WHERE id=$1",
                            r["id"], str(e)[:1000])
                t = asyncio.create_task(job())
                running.add(t)
                t.add_done_callback(running.discard)
                continue
        try:
            await asyncio.wait_for(stop.wait(), 3)
        except asyncio.TimeoutError:
            pass


async def cleanup_loop(stop: asyncio.Event) -> None:
    s = get_settings()
    while not stop.is_set():
        try:
            p = db.pool()
            await p.execute("DELETE FROM sessions WHERE expires_at < now()")
            await p.execute("DELETE FROM login_attempts WHERE created_at < now() - interval '7 days'")
            await p.execute("DELETE FROM audit_log WHERE created_at < now() - make_interval(days => $1)",
                            s.audit_retention_days)
            await p.execute("DELETE FROM server_status_log WHERE created_at < now() - interval '90 days'")
            for r in await p.fetch("DELETE FROM playback_sessions WHERE expires_at < now() RETURNING id"):
                try:
                    await go2rtc.delete_stream(playback_stream_name(str(r["id"])))
                except Exception:  # noqa: BLE001
                    pass
            old = await p.fetch(
                """UPDATE exports SET status='expired' WHERE status='done'
                   AND finished_at < now() - make_interval(hours => $1) RETURNING file_path""",
                s.export_retention_h)
            for r in old:
                if r["file_path"] and os.path.exists(r["file_path"]):
                    os.remove(r["file_path"])
            # arquivos .part órfãos
            if os.path.isdir(s.export_dir):
                for f in os.listdir(s.export_dir):
                    fp = os.path.join(s.export_dir, f)
                    if f.endswith(".part.mp4") and time.time() - os.path.getmtime(fp) > 6 * 3600:
                        os.remove(fp)
        except Exception:  # noqa: BLE001
            log.exception("falha na limpeza")
        try:
            await asyncio.wait_for(stop.wait(), 300)
        except asyncio.TimeoutError:
            pass


async def main() -> None:
    logging.basicConfig(level=os.getenv("WEBCFTV_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    get_settings()
    await db.connect()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    log.info("worker iniciado")
    await asyncio.gather(health_loop(stop), go2rtc_sync_loop(stop), export_loop(stop), cleanup_loop(stop))
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
