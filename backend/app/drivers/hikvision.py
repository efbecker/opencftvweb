"""Driver Hikvision (ISAPI) - NVR/DVR e câmeras IP."""
from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from .base import CameraCtx, Driver, NotSupported, ServerCtx


def _strip_ns(root: ET.Element) -> ET.Element:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


class HikvisionDriver(Driver):
    vendor = "hikvision"
    label = "Hikvision (ISAPI)"
    supports_playback = True
    supports_discovery = True

    def live_path(self, cam: CameraCtx, quality: str) -> str:
        return f"/Streaming/Channels/{cam.channel}{'02' if quality == 'sub' else '01'}"

    async def discover(self, srv: ServerCtx) -> list[dict]:
        async with srv.http() as c:
            for url, item in (("/ISAPI/ContentMgmt/InputProxy/channels", "InputProxyChannel"),
                              ("/ISAPI/System/Video/inputs/channels", "VideoInputChannel")):
                r = await c.get(url)
                if r.status_code != 200:
                    continue
                root = _strip_ns(ET.fromstring(r.content))
                out = []
                for ch in root.iter(item):
                    cid = ch.findtext("id")
                    if cid and cid.isdigit():
                        out.append({"channel": int(cid), "name": ch.findtext("name") or f"Canal {cid}"})
                if out:
                    return out
        raise NotSupported("O equipamento não respondeu à listagem de canais ISAPI")

    # O ISAPI usa o horário local do NVR com sufixo 'Z' (peculiaridade conhecida)
    def _fmt(self, srv: ServerCtx, dt: datetime) -> str:
        return srv.local(dt).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _parse(self, srv: ServerCtx, s: str) -> str:
        s = s.rstrip("Z")
        local = datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
        return srv.from_local(local).astimezone(timezone.utc).isoformat()

    async def _search(self, srv: ServerCtx, cam: CameraCtx, start: datetime, end: datetime,
                      meta: str) -> list[dict]:
        track = f"{cam.channel}01"
        results, pos = [], 0
        async with srv.http(timeout=15) as c:
            while True:
                body = f"""<?xml version="1.0" encoding="UTF-8"?>
<CMSearchDescription>
  <searchID>{uuid.uuid4()}</searchID>
  <trackList><trackID>{track}</trackID></trackList>
  <timeSpanList><timeSpan>
    <startTime>{self._fmt(srv, start)}</startTime>
    <endTime>{self._fmt(srv, end)}</endTime>
  </timeSpan></timeSpanList>
  <maxResults>200</maxResults>
  <searchResultPostion>{pos}</searchResultPostion>
  <metadataList><metadataDescriptor>{meta}</metadataDescriptor></metadataList>
</CMSearchDescription>"""
                r = await c.post("/ISAPI/ContentMgmt/search", content=body,
                                 headers={"Content-Type": "application/xml"})
                r.raise_for_status()
                root = _strip_ns(ET.fromstring(r.content))
                items = list(root.iter("searchMatchItem"))
                for it in items:
                    st = it.findtext("timeSpan/startTime")
                    en = it.findtext("timeSpan/endTime")
                    if st and en:
                        results.append({"start": self._parse(srv, st), "end": self._parse(srv, en)})
                status = (root.findtext("responseStatusStrg") or "").upper()
                pos += len(items)
                if status != "MORE" or not items or pos > 5000:
                    break
        return results

    async def search(self, srv: ServerCtx, cam: CameraCtx, start: datetime, end: datetime) -> dict:
        segments = await self._search(srv, cam, start, end, "//recordType.meta.std-cgi.com")
        try:
            motion = await self._search(srv, cam, start, end, "//recordType.meta.std-cgi.com/VMD")
        except Exception:
            motion = []
        return {"segments": segments, "events": [dict(m, type="motion") for m in motion]}

    def playback_url(self, srv: ServerCtx, cam: CameraCtx, start: datetime, end: datetime) -> str:
        fmt = "%Y%m%dT%H%M%SZ"
        return srv.rtsp(f"/Streaming/tracks/{cam.channel}01?starttime={srv.local(start).strftime(fmt)}"
                        f"&endtime={srv.local(end).strftime(fmt)}")

    # ---------------- PTZ (ISAPI PTZCtrl) ----------------
    async def _ptz_put(self, srv: ServerCtx, path: str, body: str = "") -> None:
        async with srv.http() as c:
            r = await c.put(path, content=body, headers={"Content-Type": "application/xml"})
            if r.status_code == 404:
                raise NotSupported
            r.raise_for_status()

    async def ptz_move(self, srv, cam, pan, tilt, zoom):
        body = (f"<PTZData><pan>{int(pan * 100)}</pan><tilt>{int(tilt * 100)}</tilt>"
                f"<zoom>{int(zoom * 100)}</zoom></PTZData>")
        await self._ptz_put(srv, f"/ISAPI/PTZCtrl/channels/{cam.channel}/continuous", body)

    async def ptz_stop(self, srv, cam, pan=0, tilt=0, zoom=0, focus=0):
        if focus:
            return await self.ptz_focus(srv, cam, 0)
        await self.ptz_move(srv, cam, 0, 0, 0)

    async def ptz_focus(self, srv, cam, speed):
        await self._ptz_put(srv, f"/ISAPI/System/Video/inputs/channels/{cam.channel}/focus",
                            f"<FocusData><focus>{int(speed * 100)}</focus></FocusData>")

    async def ptz_presets(self, srv, cam):
        async with srv.http() as c:
            r = await c.get(f"/ISAPI/PTZCtrl/channels/{cam.channel}/presets")
            if r.status_code == 404:
                raise NotSupported
            r.raise_for_status()
        root = _strip_ns(ET.fromstring(r.content))
        out = []
        for p in root.iter("PTZPreset"):
            pid = p.findtext("id")
            enabled = (p.findtext("enabled") or "true").lower() == "true"
            if pid and enabled:
                out.append({"token": pid, "name": p.findtext("presetName") or f"Preset {pid}"})
        return out

    async def ptz_goto(self, srv, cam, preset):
        if not str(preset).isdigit():
            raise ValueError("Preset inválido")
        await self._ptz_put(srv, f"/ISAPI/PTZCtrl/channels/{cam.channel}/presets/{int(preset)}/goto")
