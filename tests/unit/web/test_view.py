"""How the web master shows values, filters points and times frames, run in Node."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

VIEW = Path(__file__).resolve().parents[3] / "src" / "dnp3" / "web" / "static" / "view.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the browser module")


def call(function: str, *args: Any) -> Any:
    script = (
        f"import * as view from {json.dumps(VIEW.as_uri())};"
        f"const args = JSON.parse(process.argv[1]);"
        f"process.stdout.write(JSON.stringify(view.{function}(...args)));"
    )
    done = subprocess.run(
        ["node", "--input-type=module", "-e", script, json.dumps(args)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(done.stdout)


# 12.3 as a 32-bit float, widened to a double the way the server sends it.
FLOAT32_12_3 = 12.300000190734863


@pytest.mark.parametrize(
    "group, variation",
    [(30, 5), (32, 5), (32, 7), (40, 3), (42, 5), (42, 7)],
)
def test_single_precision_values_show_their_shortest_digits(group: int, variation: int) -> None:
    assert call("formatValue", FLOAT32_12_3, group, variation) == "12.3"


@pytest.mark.parametrize("group, variation", [(30, 6), (32, 6), (32, 8), (40, 4), (42, 6), (42, 8), (30, 1), (0, 0)])
def test_other_values_show_in_full(group: int, variation: int) -> None:
    assert call("formatValue", FLOAT32_12_3, group, variation) == "12.300000190734863"


def test_single_precision_keeps_digits_that_matter() -> None:
    assert call("formatValue", 16777217.0, 30, 5) == "16777217"
    assert call("formatValue", 0.1 + 0.2, 30, 5) == "0.3"
    assert call("formatValue", 1.0000001192092896, 30, 5) == "1.0000001"


@pytest.mark.parametrize(
    "value, text", [(True, "true"), (5, "5"), ('"abc"', '"abc"'), ("DETERMINED_ON", "DETERMINED_ON")]
)
def test_non_float_values_unchanged(value: Any, text: str) -> None:
    assert call("formatValue", value, 30, 5) == text


def row(flags: list[str], stale: bool = False) -> dict[str, Any]:
    return {"flags": flags, "stale": stale}


@pytest.mark.parametrize(
    "reported, problem",
    [
        (row(["ONLINE"]), False),
        (row([]), False),
        (row(["ONLINE"], stale=True), True),
        (row(["ONLINE", "COMM_LOST"]), True),
        (row(["ONLINE", "LOCAL_FORCED"]), True),
        (row(["RESTART"]), True),
        (row(["CHATTER_FILTER"]), True),
        (row(["ONLINE", "CHATTER_FILTER"]), False),
    ],
)
def test_problem_filter(reported: dict[str, Any], problem: bool) -> None:
    assert call("pointShown", "problems", reported, None, False) is problem


def test_problem_filter_skips_unreported_points() -> None:
    assert call("pointShown", "problems", None, {"name": "x"}, True) is False


def test_missing_filter_shows_profile_points_not_reported() -> None:
    point = {"name": "x"}
    assert call("pointShown", "missing", None, point, True) is True
    assert call("pointShown", "missing", row(["ONLINE"]), point, True) is False


def test_extra_filter_shows_reported_points_the_profile_lacks() -> None:
    assert call("pointShown", "extra", row(["ONLINE"]), None, True) is True
    assert call("pointShown", "extra", row(["ONLINE"]), {"name": "x"}, True) is False
    # With no profile loaded no point is extra.
    assert call("pointShown", "extra", row(["ONLINE"]), None, False) is False


def test_all_shows_everything() -> None:
    assert call("pointShown", "all", None, {"name": "x"}, True) is True
    assert call("pointShown", "all", row(["COMM_LOST"]), None, False) is True


def test_bad_flags_are_the_ones_that_need_a_look() -> None:
    assert call("badFlag", "COMM_LOST") is True
    assert call("badFlag", "ONLINE") is False


def entry(number: int, time: float, kind: str = "frame") -> dict[str, Any]:
    return {"number": number, "time": time, "kind": kind}


def test_gap_is_time_since_the_previous_frame() -> None:
    assert call("frameGap", entry(1, 10.0), entry(2, 10.0125)) == pytest.approx(12.5)


def test_gap_skips_link_events() -> None:
    assert call("frameGap", entry(1, 10.0, "event"), entry(2, 10.5)) is None
    assert call("frameGap", entry(1, 10.0), entry(2, 10.5, "event")) is None
    assert call("frameGap", None, entry(2, 10.5)) is None


@pytest.mark.parametrize(
    "ms, text",
    [(0.4, "+0.4 ms"), (12.46, "+12 ms"), (999.4, "+999 ms"), (1250, "+1.25 s"), (61000, "+61.0 s"), (None, "")],
)
def test_gap_text(ms: float | None, text: str) -> None:
    assert call("gapText", ms) == text


def test_gaps_of_a_run_of_entries() -> None:
    entries = [entry(1, 1.0), entry(2, 1.5, "event"), entry(3, 2.0), entry(4, 2.25)]
    assert call("frameGaps", entries, None) == [None, None, 1000, 250]
    # Appended entries are timed from the last frame already shown.
    assert call("frameGaps", entries[2:], entries[0]) == [1000, 250]
