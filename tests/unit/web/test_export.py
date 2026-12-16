"""Downloads of the frame log: text and pcap."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from dnp3.web.decode import TreeNode
from dnp3.web.export import Endpoints, to_pcap, to_text
from dnp3.web.framelog import EntryKind, LogEntry
from dnp3.web.frames import Direction
from tests.unit.web.wire import link_frame, reset_link

F1 = reset_link()
F2 = link_frame(bytes(range(20)), from_master=False)
F3 = link_frame(b"\xc0\x01", from_master=True)
EP_TCP = Endpoints("tcp", ("10.0.0.5", 50000), ("10.0.0.9", 20000))
EP_UDP = Endpoints("udp", ("10.0.0.5", 50001), ("10.0.0.9", 20000))


def entry(number: int, direction: Direction | None, data: bytes, time: float = 1.25) -> LogEntry:
    kind = EntryKind.EVENT if direction is None else EntryKind.FRAME
    tree = (TreeNode("Link: x", (TreeNode("child"),)),) if data else ()
    return LogEntry(number, time, kind, direction, data, f"summary {number}", tree, False)


@dataclass
class Packet:
    ts: tuple[int, int]
    protocol: int
    src: tuple[str, int]
    dst: tuple[str, int]
    seq: int
    ack: int
    payload: bytes
    ip_header: bytes
    udp_length: int


def ip(octets: bytes) -> str:
    return ".".join(str(b) for b in octets)


def parse_pcap(data: bytes) -> list[Packet]:
    packets = []
    offset = 24
    while offset < len(data):
        sec, usec, incl, orig = struct.unpack_from("<IIII", data, offset)
        assert incl == orig
        body = data[offset + 16 : offset + 16 + incl]
        offset += 16 + incl
        ihl = (body[0] & 0x0F) * 4
        total = struct.unpack_from(">H", body, 2)[0]
        assert total == len(body)
        protocol = body[9]
        src_ip, dst_ip = ip(body[12:16]), ip(body[16:20])
        sport, dport = struct.unpack_from(">HH", body, ihl)
        if protocol == 6:
            seq, ack = struct.unpack_from(">II", body, ihl + 4)
            data_offset = (body[ihl + 12] >> 4) * 4
            payload, udp_length = body[ihl + data_offset :], 0
        else:
            seq = ack = 0
            udp_length = struct.unpack_from(">H", body, ihl + 4)[0]
            payload = body[ihl + 8 :]
        packets.append(
            Packet((sec, usec), protocol, (src_ip, sport), (dst_ip, dport), seq, ack, payload, body[:ihl], udp_length)
        )
    return packets


def ipv4_checksum_ok(header: bytes) -> bool:
    total = sum(struct.unpack(f">{len(header) // 2}H", header))
    while total > 0xFFFF:
        total = (total & 0xFFFF) + (total >> 16)
    return total == 0xFFFF


def test_pcap_header() -> None:
    data = to_pcap([], EP_TCP)
    assert struct.unpack("<IHHiIII", data[:24]) == (0xA1B2C3D4, 2, 4, 0, 0, 65535, 228)


def test_pcap_tcp_roundtrip() -> None:
    packets = parse_pcap(
        to_pcap([entry(1, Direction.TX, F1), entry(2, Direction.RX, F2), entry(3, Direction.TX, F3)], EP_TCP)
    )
    assert [p.payload for p in packets] == [F1, F2, F3]
    assert all(p.protocol == 6 for p in packets)
    assert (packets[0].src, packets[0].dst) == (("10.0.0.5", 50000), ("10.0.0.9", 20000))
    assert (packets[1].src, packets[1].dst) == (("10.0.0.9", 20000), ("10.0.0.5", 50000))
    assert packets[0].seq == 1 and packets[2].seq == 1 + len(F1)
    assert packets[1].seq == 1 and packets[1].ack == 1 + len(F1)
    assert packets[2].ack == 1 + len(F2)
    assert packets[0].ts == (1, 250000)
    assert all(ipv4_checksum_ok(p.ip_header) for p in packets)


def test_pcap_udp() -> None:
    [packet] = parse_pcap(to_pcap([entry(1, Direction.RX, F2)], EP_UDP))
    assert packet.protocol == 17
    assert packet.udp_length == 8 + len(F2)
    assert packet.payload == F2
    assert packet.src == ("10.0.0.9", 20000)


def test_pcap_skips_events_and_maps_hostnames() -> None:
    endpoints = Endpoints("tcp", ("::1", 50000), ("outstation", 20000))
    packets = parse_pcap(to_pcap([entry(1, None, b""), entry(2, Direction.TX, F1)], endpoints))
    assert len(packets) == 1
    assert packets[0].src == ("192.0.2.1", 50000) and packets[0].dst == ("192.0.2.2", 20000)


def test_text_contains_summary_tree_and_hex() -> None:
    text = to_text([entry(7, Direction.RX, F2), entry(8, None, b"")])
    assert "#7" in text and "RX" in text and "summary 7" in text
    assert "  Link: x" in text and "    child" in text
    assert "0000  05 64" in text and "0010  " in text
    assert "#8" in text and "--" in text
