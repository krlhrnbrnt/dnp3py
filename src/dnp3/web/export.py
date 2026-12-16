"""Download the frame log as text, or as a capture file Wireshark opens.

The tap records link frames, not IP packets, so the capture wraps each frame
in synthetic IPv4 and TCP or UDP headers. With the outstation's port on one
side, Wireshark's DNP3 dissector picks the frames up without a manual
"Decode As".
"""

from __future__ import annotations

import ipaddress
import struct
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from dnp3.web.decode import TreeNode
from dnp3.web.framelog import EntryKind, LogEntry
from dnp3.web.frames import Direction

_PCAP_MAGIC = 0xA1B2C3D4
_LINKTYPE_IPV4 = 228
_SNAPLEN = 65535
_TCP = 6
_UDP = 17
_TCP_PSH_ACK = 0x18
_DONT_FRAGMENT = 0x4000
_IPV4 = 4
_WORD = 0xFFFF
_MICROS = 1_000_000
# RFC 5737 documentation addresses stand in for hosts that are not IPv4 literals.
_MASTER_PLACEHOLDER = "192.0.2.1"
_OUTSTATION_PLACEHOLDER = "192.0.2.2"


@dataclass(frozen=True)
class Endpoints:
    """The two ends of the link, as the capture shows them."""

    transport: Literal["tcp", "udp"]
    master: tuple[str, int]
    outstation: tuple[str, int]


def _tree_lines(nodes: tuple[TreeNode, ...], depth: int) -> list[str]:
    lines = []
    for node in nodes:
        lines.append("  " * depth + node.label)
        lines += _tree_lines(node.children, depth + 1)
    return lines


def _hex_lines(data: bytes) -> list[str]:
    return [f"  {offset:04x}  {data[offset : offset + 16].hex(' ')}" for offset in range(0, len(data), 16)]


def _clock(seconds: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seconds)) + f".{int(seconds * 1000) % 1000:03d}"


def to_text(entries: Iterable[LogEntry]) -> str:
    """One block per entry: header line, decode tree, hex dump."""
    blocks = []
    for entry in entries:
        direction = entry.direction.value if entry.direction is not None else "--"
        lines = [f"#{entry.number}  {_clock(entry.time)}  {direction}  {len(entry.data)}  {entry.summary}"]
        lines += _tree_lines(entry.tree, 1)
        lines += _hex_lines(entry.data)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _ipv4(host: str, placeholder: str) -> bytes:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = ipaddress.ip_address(placeholder)
    if address.version != _IPV4:
        address = ipaddress.ip_address(placeholder)
    return address.packed


def _checksum(header: bytes) -> int:
    total: int = sum(struct.unpack(f">{len(header) // 2}H", header))
    while total > _WORD:
        total = (total & _WORD) + (total >> 16)
    return ~total & _WORD


def _ip_packet(protocol: int, src: bytes, dst: bytes, body: bytes) -> bytes:
    header = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(body), 0, _DONT_FRAGMENT, 64, protocol, 0, src, dst)
    header = header[:10] + struct.pack(">H", _checksum(header)) + header[12:]
    return header + body


def to_pcap(entries: Iterable[LogEntry], endpoints: Endpoints) -> bytes:
    """Classic pcap of every frame entry.

    Transport checksums are left zero; Wireshark does not check them by default.
    """
    out = bytearray(struct.pack("<IHHiIII", _PCAP_MAGIC, 2, 4, 0, 0, _SNAPLEN, _LINKTYPE_IPV4))
    master = (_ipv4(endpoints.master[0], _MASTER_PLACEHOLDER), endpoints.master[1])
    outstation = (_ipv4(endpoints.outstation[0], _OUTSTATION_PLACEHOLDER), endpoints.outstation[1])
    # Next TCP sequence number per direction, so Wireshark reassembles the stream.
    next_seq = {Direction.TX: 1, Direction.RX: 1}
    for entry in entries:
        if entry.kind is not EntryKind.FRAME or entry.direction is None:
            continue
        src, dst = (master, outstation) if entry.direction is Direction.TX else (outstation, master)
        if endpoints.transport == "tcp":
            other = Direction.RX if entry.direction is Direction.TX else Direction.TX
            body = struct.pack(
                ">HHIIBBHHH",
                src[1],
                dst[1],
                next_seq[entry.direction],
                next_seq[other],
                5 << 4,
                _TCP_PSH_ACK,
                65535,
                0,
                0,
            )
            next_seq[entry.direction] = (next_seq[entry.direction] + len(entry.data)) & 0xFFFFFFFF
            packet = _ip_packet(_TCP, src[0], dst[0], body + entry.data)
        else:
            body = struct.pack(">HHHH", src[1], dst[1], 8 + len(entry.data), 0)
            packet = _ip_packet(_UDP, src[0], dst[0], body + entry.data)
        seconds = int(entry.time)
        micros = round((entry.time - seconds) * _MICROS)
        if micros >= _MICROS:
            seconds, micros = seconds + 1, 0
        out += struct.pack("<IIII", seconds, micros, len(packet), len(packet)) + packet
    return bytes(out)
