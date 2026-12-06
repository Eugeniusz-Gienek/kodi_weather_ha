"""Finding Home Assistant on the home network, so nobody has to know its IP address.

Two ways, both without extra dependencies:
- HA announces itself via mDNS/zeroconf as "_home-assistant._tcp" with its uuid, version, name
  and URLs. We ask once from an ordinary UDP port (a "legacy unicast" query, RFC 6762 6.7), so
  answers come straight back to us - no need to listen on port 5353 or join multicast groups.
- The usual names: homeassistant.local / homeassistant (HA OS default host name), port 8123.
Every candidate is then checked for really being HA before it's offered.
"""
import random
import socket
import urllib.parse
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from ._doctor import Finding, is_home_assistant
from ._input import clean_server_url

SERVICE = "_home-assistant._tcp.local"
MDNS_ADDRESS = ("224.0.0.251", 5353)
DEFAULT_PORT = 8123
USUAL_ADDRESSES = ("http://homeassistant.local:8123", "http://homeassistant:8123")

_PTR, _A, _TXT, _AAAA, _SRV = 12, 1, 16, 28, 33


@dataclass
class Announcement:
    """What one HA instance said about itself over mDNS."""
    instance: str
    host: str = ""
    port: int = DEFAULT_PORT
    addresses: List[str] = field(default_factory=list)
    properties: Dict[str, str] = field(default_factory=dict)
    sender: str = ""                    # IP the answer came from

    @property
    def uuid(self) -> str:
        return self.properties.get("uuid", "")

    def candidate_urls(self) -> List[str]:
        urls = []
        for key in ("internal_url", "base_url"):
            url = clean_server_url(self.properties.get(key, ""))
            if url:
                urls.append(url)
        for address in self.addresses + ([self.sender] if self.sender else []):
            host = "[%s]" % address if ":" in address else address
            urls.append("http://%s:%d" % (host, self.port))
        return list(dict.fromkeys(urls))   # keep order, drop duplicates


@dataclass
class FoundHomeAssistant:
    url: str
    name: str = ""
    uuid: str = ""
    version: str = ""
    finding: str = Finding.OK           # OK or NOT_ONBOARDED - both are "HA is here"


# -- DNS wire format (only what mDNS answers contain) ------------------------------------------
def build_query(name: str = SERVICE, query_id: Optional[int] = None) -> bytes:
    qname = b"".join(bytes([len(p)]) + p.encode() for p in name.rstrip(".").split(".")) + b"\x00"
    return struct.pack(">HHHHHH", query_id if query_id is not None else random.randint(1, 0xFFFF),
                       0, 1, 0, 0, 0) + qname + struct.pack(">HH", _PTR, 1)


def _read_name(packet: bytes, offset: int) -> Tuple[str, int]:
    labels, end, jumps = [], None, 0
    while True:
        if offset >= len(packet):
            raise ValueError("name runs past the packet")
        length = packet[offset]
        if length & 0xC0 == 0xC0:                       # compression pointer
            if jumps > 20:
                raise ValueError("pointer loop")
            pointer = struct.unpack(">H", packet[offset:offset + 2])[0] & 0x3FFF
            end = offset + 2 if end is None else end
            offset, jumps = pointer, jumps + 1
            continue
        if length == 0:
            return ".".join(labels), (offset + 1 if end is None else end)
        labels.append(packet[offset + 1:offset + 1 + length].decode("utf-8", "replace"))
        offset += 1 + length


def parse_response(packet: bytes, sender: str = "") -> List[Announcement]:
    """All HA announcements in one mDNS answer. Garbage in -> empty list out, never an exception."""
    try:
        _, flags, qd, an, ns, ar = struct.unpack(">HHHHHH", packet[:12])
        offset = 12
        for _ in range(qd):
            _, offset = _read_name(packet, offset)
            offset += 4
        records = []
        for _ in range(an + ns + ar):
            name, offset = _read_name(packet, offset)
            rtype, _, _, length = struct.unpack(">HHIH", packet[offset:offset + 10])
            offset += 10
            records.append((name.lower(), name, rtype, offset, length))
            offset += length
    except (ValueError, struct.error, IndexError):
        return []

    service = SERVICE.lower()
    instances: Dict[str, Announcement] = {}
    hosts: Dict[str, List[str]] = {}
    for key, name, rtype, start, length in records:
        try:
            if rtype == _PTR and key == service:
                target, _ = _read_name(packet, start)
                instances.setdefault(target.lower(), Announcement(instance=target, sender=sender))
            elif rtype == _A and length == 4:
                hosts.setdefault(key, []).append(socket.inet_ntoa(packet[start:start + 4]))
            elif rtype == _AAAA and length == 16:
                hosts.setdefault(key, []).append(socket.inet_ntop(socket.AF_INET6, packet[start:start + 16]))
        except (ValueError, OSError):
            continue
    for key, name, rtype, start, length in records:
        announcement = instances.get(key)
        if announcement is None:
            continue
        try:
            if rtype == _SRV:
                _, _, port = struct.unpack(">HHH", packet[start:start + 6])
                announcement.port = port
                announcement.host, _ = _read_name(packet, start + 6)
            elif rtype == _TXT:
                position = start
                while position < start + length:
                    size = packet[position]
                    entry = packet[position + 1:position + 1 + size].decode("utf-8", "replace")
                    position += 1 + size
                    k, sep, v = entry.partition("=")
                    if sep:
                        announcement.properties[k.lower()] = v
        except (ValueError, struct.error, IndexError):
            continue
    for announcement in instances.values():
        link_local = [a for a in hosts.get(announcement.host.lower(), []) if a.lower().startswith("fe80")]
        announcement.addresses = [a for a in hosts.get(announcement.host.lower(), []) if a not in link_local]
    return list(instances.values())


def query_mdns(timeout: float = 2.0, target: Tuple[str, int] = MDNS_ADDRESS) -> List[Announcement]:
    """Asks the network once and collects answers for `timeout` seconds. Never raises."""
    found: Dict[str, Announcement] = {}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            sock.settimeout(0.2)
            sock.sendto(build_query(), target)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    packet, (sender, _) = sock.recvfrom(9000)
                except socket.timeout:
                    continue
                for announcement in parse_response(packet, sender):
                    found.setdefault(announcement.uuid or announcement.instance.lower(), announcement)
    except OSError:
        pass    # no network, no multicast route... the usual addresses are still tried
    return list(found.values())


def _endpoints(url: str) -> set:
    """(ip, port) pairs an address leads to - to notice the same HA reached by two names."""
    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        return {(info[4][0], port) for info in socket.getaddrinfo(parts.hostname, port, proto=socket.IPPROTO_TCP)}
    except (OSError, ValueError, UnicodeError):
        return set()


def find_home_assistants(extra_candidates: Iterable[str] = (), mdns_timeout: float = 2.0,
                         check_ssl: bool = True, use_mdns: bool = True,
                         usual: Iterable[str] = USUAL_ADDRESSES) -> List[FoundHomeAssistant]:
    """Everything on the network that really is Home Assistant, one entry per instance.
    extra_candidates: addresses worth trying too, e.g. what's in the settings right now."""
    announcements = query_mdns(mdns_timeout) if use_mdns else []
    groups: List[Tuple[Optional[Announcement], List[str]]] = [(a, a.candidate_urls()) for a in announcements]
    for raw in list(extra_candidates) + list(usual):
        url = clean_server_url(raw)
        if url and url.count(":") == 1:             # no port given: HA's default is a good guess
            groups.append((None, [url + ":%d" % DEFAULT_PORT, url]))
        elif url:
            groups.append((None, [url]))

    def first_working(group):
        announcement, urls = group
        for url in urls:
            finding = is_home_assistant(url, check_ssl)
            if finding in (Finding.OK, Finding.NOT_ONBOARDED):
                props = announcement.properties if announcement else {}
                return FoundHomeAssistant(url=url, name=props.get("location_name", ""), uuid=props.get("uuid", ""),
                                          version=props.get("version", ""), finding=finding)
        return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = [r for r in pool.map(first_working, groups) if r is not None]
    unique, seen_uuids, seen_endpoints = [], set(), set()
    for found in results:                           # same HA reached two ways counts once
        endpoints = _endpoints(found.url)
        if (found.uuid and found.uuid in seen_uuids) or (endpoints & seen_endpoints):
            continue
        seen_uuids.add(found.uuid)
        seen_endpoints |= endpoints
        unique.append(found)
    return unique
