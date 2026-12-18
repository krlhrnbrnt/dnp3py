"""The trend chart's analysis of a point's history, run in Node."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

TREND = Path(__file__).resolve().parents[3] / "src" / "dnp3" / "web" / "static" / "trend.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the browser module")


def call(function: str, *args: Any) -> Any:
    script = (
        f"import * as trend from {json.dumps(TREND.as_uri())};"
        f"const args = JSON.parse(process.argv[1]);"
        f"process.stdout.write(JSON.stringify(trend.{function}(...args)));"
    )
    done = subprocess.run(
        ["node", "--input-type=module", "-e", script, json.dumps(args)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(done.stdout)


def report(received: float, value: float, source: str = "event", timestamp: float | None = None) -> dict[str, Any]:
    return {
        "type": "analog_input",
        "index": 0,
        "value": value,
        "flags": ["ONLINE"],
        "timestamp": timestamp,
        "timestamp_quality": "SYNCHRONIZED" if timestamp is not None else "INVALID",
        "source": source,
        "group": 32 if source != "static" else 30,
        "variation": 1,
        "frame": 1,
        "changed": False,
        "received": received,
        "stale": False,
    }


def test_only_numeric_point_types_trend() -> None:
    assert call("trendable", "analog_input") is True
    assert call("trendable", "counter") is True
    assert call("trendable", "frozen_counter") is True
    assert call("trendable", "analog_output") is True
    assert call("trendable", "binary_input") is False
    assert call("trendable", "octet_string") is False


def test_points_sit_at_event_time_when_stamped_else_at_receipt() -> None:
    rows = [report(10.0, 1, "static"), report(20.5, 2, "event", timestamp=20.0)]
    points = call("analyse", rows, None)["points"]
    assert [p["x"] for p in points] == [10.0, 20.0]
    assert [p["kind"] for p in points] == ["static", "event"]
    assert points[0]["lag"] is None
    assert points[1]["lag"] == pytest.approx(500.0)


def test_points_are_ordered_by_time_even_when_events_arrive_late() -> None:
    rows = [
        report(10.0, 1, "static"),
        report(12.0, 3, "event", timestamp=11.5),
        report(12.0, 2, "event", timestamp=11.0),
    ]
    points = call("analyse", rows, None)["points"]
    assert [p["value"] for p in points] == [1, 2, 3]


def test_unsolicited_reports_count_as_events() -> None:
    rows = [report(1.0, 1, "static"), report(2.0, 5, "unsolicited", timestamp=2.0)]
    points = call("analyse", rows, None)["points"]
    assert points[1]["kind"] == "event" and not points[1]["missed"]


def test_static_change_without_an_event_is_marked_missed() -> None:
    # An integrity poll reads events before static data, so a change it sees that no event
    # reported was either missed or stayed inside the deadband.
    rows = [report(1.0, 10, "static"), report(2.0, 15, "static"), report(3.0, 15, "static")]
    result = call("analyse", rows, None)
    assert [p["missed"] for p in result["points"]] == [False, True, False]
    assert result["stats"]["missed"] == 1


def test_static_change_after_an_event_reporting_it_is_fine() -> None:
    rows = [report(1.0, 10, "static"), report(2.0, 15, "event", timestamp=2.0), report(3.0, 15, "static")]
    assert [p["missed"] for p in call("analyse", rows, None)["points"]] == [False, False, False]


def test_change_inside_the_deadband_is_not_missed() -> None:
    # The outstation compares against the last value it reported as an event.
    rows = [
        report(1.0, 10, "event", timestamp=1.0),
        report(2.0, 11, "static"),
        report(3.0, 12, "static"),
        report(4.0, 13.5, "static"),
    ]
    points = call("analyse", rows, 2)["points"]
    assert [p["missed"] for p in points] == [False, False, False, True]
    assert [p["ref"] for p in points] == [10, 10, 10, 10]


def test_reference_follows_each_event() -> None:
    rows = [report(1.0, 10, "event", timestamp=1.0), report(2.0, 20, "event", timestamp=2.0), report(3.0, 21, "static")]
    points = call("analyse", rows, 2)["points"]
    assert [p["ref"] for p in points] == [10, 20, 20]
    assert not points[2]["missed"]


def test_stats_give_smallest_event_step_and_lag_spread() -> None:
    rows = [
        report(1.1, 10, "event", timestamp=1.0),
        report(2.3, 10.5, "event", timestamp=2.0),
        report(3.2, 12, "event", timestamp=3.0),
        report(3.5, 12, "event", timestamp=3.4),  # flags only: no step
        report(4.0, 30, "static"),
    ]
    stats = call("analyse", rows, None)["stats"]
    assert stats["minEventStep"] == pytest.approx(0.5)
    assert stats["lag"]["min"] == pytest.approx(100.0)
    assert stats["lag"]["max"] == pytest.approx(300.0)
    assert stats["lag"]["median"] == pytest.approx(150.0)


def test_stats_without_events_or_timestamps() -> None:
    stats = call("analyse", [report(1.0, 1, "static")], None)["stats"]
    assert stats["minEventStep"] is None and stats["lag"] is None and stats["missed"] == 0


def test_delta_is_the_change_from_the_previous_report() -> None:
    rows = [report(1.0, 10, "static"), report(2.0, 12.5, "event", timestamp=2.0)]
    points = call("analyse", rows, None)["points"]
    assert points[0]["delta"] is None and points[1]["delta"] == pytest.approx(2.5)


def test_non_numeric_values_are_left_out() -> None:
    rows = [report(1.0, 10, "static"), {**report(2.0, 0, "static"), "value": "oops"}]
    assert len(call("analyse", rows, None)["points"]) == 1


def test_ticks_are_round_numbers_inside_the_range() -> None:
    ticks = call("niceTicks", 0.3, 9.7, 5)
    assert ticks == [2, 4, 6, 8]
    assert call("niceTicks", 5, 5, 5) == [5]
