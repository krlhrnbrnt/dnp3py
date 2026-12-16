"""End-to-end: the web master's server and session against live peers over real sockets.

TCP runs against dnp3py's own `Outstation`. dnp3py has no UDP outstation, so the
UDP test answers from a scripted peer on a real `UdpChannel`.
"""

from __future__ import annotations

import asyncio
import json
import socket
import struct
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from dnp3.core.enums import ControlCode, FunctionCode
from dnp3.core.flags import AnalogQuality
from dnp3.database import AnalogInputConfig, BinaryOutputConfig, Database
from dnp3.outstation import Outstation, OutstationConfig, OutstationTcpRunner
from dnp3.outstation.handler import CommandResult, DefaultCommandHandler
from dnp3.transport_io.udp import UdpChannel, UdpConfig
from dnp3.web.server import create_app
from tests.unit.master.test_tcp_runner import FakeOutstation, analog_response

MASTER_ADDR = 3
OUTSTATION_ADDR = 1
TIMEOUT = 5.0


class AcceptAll(DefaultCommandHandler):
    def select_binary_output(
        self, index: int, code: ControlCode, count: int, on_time: int, off_time: int
    ) -> CommandResult:
        return CommandResult.success()

    def operate_binary_output(
        self, index: int, code: ControlCode, count: int, on_time: int, off_time: int, select_sequence: int
    ) -> CommandResult:
        return CommandResult.success()


async def receive(ws: Any, kind: str, predicate: Any = lambda m: True, timeout: float = TIMEOUT) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        msg = await asyncio.wait_for(ws.receive(), deadline - asyncio.get_running_loop().time())
        assert msg.type is WSMsgType.TEXT, msg
        data: dict[str, Any] = json.loads(msg.data)
        if data["type"] == kind and predicate(data):
            return data


def parse_pcap(data: bytes) -> list[bytes]:
    packets, offset = [], 24
    while offset < len(data):
        length = struct.unpack_from("<I", data, offset + 8)[0]
        packets.append(data[offset + 16 : offset + 16 + length])
        offset += 16 + length
    return packets


@pytest.fixture
async def outstation() -> AsyncIterator[OutstationTcpRunner]:
    database = Database()
    database.add_analog_input(0, AnalogInputConfig())
    database.add_analog_input(1, AnalogInputConfig())
    database.update_analog_input(0, value=42, quality=AnalogQuality.ONLINE)
    database.add_binary_output(0, BinaryOutputConfig())
    runner = OutstationTcpRunner(
        outstation=Outstation(
            config=OutstationConfig(address=OUTSTATION_ADDR, master_address=MASTER_ADDR),
            database=database,
            handler=AcceptAll(),
        ),
        host="127.0.0.1",
        port=0,
    )
    task = asyncio.create_task(runner.run())
    for _ in range(250):
        if runner.is_running and runner.local_address is not None:
            break
        await asyncio.sleep(0.02)
    yield runner
    await runner.stop()
    task.cancel()
    with pytest.raises((asyncio.CancelledError, TimeoutError)):
        await asyncio.wait_for(task, TIMEOUT)


async def test_web_master_against_live_outstation(tmp_path: Path, outstation: OutstationTcpRunner) -> None:
    host, port = outstation.local_address  # type: ignore[misc]
    async with TestClient(TestServer(create_app(data_dir=tmp_path))) as client:
        ws = await client.ws_connect("/ws")
        await receive(ws, "snapshot")
        await ws.send_json(
            {
                "type": "connect",
                "connection": {
                    "host": host,
                    "port": port,
                    "master_address": MASTER_ADDR,
                    "outstation_address": OUTSTATION_ADDR,
                },
            }
        )
        await receive(ws, "status", lambda m: m["status"]["state"] == "online")
        points = await receive(ws, "points", lambda m: any(r["type"] == "analog_input" for r in m["rows"]))
        values = {r["index"]: r["value"] for r in points["rows"] if r["type"] == "analog_input"}
        assert values[0] == 42

        await ws.send_json({"type": "command", "kind": "crob", "index": 0, "mode": "sbo", "code": "latch_on"})
        result = await receive(ws, "command_result")
        assert result["result"]["error"] is None
        assert result["result"]["points"] == [{"index": 0, "state": "SUCCESS", "status": "SUCCESS"}]

        await outstation.stop()
        status = await receive(ws, "status", lambda m: m["status"]["state"] == "offline")
        assert status["status"]["error"]

        pcap = await (await client.get("/download/log.pcap")).read()
        payloads = parse_pcap(pcap)
        assert payloads and all(p[20 + 20 :].startswith(b"\x05\x64") for p in payloads if len(p) > 40)


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def test_web_master_over_udp(tmp_path: Path) -> None:
    master_port, outstation_port = free_udp_port(), free_udp_port()
    peer_channel = UdpChannel(
        UdpConfig(remote_host="127.0.0.1", remote_port=master_port, local_host="127.0.0.1", local_port=outstation_port)
    )
    await peer_channel.open()
    peer = FakeOutstation(peer_channel)

    async def serve() -> None:
        [request] = await peer.read_fragments(1, timeout=TIMEOUT)
        assert FunctionCode(request[1]) is FunctionCode.READ
        await peer.send_fragment(
            analog_response(seq=request[0] & 0x0F, fir=True, fin=True, con=False, index=5, value=2.5)
        )

    try:
        async with TestClient(TestServer(create_app(data_dir=tmp_path))) as client:
            ws = await client.ws_connect("/ws")
            await receive(ws, "snapshot")
            await ws.send_json({"type": "scans", "scans": []})
            await ws.send_json(
                {
                    "type": "connect",
                    "connection": {
                        "transport": "udp",
                        "host": "127.0.0.1",
                        "port": outstation_port,
                        "udp_local_port": master_port,
                        "master_address": MASTER_ADDR,
                        "outstation_address": OUTSTATION_ADDR,
                        "disable_unsolicited_on_startup": False,
                        "startup_integrity_poll": False,
                        "enable_unsolicited_on_startup": False,
                    },
                }
            )
            await receive(ws, "status", lambda m: m["status"]["state"] == "online")
            server = asyncio.create_task(serve())
            await ws.send_json({"type": "read", "kind": "integrity"})
            points = await receive(ws, "points")
            await server
            assert points["rows"][0]["index"] == 5 and points["rows"][0]["value"] == 2.5
            pcap = parse_pcap(await (await client.get("/download/log.pcap")).read())
            assert all(packet[9] == 17 for packet in pcap)
    finally:
        await peer_channel.close()
