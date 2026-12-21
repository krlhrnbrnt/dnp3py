"""The web server: pages, websocket protocol, downloads."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from dnp3.core.enums import FunctionCode
from dnp3.transport_io.channel import Channel, ChannelError
from dnp3.transport_io.simulator import create_channel_pair
from dnp3.web.server import STATE, WebState, control_from_message, create_app
from dnp3.web.session import CommandResultRow, ControlRequest
from dnp3.web.settings import ConnectionSettings
from tests.unit.master.test_tcp_runner import (
    MASTER_ADDR,
    OUTSTATION_ADDR,
    FakeOutstation,
    analog_response,
    answer_requests,
    delay_reply,
)

CONNECTION = {
    "master_address": MASTER_ADDR,
    "outstation_address": OUTSTATION_ADDR,
    "response_timeout": 1.0,
    "disable_unsolicited_on_startup": False,
    "startup_integrity_poll": False,
    "enable_unsolicited_on_startup": False,
}


class Peers:
    def __init__(self) -> None:
        self.peers: list[FakeOutstation] = []
        self.opened = asyncio.Event()
        self.tasks: list[asyncio.Future[None]] = []

    def factory(self, settings: ConnectionSettings) -> Channel:
        a, b = create_channel_pair()
        self.peers.append(FakeOutstation(b))

        async def open_far_end() -> None:
            await b.open()
            self.opened.set()

        self.tasks.append(asyncio.ensure_future(open_far_end()))
        return a


@pytest.fixture
def peers() -> Peers:
    return Peers()


@pytest.fixture
async def client(tmp_path: Path, peers: Peers) -> AsyncIterator[TestClient]:
    app = create_app(data_dir=tmp_path, channel_factory=peers.factory)
    async with TestClient(TestServer(app)) as client:
        yield client


async def receive(ws: Any, kind: str, timeout: float = 3.0) -> dict[str, Any]:
    """Read messages until one of `kind` arrives."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        msg = await asyncio.wait_for(ws.receive(), remaining)
        assert msg.type is WSMsgType.TEXT, msg
        data: dict[str, Any] = json.loads(msg.data)
        if data["type"] == kind:
            return data


async def until_status(ws: Any, state: str) -> dict[str, Any]:
    while True:
        status = await receive(ws, "status")
        if status["status"]["state"] == state:
            return status


async def connected(client: TestClient) -> Any:
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    await ws.send_json({"type": "connect", "connection": CONNECTION})
    await until_status(ws, "online")
    return ws


async def test_index_served(client: TestClient) -> None:
    response = await client.get("/")
    assert response.status == 200
    assert "text/html" in response.headers["Content-Type"]


async def test_static_js_served(client: TestClient) -> None:
    response = await client.get("/static/app.js")
    assert response.status == 200
    assert "javascript" in response.headers["Content-Type"]
    assert (await client.get("/static/../server.py")).status == 404
    assert (await client.get("/static/nope.js")).status == 404


async def test_snapshot_on_open(client: TestClient) -> None:
    ws = await client.ws_connect("/ws")
    snapshot = await receive(ws, "snapshot")
    assert snapshot["status"]["state"] == "offline" and snapshot["status"]["retry_in"] is None
    assert snapshot["settings"]["connection"]["port"] == 20000
    assert [s["id"] for s in snapshot["scans"]] == ["integrity", "events"]
    assert snapshot["points"] == [] and isinstance(snapshot["log"], list)
    assert snapshot["warning"] is None
    assert snapshot["stats"]["connects"] == 0 and snapshot["stats"]["response_ms_last"] is None


@pytest.mark.parametrize(
    "message",
    [
        "not json",
        "[1]",
        {"type": "nope"},
        {"no": "type"},
        {"type": "connect", "connection": {"port": 70000}},
        {"type": "connect", "connection": {"outstation_address": 65520}},
        {"type": "connect"},
        {"type": "scans", "scans": [{"id": "a", "kind": "class1", "interval": 0}]},
        {"type": "command", "kind": "crob", "index": -1, "mode": "direct"},
        {"type": "command", "kind": "crob", "index": 1, "mode": "sideways"},
        {"type": "command", "kind": "analog", "index": 1, "mode": "direct", "value": "x"},
        {"type": "command", "kind": "octet_string", "index": 1},
        {"type": "command", "kind": "octet_string", "index": 1, "text": 5},
        {"type": "command", "kind": "octet_string", "index": 1, "text": ""},
        {"type": "command", "kind": "octet_string", "index": 1, "text": "x" * 256},
        {"type": "command", "kind": "octet_string", "index": 1, "text": "café"},
        {"type": "command", "kind": "octet_string", "index": 1, "text": "a\nb"},
        {"type": "read", "kind": "range", "group": 30, "variation": 1, "start": 5, "stop": 4},
        {"type": "read", "kind": "weird"},
        {"type": "action", "name": "self_destruct"},
        {"type": "log_page", "before": 10, "limit": 5000},
        {"type": "frame", "number": "x"},
        {"type": "read", "kind": "integrity"},
    ],
)
async def test_bad_message_gets_error_and_socket_stays_open(client: TestClient, message: Any) -> None:
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    if isinstance(message, str):
        await ws.send_str(message)
    else:
        await ws.send_json(message)
    error = await receive(ws, "error")
    assert error["message"]
    await ws.send_json({"type": "log_page", "before": 1, "limit": 10})
    assert (await receive(ws, "log_page"))["entries"] == []


async def test_request_with_id_is_acknowledged_when_finished(client: TestClient, peers: Peers) -> None:
    ws = await connected(client)
    responder = answer_requests(peers.peers[-1], 1)
    await ws.send_json({"type": "read", "kind": "class", "class_1": True, "id": "r1"})
    done = await receive(ws, "done")
    await responder
    assert done == {"type": "done", "id": "r1", "ok": True, "request_type": "read"}


async def test_failed_request_with_id_is_acknowledged_after_its_error(client: TestClient) -> None:
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    await ws.send_json({"type": "read", "kind": "integrity", "id": "r2"})
    kinds = []
    while "done" not in kinds:
        msg = json.loads((await asyncio.wait_for(ws.receive(), 3.0)).data)
        kinds.append(msg["type"])
        if msg["type"] == "done":
            assert msg == {"type": "done", "id": "r2", "ok": False, "request_type": "read"}
    assert kinds.index("error") < kinds.index("done")


@pytest.mark.parametrize(("status", "ok"), [("SUCCESS", True), ("NOT_SUPPORTED", False)])
async def test_control_is_acknowledged_by_the_outstation_status(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, status: str, ok: bool
) -> None:
    async def operate(request: ControlRequest) -> CommandResultRow:
        return CommandResultRow(0.0, request, ((request.index, "SELECT_FAIL", status),))

    monkeypatch.setattr(client.app[STATE].session, "operate", operate)
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    await ws.send_json({"type": "command", "kind": "crob", "index": 1, "mode": "sbo", "code": "latch_on", "id": "c1"})
    assert (await receive(ws, "done"))["ok"] is ok


async def test_refused_message_with_id_is_acknowledged(client: TestClient) -> None:
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    await ws.send_json({"type": "read", "kind": "weird", "id": "r3"})
    assert (await receive(ws, "done"))["ok"] is False


async def test_instant_request_with_id_is_acknowledged(client: TestClient) -> None:
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    await ws.send_json({"type": "stats_reset", "id": "r4"})
    assert (await receive(ws, "done"))["ok"] is True


@pytest.mark.parametrize("bad_id", [5, "", "x" * 65, None])
async def test_bad_request_id_refused(client: TestClient, bad_id: Any) -> None:
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    await ws.send_json({"type": "stats_reset", "id": bad_id})
    assert "id" in (await receive(ws, "error"))["message"]


async def test_request_without_id_gets_no_acknowledgement(client: TestClient) -> None:
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    await ws.send_json({"type": "stats_reset"})
    await ws.send_json({"type": "log_page", "before": 1, "limit": 10})
    while (msg := json.loads((await asyncio.wait_for(ws.receive(), 3.0)).data))["type"] != "log_page":
        assert msg["type"] != "done"


async def test_connect_saves_settings(client: TestClient, tmp_path: Path) -> None:
    await connected(client)
    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert saved["connection"]["outstation_address"] == OUTSTATION_ADDR


async def test_two_sockets_both_get_status(client: TestClient) -> None:
    other = await client.ws_connect("/ws")
    await receive(other, "snapshot")
    await connected(client)
    await until_status(other, "online")


async def test_integrity_read_pushes_points_and_log(client: TestClient, peers: Peers) -> None:
    ws = await connected(client)

    def reply(request: bytes) -> bytes:
        return analog_response(seq=request[0] & 0x0F, fir=True, fin=True, con=False, index=2, value=4.5)

    responder = answer_requests(peers.peers[-1], 1, {FunctionCode.READ: reply})
    await ws.send_json({"type": "read", "kind": "integrity"})
    points = await receive(ws, "points")
    await responder
    assert points["rows"][0]["index"] == 2 and points["rows"][0]["value"] == 4.5
    log = await receive(ws, "log")
    assert all({"number", "time", "kind", "direction", "length", "summary", "error"} <= set(e) for e in log["entries"])


async def test_command_result_pushed(client: TestClient, peers: Peers) -> None:
    ws = await connected(client)
    await ws.send_json({"type": "command", "kind": "crob", "index": 1, "mode": "direct", "code": "latch_on"})
    seen: dict[str, dict[str, Any]] = {}
    while len(seen) < 2:
        msg = json.loads((await asyncio.wait_for(ws.receive(), 4.0)).data)
        if msg["type"] in ("command_result", "error"):
            seen[msg["type"]] = msg
    assert seen["command_result"]["result"]["error"]
    assert seen["command_result"]["result"]["request"]["index"] == 1
    assert seen["error"]["request_type"] == "command"


async def test_command_results_kept_for_new_tabs(client: TestClient, peers: Peers) -> None:
    ws = await connected(client)
    await ws.send_json({"type": "command", "kind": "crob", "index": 1, "mode": "direct", "code": "latch_on"})
    result = (await receive(ws, "command_result"))["result"]
    assert {"outstation", "frames"} <= set(result)
    other = await client.ws_connect("/ws")
    assert (await receive(other, "snapshot"))["controls"] == [result]


def test_control_log_keeps_the_last_200(tmp_path: Path) -> None:
    state = WebState(tmp_path, 100, lambda settings: None)  # type: ignore[arg-type,return-value]
    for index in range(201):
        request = ControlRequest(kind="crob", index=index, mode="direct")
        state.on_command(CommandResultRow(time=float(index), request=request, points=(), frames=(index, index)))
    controls = state.snapshot()["controls"]
    assert len(controls) == 200
    assert controls[0]["request"]["index"] == 1 and controls[-1]["request"]["index"] == 200
    assert controls[0]["frames"] == [1, 1]


async def test_control_log_clear(client: TestClient, peers: Peers) -> None:
    ws = await connected(client)
    other = await client.ws_connect("/ws")
    await receive(other, "snapshot")
    await ws.send_json({"type": "command", "kind": "crob", "index": 1, "mode": "direct", "code": "latch_on"})
    await receive(ws, "command_result")
    await ws.send_json({"type": "control_log_clear"})
    await receive(ws, "control_log_cleared")
    await receive(other, "control_log_cleared")
    fresh = await client.ws_connect("/ws")
    assert (await receive(fresh, "snapshot"))["controls"] == []


async def test_restart_result_is_broadcast_as_a_notice(client: TestClient, peers: Peers) -> None:
    ws = await connected(client)
    responder = answer_requests(peers.peers[-1], 1, {FunctionCode.WARM_RESTART: delay_reply(1000)})
    await ws.send_json({"type": "action", "name": "warm_restart"})
    notice = await receive(ws, "notice")
    await responder
    assert notice["message"] == "warm restart accepted: outstation back in 1 s"


@pytest.mark.parametrize("name", ["cold_restart", "warm_restart", "delay_measure"])
async def test_new_actions_accepted(client: TestClient, peers: Peers, name: str) -> None:
    ws = await connected(client)
    responder = answer_requests(peers.peers[-1], 1, {FunctionCode.DELAY_MEASURE: delay_reply(0)})
    await ws.send_json({"type": "action", "name": name})
    msg = await receive(ws, "notice" if name == "delay_measure" else "error")
    await responder
    assert msg["message"]


async def test_stats_pushed_after_traffic_and_reset(client: TestClient, peers: Peers) -> None:
    ws = await connected(client)
    responder = answer_requests(peers.peers[-1], 1)
    await ws.send_json({"type": "read", "kind": "class", "class_1": True})
    await responder
    while (stats := (await receive(ws, "stats"))["stats"])["responses"] < 1:
        pass
    assert stats["connects"] == 1 and stats["requests"] == 1
    await ws.send_json({"type": "stats_reset"})
    while (stats := (await receive(ws, "stats"))["stats"])["responses"] != 0:
        pass
    assert stats["connects"] == 0


def test_octet_string_command_parsed() -> None:
    request = control_from_message({"kind": "octet_string", "index": 7, "text": "MyStation"})
    assert (request.kind, request.index, request.text, request.mode) == ("octet_string", 7, "MyStation", "direct")


def test_octet_string_of_255_characters_accepted() -> None:
    assert len(control_from_message({"kind": "octet_string", "index": 0, "text": "x" * 255}).text) == 255


async def test_frame_detail(client: TestClient) -> None:
    ws = await connected(client)
    await ws.send_json({"type": "log_page", "before": 1000, "limit": 100})
    entries = (await receive(ws, "log_page"))["entries"]
    frame = next(e for e in entries if e["kind"] == "frame")
    await ws.send_json({"type": "frame", "number": frame["number"]})
    detail = await receive(ws, "frame")
    assert detail["number"] == frame["number"]
    assert detail["hex"].startswith("05 64")
    assert detail["tree"][0]["label"].startswith("Link:")
    assert detail["tree"][0]["spans"] == [[0, 10]]


async def test_download_text_and_pcap(client: TestClient) -> None:
    await connected(client)
    text = await client.get("/download/log.txt")
    assert text.status == 200 and "attachment" in text.headers["Content-Disposition"]
    assert "RESET_LINK_STATE" in await text.text()
    pcap = await client.get("/download/log.pcap")
    assert (await pcap.read())[:4] == bytes.fromhex("d4c3b2a1")


async def _read_analog_2(ws: Any, peers: Peers, value: float = 4.5) -> None:
    def reply(request: bytes) -> bytes:
        return analog_response(seq=request[0] & 0x0F, fir=True, fin=True, con=False, index=2, value=value)

    responder = answer_requests(peers.peers[-1], 1, {FunctionCode.READ: reply})
    await ws.send_json({"type": "read", "kind": "integrity"})
    await receive(ws, "points")
    await responder


async def test_point_history_on_request(client: TestClient, peers: Peers) -> None:
    ws = await connected(client)
    await _read_analog_2(ws, peers, 4.5)
    await _read_analog_2(ws, peers, 5.5)
    await ws.send_json({"type": "history", "point_type": "analog_input", "index": 2})
    history = await receive(ws, "history")
    assert (history["point_type"], history["index"]) == ("analog_input", 2)
    assert [row["value"] for row in history["rows"]] == [4.5, 5.5]
    assert all("received" in row for row in history["rows"])


@pytest.mark.parametrize(
    "message",
    [
        {"type": "history", "point_type": "nonsense", "index": 2},
        {"type": "history", "point_type": "analog_input", "index": -1},
    ],
)
async def test_bad_history_request(client: TestClient, message: dict[str, Any]) -> None:
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    await ws.send_json(message)
    assert (await receive(ws, "error"))["request_type"] == "history"


async def test_download_point_history_csv(client: TestClient, peers: Peers) -> None:
    ws = await connected(client)
    await _read_analog_2(ws, peers)
    response = await client.get("/download/history.csv", params={"type": "analog_input", "index": "2"})
    assert response.status == 200
    assert "attachment" in response.headers["Content-Disposition"]
    assert "filename=dnp3-analog_input-2-" in response.headers["Content-Disposition"]
    assert response.headers["Content-Disposition"].endswith(".csv")
    lines = (await response.text()).splitlines()
    assert lines[0].startswith("received,value") and ",4.5," in lines[1]


@pytest.mark.parametrize(
    "params", [{}, {"type": "analog_input"}, {"type": "x", "index": "1"}, {"type": "counter", "index": "a"}]
)
async def test_bad_history_download(client: TestClient, params: dict[str, str]) -> None:
    response = await client.get("/download/history.csv", params=params)
    assert response.status == 400


async def test_download_pcap_before_any_connect(client: TestClient) -> None:
    pcap = await client.get("/download/log.pcap")
    assert pcap.status == 200


async def test_scans_update_saved_and_pushed(client: TestClient, tmp_path: Path) -> None:
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    await ws.send_json({"type": "scans", "scans": [{"id": "x", "kind": "class2", "interval": 30}]})
    scans = await receive(ws, "scans")
    assert [s["id"] for s in scans["scans"]] == ["x"] and scans["scans"][0]["due_in"] is None
    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert saved["scans"][0]["id"] == "x"


async def test_log_clear(client: TestClient) -> None:
    ws = await connected(client)
    await ws.send_json({"type": "log_clear"})
    await receive(ws, "log_cleared")
    await ws.send_json({"type": "log_page", "before": 10_000, "limit": 100})
    assert (await receive(ws, "log_page"))["entries"] == []


async def test_disconnect(client: TestClient) -> None:
    ws = await connected(client)
    await ws.send_json({"type": "disconnect"})
    status = await until_status(ws, "offline")
    assert status["status"]["error"] is None


async def test_corrupt_settings_file_starts_with_warning(tmp_path: Path, peers: Peers) -> None:
    (tmp_path / "settings.json").write_text("{oops", encoding="utf-8")
    app = create_app(data_dir=tmp_path, channel_factory=peers.factory)
    async with TestClient(TestServer(app)) as client:
        ws = await client.ws_connect("/ws")
        snapshot = await receive(ws, "snapshot")
        assert snapshot["warning"] and "settings.json" in snapshot["warning"]
        assert any(e["error"] for e in snapshot["log"])


async def test_failed_settings_save_still_connects(tmp_path: Path, peers: Peers) -> None:
    (tmp_path / "settings.json").mkdir()  # nothing can be written where the file should go
    app = create_app(data_dir=tmp_path, channel_factory=peers.factory)
    async with TestClient(TestServer(app)) as client:
        ws = await client.ws_connect("/ws")
        await receive(ws, "snapshot")
        await ws.send_json({"type": "connect", "connection": CONNECTION})
        error = await receive(ws, "error")
        assert "settings" in error["message"]
        await until_status(ws, "online")


async def test_cross_origin_websocket_refused(client: TestClient) -> None:
    with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
        await client.ws_connect("/ws", headers={"Origin": "http://evil.example"})
    assert refused.value.status == 403
    host = f"{client.host}:{client.port}"
    ws = await client.ws_connect("/ws", headers={"Origin": f"http://{host}"})
    await receive(ws, "snapshot")


async def test_new_tab_gets_entries_logged_while_its_snapshot_is_sent(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_state = client.app[STATE]
    original = web.WebSocketResponse.send_json

    async def send_json(self: web.WebSocketResponse, data: Any, *args: Any, **kwargs: Any) -> None:
        await original(self, data, *args, **kwargs)
        if data.get("type") == "snapshot":
            app_state.log.add_event("logged during the snapshot", 0.0)
            app_state.flush()

    monkeypatch.setattr(web.WebSocketResponse, "send_json", send_json)
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    log = await receive(ws, "log")
    assert [e["summary"] for e in log["entries"]] == ["logged during the snapshot"]


async def test_connect_tells_browsers_to_clear_points(client: TestClient) -> None:
    ws = await client.ws_connect("/ws")
    await receive(ws, "snapshot")
    await ws.send_json({"type": "connect", "connection": CONNECTION})
    await receive(ws, "points_cleared")


PROFILE_SAMPLE = Path(__file__).parent / "data" / "profile_sample.xml"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


async def opened(client: TestClient) -> tuple[Any, dict[str, Any]]:
    # Browsers have no receive limit; the test client's 4 MiB default would refuse a large profile.
    ws = await client.ws_connect("/ws", max_msg_size=0)
    return ws, await receive(ws, "snapshot")


async def load_sample(ws: Any) -> dict[str, Any]:
    await ws.send_json({"type": "profile_load", "name": "dev.xml", "data": b64(PROFILE_SAMPLE.read_bytes())})
    return (await receive(ws, "profile"))["profile"]  # type: ignore[no-any-return]


async def test_no_profile_in_first_snapshot(client: TestClient) -> None:
    _, snapshot = await opened(client)
    assert snapshot["profile"] is None


async def test_profile_load_saved_and_broadcast(client: TestClient, tmp_path: Path) -> None:
    ws1, _ = await opened(client)
    ws2, _ = await opened(client)
    for profile in (await load_sample(ws1), (await receive(ws2, "profile"))["profile"]):
        assert profile["source"] == "dev.xml" and len(profile["points"]) == 8
    assert (tmp_path / "profile.json").exists()


@pytest.mark.parametrize("name", ["uploads/dev.xml", r"C:\x\dev.xml"])
async def test_profile_load_keeps_only_the_file_name(client: TestClient, name: str) -> None:
    ws, _ = await opened(client)
    await ws.send_json({"type": "profile_load", "name": name, "data": b64(PROFILE_SAMPLE.read_bytes())})
    assert (await receive(ws, "profile"))["profile"]["source"] == "dev.xml"


async def test_profile_survives_restart_and_connect(tmp_path: Path, peers: Peers) -> None:
    async with TestClient(TestServer(create_app(data_dir=tmp_path, channel_factory=peers.factory))) as client:
        ws, _ = await opened(client)
        await load_sample(ws)
    async with TestClient(TestServer(create_app(data_dir=tmp_path, channel_factory=peers.factory))) as client:
        await connected(client)
        _, snapshot = await opened(client)
        assert len(snapshot["profile"]["points"]) == 8


async def test_profile_clear(client: TestClient, tmp_path: Path) -> None:
    ws1, _ = await opened(client)
    ws2, _ = await opened(client)
    await load_sample(ws1)
    await ws1.send_json({"type": "profile_clear"})
    for ws in (ws1, ws2):
        while (message := await receive(ws, "profile"))["profile"] is not None:
            pass
        assert message["profile"] is None
    assert not (tmp_path / "profile.json").exists()


@pytest.mark.parametrize(
    "message",
    [
        {"type": "profile_load", "name": "x.xml", "data": b64(b"<DNP3DeviceProf")},
        {"type": "profile_load", "name": "x.xml", "data": b64(b"<other/>")},
        {"type": "profile_load", "name": "x.xml", "data": "%%%"},
        {"type": "profile_load", "name": 3, "data": ""},
        {"type": "profile_load", "name": "", "data": ""},
        {"type": "profile_load", "name": "x.xml"},
        {"type": "profile_load", "name": "x.xml", "data": "A" * 13_333_340},
    ],
)
async def test_bad_profile_keeps_current(client: TestClient, message: dict[str, Any]) -> None:
    ws, _ = await opened(client)
    await load_sample(ws)
    await ws.send_json(message)
    error = await receive(ws, "error")
    assert error["message"] and error["request_type"] == "profile_load"
    _, snapshot = await opened(client)
    assert snapshot["profile"]["source"] == "dev.xml"


async def test_corrupt_profile_file_warns(tmp_path: Path, peers: Peers) -> None:
    (tmp_path / "profile.json").write_text("{oops", encoding="utf-8")
    async with TestClient(TestServer(create_app(data_dir=tmp_path, channel_factory=peers.factory))) as client:
        ws, snapshot = await opened(client)
        assert snapshot["profile"] is None
        assert "profile.json" in snapshot["warning"]
        assert any("profile.json" in e["summary"] for e in snapshot["log"] if e["error"])
        await load_sample(ws)
        _, snapshot = await opened(client)
        assert snapshot["warning"] is None


async def test_failed_profile_save_still_loads(tmp_path: Path, peers: Peers) -> None:
    (tmp_path / "profile.json").mkdir()
    async with TestClient(TestServer(create_app(data_dir=tmp_path, channel_factory=peers.factory))) as client:
        ws, _ = await opened(client)
        await ws.send_json({"type": "profile_load", "name": "dev.xml", "data": b64(PROFILE_SAMPLE.read_bytes())})
        assert "profile" in (await receive(ws, "error"))["message"]
        _, snapshot = await opened(client)
        assert snapshot["profile"]["source"] == "dev.xml"


def big_profile(points: int) -> bytes:
    rows = "".join(
        f"<dataPoint><index>{i}</index><name>Point {i}</name><description>{'d' * 100}</description></dataPoint>"
        for i in range(points)
    )
    return (
        "<DNP3DeviceProfileDocument><referenceDevice><dataPointsList><analogInputPoints><dataPoints>"
        f"{rows}</dataPoints></analogInputPoints></dataPointsList></referenceDevice></DNP3DeviceProfileDocument>"
    ).encode()


async def test_profile_of_several_megabytes_loads(client: TestClient) -> None:
    data = big_profile(40_000)
    assert len(data) > 6_000_000  # its base64 is past aiohttp's default 4 MiB websocket message limit
    ws, _ = await opened(client)
    await ws.send_json({"type": "profile_load", "name": "big.xml", "data": b64(data)})
    assert len((await receive(ws, "profile", timeout=30.0))["profile"]["points"]) == 40_000


async def test_status_counts_down_to_the_next_retry(tmp_path: Path) -> None:
    def refuse(settings: ConnectionSettings) -> Channel:
        raise ChannelError("connection refused")

    async with TestClient(TestServer(create_app(data_dir=tmp_path, channel_factory=refuse))) as client:
        ws = await client.ws_connect("/ws")
        await receive(ws, "snapshot")
        await ws.send_json({"type": "connect", "connection": {**CONNECTION, "auto_reconnect": True}})
        while (status := (await receive(ws, "status"))["status"])["retry_in"] is None:
            pass
        assert status["state"] == "offline" and 0 < status["retry_in"] <= 1.0
        assert (await (await client.ws_connect("/ws")).receive_json())["status"]["retry_in"] > 0
        await ws.send_json({"type": "disconnect"})
        while (await receive(ws, "status"))["status"]["retry_in"] is not None:
            pass
