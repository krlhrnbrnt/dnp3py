"""The web master's quick control buttons and last control per point, run in Node."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

CONTROLS = Path(__file__).resolve().parents[3] / "src" / "dnp3" / "web" / "static" / "controls.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the browser module")


def call(function: str, *args: Any) -> Any:
    script = (
        f"import * as controls from {json.dumps(CONTROLS.as_uri())};"
        f"const args = JSON.parse(process.argv[1]);"
        f"process.stdout.write(JSON.stringify(controls.{function}(...args)));"
    )
    done = subprocess.run(
        ["node", "--input-type=module", "-e", script, json.dumps(args)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(done.stdout)


def result(time: float, kind: str, index: int, outstation: str) -> dict[str, Any]:
    return {"time": time, "request": {"kind": kind, "index": index}, "outstation": outstation}


def test_profile_operations_in_fixed_order() -> None:
    point = {"control_operations": ["trip", "latch_on", "pulse_on"], "control_modes": []}
    assert call("quickOperations", point, ["pulse_off"]) == ["latch_on", "pulse_on", "trip"]


@pytest.mark.parametrize("point", [None, {"control_operations": [], "control_modes": []}])
def test_without_profile_operations_repeat_the_last_two_in_fixed_order(point: Any) -> None:
    assert call("quickOperations", point, []) == ["latch_on", "latch_off"]
    assert call("quickOperations", point, ["pulse_on"]) == ["latch_on", "pulse_on"]
    assert call("quickOperations", point, ["latch_off", "pulse_on"]) == ["latch_off", "pulse_on"]


def test_quick_order_does_not_depend_on_which_was_sent_last() -> None:
    assert call("quickOperations", None, ["latch_off", "latch_on"]) == ["latch_on", "latch_off"]
    assert call("quickOperations", None, ["latch_on", "latch_off"]) == ["latch_on", "latch_off"]


def test_remember_keeps_two_different_newest_first() -> None:
    assert call("rememberOperation", ["latch_on", "latch_off"], "latch_off") == ["latch_off", "latch_on"]
    assert call("rememberOperation", ["latch_on", "latch_off"], "pulse_on") == ["pulse_on", "latch_on"]


@pytest.mark.parametrize(
    "modes, checked, mode",
    [(["sbo"], False, "sbo"), (["direct"], True, "direct"), ([], True, "sbo"), (["sbo", "direct"], False, "direct")],
)
def test_mode_follows_the_profile_when_it_allows_only_one(modes: list[str], checked: bool, mode: str) -> None:
    assert call("quickMode", {"control_operations": [], "control_modes": modes}, checked) == mode


def test_mode_without_a_point_follows_the_checkbox() -> None:
    assert call("quickMode", None, True) == "sbo"
    assert call("quickMode", None, False) == "direct"


def test_last_control_per_point_for_this_outstation_only() -> None:
    controls = [
        result(1, "crob", 0, "a:1/1"),
        result(3, "crob", 0, "a:1/1"),
        result(2, "crob", 1, "b:1/1"),
        result(2, "analog", 0, "a:1/1"),
    ]
    last = call("lastControls", controls, "a:1/1")
    assert sorted(last) == ["analog_output:0", "binary_output:0"]
    assert last["binary_output:0"]["time"] == 3


def test_keys_and_labels() -> None:
    assert call("controlKey", {"kind": "analog", "index": 2}) == "analog_output:2"
    assert call("controlKey", {"kind": "crob", "index": 1}) == "binary_output:1"
    assert call("controlKey", {"kind": "octet_string", "index": 0}) == "octet_string:0"
    assert call("outstationLabel", {"host": "h", "port": 20000, "outstation_address": 10}) == "h:20000/10"


def test_outcome_is_the_error_or_the_operated_points_status() -> None:
    req = {"kind": "crob", "index": 3}
    assert call("outcomeText", {"request": req, "error": "timeout", "points": []}) == "timeout"
    ok = {"request": req, "error": None, "points": [{"index": 3, "state": "OPERATE", "status": "SUCCESS"}]}
    assert call("outcomeText", ok) == "success"
    bad = {"request": req, "error": None, "points": [{"index": 3, "state": "SELECT", "status": "NOT_SUPPORTED"}]}
    assert call("outcomeText", bad) == "SELECT NOT_SUPPORTED"
    assert call("outcomeText", {"request": req, "error": None, "points": []}) == ""
    assert call("controlFailed", bad) is True and call("controlFailed", ok) is False


@pytest.mark.parametrize(
    "row, value",
    [(None, 0), ({"value": 12.5}, 12.5), ({"value": -3}, -3), ({"value": "x"}, 0), ({"value": True}, 0)],
)
def test_analog_prefill_is_the_numeric_value_else_zero(row: Any, value: float) -> None:
    assert call("initialValue", row) == value


def test_analog_prefill_shows_a_single_float_as_the_table_does() -> None:
    assert call("initialValue", {"value": 12.300000190734863, "group": 40, "variation": 3}) == 12.3


@pytest.mark.parametrize(
    "text, variation",
    [
        ("4", 1),
        ("-12", 1),
        ("2147483647", 1),
        ("-2147483648", 1),
        ("2147483648", 3),
        ("4.6", 3),
        ("4.0", 3),
        ("1e3", 3),
        ("-0.5", 3),
        ("1e39", 4),
    ],
)
def test_automatic_variation_follows_what_was_typed(text: str, variation: int) -> None:
    assert call("autoVariation", text) == variation


def report(received: float, frame: int) -> dict[str, Any]:
    return {"received": received, "frame": frame}


def test_point_timeline_merges_this_points_commands_by_time() -> None:
    reports = [report(1, 10), report(4, 40)]
    controls = [
        result(3, "crob", 2, "a:1/1"),
        result(2, "crob", 1, "a:1/1"),
        result(2, "crob", 2, "b:1/1"),
        result(2, "analog", 2, "a:1/1"),
    ]
    timeline = call("pointTimeline", reports, controls, "binary_output:2", "a:1/1")
    assert [(entry["kind"], entry["time"]) for entry in timeline] == [("report", 1), ("command", 3), ("report", 4)]
    assert timeline[0]["row"] == reports[0] and timeline[1]["result"] == controls[0]


def test_point_timeline_puts_a_command_before_a_report_at_the_same_time() -> None:
    timeline = call("pointTimeline", [report(5, 50)], [result(5, "analog", 0, "a:1/1")], "analog_output:0", "a:1/1")
    assert [entry["kind"] for entry in timeline] == ["command", "report"]


def test_point_timeline_of_an_input_is_its_reports() -> None:
    timeline = call("pointTimeline", [report(1, 10)], [result(2, "crob", 0, "a:1/1")], "binary_input:0", "a:1/1")
    assert [entry["kind"] for entry in timeline] == ["report"]
