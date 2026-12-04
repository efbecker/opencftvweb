"""Varredura ONVIF WS-Discovery: encontra câmeras/NVRs na rede.

- Sem faixa: Probe multicast em 239.255.255.250:3702 (só alcança o mesmo segmento L2).
- Com faixa (ex.: 192.168.10.0/24): Probe unicast em cada IP, porta 3702 — funciona
  através de roteadores/VPN, desde que o UDP 3702 não esteja bloqueado.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urlparse

MCAST = ("239.255.255.250", 3702)
MAX_HOSTS = 1024


def _probe() -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope"
 xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing"
 xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
 xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
<e:Header><w:MessageID>uuid:{uuid.uuid4()}</w:MessageID>
<w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>
<w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action></e:Header>
<e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body></e:Envelope>""".encode()


def _guess_vendor(text: str) -> str:
    t = text.lower()
    if "hikvision" in t or "hik" in t:
        return "hikvision"
    if any(v in t for v in ("dahua", "intelbras", "amcrest", "lorex")):
        return "dahua"
    return "generic"


def parse_probe_match(data: bytes, src_ip: str) -> dict | None:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    text = {el.tag.split("}")[-1]: (el.text or "") for el in root.iter()}
    xaddrs = text.get("XAddrs", "").split()
    if not xaddrs:
        return None
    # prefere o XAddr cujo host é o IP de onde veio a resposta
    xaddr = next((x for x in xaddrs if src_ip in x), xaddrs[0])
    u = urlparse(xaddr)
    scopes = text.get("Scopes", "").split()
    info = {}
    for sc in scopes:
        m = re.match(r"onvif://www\.onvif\.org/(name|hardware|location|MAC)/(.+)", sc)
        if m:
            info[m.group(1).lower()] = unquote(m.group(2))
    return {"ip": src_ip, "port": u.port or (443 if u.scheme == "https" else 80), "xaddr": xaddr,
            "name": info.get("name", ""), "hardware": info.get("hardware", ""),
            "location": info.get("location", ""), "mac": info.get("mac", ""),
            "vendor": _guess_vendor(" ".join(scopes))}


class _Proto(asyncio.DatagramProtocol):
    def __init__(self):
        self.found: dict[str, dict] = {}

    def datagram_received(self, data, addr):
        r = parse_probe_match(data, addr[0])
        if r:
            self.found[r["ip"]] = r


async def scan(cidr: str | None = None, timeout: float = 3.0) -> list[dict]:
    targets: list[tuple[str, int]]
    if cidr:
        net = ipaddress.ip_network(cidr, strict=False)
        if net.version != 4 or net.num_addresses > MAX_HOSTS:
            raise ValueError(f"Faixa inválida ou grande demais (máximo /22 = {MAX_HOSTS} endereços, IPv4)")
        targets = [(str(h), 3702) for h in (net.hosts() if net.num_addresses > 2 else net)]
    else:
        targets = [MCAST]
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    sock.bind(("0.0.0.0", 0))
    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(_Proto, sock=sock)
    try:
        msg = _probe()
        for i, t in enumerate(targets):
            try:
                transport.sendto(msg, t)
            except OSError:
                pass
            if i % 64 == 63:
                await asyncio.sleep(0.02)  # evita rajada
        if not cidr:  # multicast: repete uma vez (UDP pode perder)
            await asyncio.sleep(0.5)
            transport.sendto(msg, MCAST)
        await asyncio.sleep(timeout)
    finally:
        transport.close()
    return sorted(proto.found.values(), key=lambda d: ipaddress.ip_address(d["ip"]))
