"""Driver Dahua / Intelbras (CGI HTTP API) - NVR/DVR/XVR e câmeras IP."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from .base import CameraCtx, Driver, NotSupported, ServerCtx


def _kv(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


class DahuaDriver(Driver):
    vendor = "dahua"
    label = "Dahua / Intelbras (CGI)"
    supports_playback = True
    supports_discovery = True

    def live_path(self, cam: CameraCtx, quality: str) -> str:
        return f"/cam/realmonitor?channel={cam.channel}&subtype={1 if quality == 'sub' else 0}"

    async def discover(self, srv: ServerCtx) -> list[dict]:
        async with srv.http() as c:
            r = await c.get("/cgi-bin/configManager.cgi", params={"action": "getConfig", "name": "ChannelTitle"})
            if r.status_code != 200:
                raise NotSupported(f"O equipamento respondeu HTTP {r.status_code} na listagem de canais")
            out = []
            for k, v in _kv(r.text).items():
                m = re.match(r"table\.ChannelTitle\[(\d+)\]\.Name$", k)
                if m:
                    out.append({"channel": int(m.group(1)) + 1, "name": v or f"Canal {int(m.group(1)) + 1}"})
            return sorted(out, key=lambda x: x["channel"])

    def _parse(self, srv: ServerCtx, s: str) -> str:
        local = datetime.strptime(s.strip(), "%Y-%m-%d %H:%M:%S")
        return srv.from_local(local).astimezone(timezone.utc).isoformat()

    async def search(self, srv: ServerCtx, cam: CameraCtx, start: datetime, end: datetime) -> dict:
        fmt = "%Y-%m-%d %H:%M:%S"
        segments, events = [], []
        async with srv.http(timeout=15) as c:
            r = await c.get("/cgi-bin/mediaFileFind.cgi", params={"action": "factory.create"})
            r.raise_for_status()
            obj = _kv(r.text).get("result")
            if not obj:
                raise NotSupported("mediaFileFind indisponível neste equipamento")
            try:
                r = await c.get("/cgi-bin/mediaFileFind.cgi", params={
                    "action": "findFile", "object": obj, "condition.Channel": cam.channel,
                    "condition.StartTime": srv.local(start).strftime(fmt),
                    "condition.EndTime": srv.local(end).strftime(fmt),
                    "condition.Types[0]": "dav"})
                r.raise_for_status()
                for _ in range(50):  # até 5000 arquivos
                    r = await c.get("/cgi-bin/mediaFileFind.cgi",
                                    params={"action": "findNextFile", "object": obj, "count": 100})
                    kv = _kv(r.text)
                    found = int(kv.get("found", "0") or 0)
                    if found == 0:
                        break
                    for i in range(found):
                        st, en = kv.get(f"items[{i}].StartTime"), kv.get(f"items[{i}].EndTime")
                        if not st or not en:
                            continue
                        seg = {"start": self._parse(srv, st), "end": self._parse(srv, en)}
                        segments.append(seg)
                        evs = " ".join(v for k, v in kv.items()
                                       if k.startswith(f"items[{i}].Events[") or k.startswith(f"items[{i}].Flags["))
                        if "VideoMotion" in evs or "Motion" in evs or "Event" in evs:
                            events.append(dict(seg, type="motion"))
                    if found < 100:
                        break
            finally:
                await c.get("/cgi-bin/mediaFileFind.cgi", params={"action": "close", "object": obj})
                await c.get("/cgi-bin/mediaFileFind.cgi", params={"action": "destroy", "object": obj})
        return {"segments": segments, "events": events}

    def playback_url(self, srv: ServerCtx, cam: CameraCtx, start: datetime, end: datetime) -> str:
        fmt = "%Y_%m_%d_%H_%M_%S"
        return srv.rtsp(f"/cam/playback?channel={cam.channel}&starttime={srv.local(start).strftime(fmt)}"
                        f"&endtime={srv.local(end).strftime(fmt)}")

    # ---------------- PTZ (ptz.cgi) ----------------
    # Observação: no ptz.cgi o índice do canal começa em 0, e o "stop" deve repetir o código do movimento.
    @staticmethod
    def _code(pan: float, tilt: float, zoom: float, focus: float) -> tuple[str, int]:
        if focus:
            return ("FocusFar" if focus > 0 else "FocusNear"), 4
        if zoom:
            return ("ZoomTele" if zoom > 0 else "ZoomWide"), max(1, min(8, round(abs(zoom) * 8)))
        v = "Up" if tilt > 0 else "Down" if tilt < 0 else ""
        h = "Right" if pan > 0 else "Left" if pan < 0 else ""
        code = {"UpLeft": "LeftUp", "UpRight": "RightUp", "DownLeft": "LeftDown",
                "DownRight": "RightDown"}.get(v + h, v + h)
        return code, max(1, min(8, round(max(abs(pan), abs(tilt)) * 8)))

    async def _ptz(self, srv: ServerCtx, params: dict) -> str:
        async with srv.http() as c:
            r = await c.get("/cgi-bin/ptz.cgi", params=params)
            if r.status_code == 404:
                raise NotSupported
            r.raise_for_status()
            return r.text

    async def _start(self, srv, cam, code: str, speed: int) -> None:
        diagonal = code in ("LeftUp", "RightUp", "LeftDown", "RightDown")
        await self._ptz(srv, {"action": "start", "channel": cam.channel - 1, "code": code,
                              "arg1": speed if diagonal else 0, "arg2": speed, "arg3": 0})

    async def ptz_move(self, srv, cam, pan, tilt, zoom):
        code, speed = self._code(pan, tilt, zoom, 0)
        if code:
            await self._start(srv, cam, code, speed)

    async def ptz_stop(self, srv, cam, pan=0, tilt=0, zoom=0, focus=0):
        code, _ = self._code(pan, tilt, zoom, focus)
        await self._ptz(srv, {"action": "stop", "channel": cam.channel - 1, "code": code or "Up",
                              "arg1": 0, "arg2": 0, "arg3": 0})

    async def ptz_focus(self, srv, cam, speed):
        if speed:
            code, sp = self._code(0, 0, 0, speed)
            await self._start(srv, cam, code, sp)

    async def ptz_presets(self, srv, cam):
        kv = _kv(await self._ptz(srv, {"action": "getPresets", "channel": cam.channel - 1}))
        out = []
        for k, v in kv.items():
            m = re.match(r"presets\[(\d+)\]\.Index$", k)
            if m:
                out.append({"token": v, "name": kv.get(f"presets[{m.group(1)}].Name") or f"Preset {v}"})
        return sorted(out, key=lambda p: int(p["token"]) if p["token"].isdigit() else 0)

    async def ptz_goto(self, srv, cam, preset):
        if not str(preset).isdigit():
            raise ValueError("Preset inválido")
        await self._ptz(srv, {"action": "start", "channel": cam.channel - 1, "code": "GotoPreset",
                              "arg1": 0, "arg2": int(preset), "arg3": 0})
