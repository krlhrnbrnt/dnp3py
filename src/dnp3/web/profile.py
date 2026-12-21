"""The point list of a DNP3 Device Profile document (the DNP3 XML schema).

Only part 5 of the profile, the data points list, is read: index, name,
description, units, scaling and binary state names per point, plus the control
operations and modes each binary output supports (the `support*` children of
its `supportedControlOperations`). Everything else in the document is ignored.

The parser matches elements by local name and takes as points every element
inside a `dataPoints` element, plus any `dataPoint` directly under its
point-type section: schema versions use different namespace URIs and point
element names (`dataPoint` in older versions, `binaryInput`, `analogInput` and
so on in 2.11), and tools that write profiles differ in where they put the
points.
"""

from __future__ import annotations

import json
import math

# ElementTree on its own expands entities; `_Builder.doctype` refuses any DOCTYPE, so none can be declared.
import xml.etree.ElementTree as ET  # nosec B405
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from dnp3.web.points import PointType
from dnp3.web.settings import write_json_atomic

MAX_PROFILE_BYTES = 10_000_000
MAX_INDEX = 65535

_SECTIONS = {
    "binaryInputPoints": PointType.BINARY_INPUT,
    "doubleBitInputPoints": PointType.DOUBLE_BIT,
    "binaryOutputPoints": PointType.BINARY_OUTPUT,
    "counterPoints": PointType.COUNTER,
    "analogInputPoints": PointType.ANALOG_INPUT,
    "analogOutputPoints": PointType.ANALOG_OUTPUT,
    "octetStringPoints": PointType.OCTET_STRING,
}
# Operation and mode codes in display order, keyed by the profile element that declares support.
_OPERATIONS = {
    "supportLatchOn": "latch_on",
    "supportLatchOff": "latch_off",
    "supportPulseOn": "pulse_on",
    "supportPulseOff": "pulse_off",
    "supportClose": "close",
    "supportTrip": "trip",
}
_MODES = {"supportSelectOperate": "sbo", "supportDirectOperate": "direct"}
_ORDER = {point_type: position for position, point_type in enumerate(PointType)}


class ProfileError(ValueError):
    """The file is not a usable device profile."""


@dataclass(frozen=True)
class ProfilePoint:
    """One point from a profile's data points list.

    Attributes:
        scale_factor: Multiplier from the transmitted value to engineering units; None when not given.
        scale_offset: Offset added after scaling; None when not given.
        state0: Name of the 0 (off) state of a binary point.
        state1: Name of the 1 (on) state of a binary point.
        control_operations: Control operations a binary output supports (latch_on, latch_off, pulse_on,
            pulse_off, close, trip), in that order.
        control_modes: Control modes a binary output supports (sbo, direct), in that order.
    """

    type: PointType
    index: int
    name: str = ""
    description: str = ""
    units: str = ""
    scale_factor: float | None = None
    scale_offset: float | None = None
    state0: str = ""
    state1: str = ""
    control_operations: tuple[str, ...] = ()
    control_modes: tuple[str, ...] = ()


@dataclass(frozen=True)
class PointProfile:
    """A profile's points; `source` is the name of the file they came from."""

    source: str
    points: tuple[ProfilePoint, ...]


class _Builder(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ProfileError("profiles with a DOCTYPE are refused")


def _local(tag: str) -> str:
    return tag.rpartition("}")[2]


def _children(element: ET.Element, name: str) -> Iterator[ET.Element]:
    return (child for child in element if _local(child.tag) == name)


def _fields(point: ET.Element) -> dict[str, str]:
    # Direct children only: nested elements such as a control operation's own name are not point fields.
    return {_local(child.tag): (child.text or "").strip() for child in point}


def _supported(element: ET.Element, codes: dict[str, str]) -> tuple[str, ...]:
    # An empty support element means supported; only an explicit false or 0 withdraws it.
    present = {_local(child.tag) for child in element if (child.text or "").strip().lower() not in ("false", "0")}
    return tuple(code for name, code in codes.items() if name in present)


def _control_support(point: ET.Element) -> tuple[tuple[str, ...], tuple[str, ...]]:
    operations: set[str] = set()
    modes: set[str] = set()
    for supported in _children(point, "supportedControlOperations"):
        operations.update(_supported(supported, _OPERATIONS))
        modes.update(_supported(supported, _MODES))
    return (
        tuple(code for code in _OPERATIONS.values() if code in operations),
        tuple(code for code in _MODES.values() if code in modes),
    )


def _code_list(where: str, data: Mapping[str, object], name: str, known: dict[str, str]) -> tuple[str, ...]:
    value = data.get(name, [])
    if not isinstance(value, list) or any(code not in known.values() for code in value):
        raise ProfileError(f"{where}: {name} must be a list of {', '.join(known.values())}")
    return tuple(code for code in known.values() if code in value)


def check_index(section: str, text: object) -> int:
    """Validate a point index; `section` names the list in the error."""
    try:
        index = int(text) if isinstance(text, str) else text
    except ValueError:
        raise ProfileError(f"{section}: index {text!r} is not a whole number") from None
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index <= MAX_INDEX:
        raise ProfileError(f"{section}: index {text} must be 0 to {MAX_INDEX}")
    return index


def check_number(where: str, name: str, value: object) -> float | None:
    """Validate an optional finite number given as text or a number."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, bool) or not isinstance(value, str | int | float):
            raise ValueError(value)
        number = float(value)
    except ValueError:
        raise ProfileError(f"{where}: {name} {value!r} is not a number") from None
    if not math.isfinite(number):
        raise ProfileError(f"{where}: {name} must be finite")
    return number


def sorted_unique(points: list[ProfilePoint]) -> tuple[ProfilePoint, ...]:
    """Sort by point type then index, refusing a repeated (type, index)."""
    seen: set[tuple[PointType, int]] = set()
    for point in points:
        key = (point.type, point.index)
        if key in seen:
            raise ProfileError(f"{point.type.value}: index {point.index} appears twice")
        seen.add(key)
    return tuple(sorted(points, key=lambda point: (_ORDER[point.type], point.index)))


def _section_points(section: ET.Element, name: str, point_type: PointType) -> Iterator[ProfilePoint]:
    elements = [*_children(section, "dataPoint")]
    # Every child of dataPoints is a point: older schemas call it dataPoint, 2.11 names it after the
    # point type (binaryInput, analogInput, ...).
    for wrapper in _children(section, "dataPoints"):
        elements.extend(wrapper)
    seen: set[int] = set()
    for element in elements:
        fields = _fields(element)
        if "index" not in fields:
            raise ProfileError(f"{name}: a {_local(element.tag)} element has no index")
        index = check_index(name, fields["index"])
        if index in seen:
            raise ProfileError(f"{name}: index {index} appears twice")
        seen.add(index)
        where = f"{name} index {index}"
        operations, modes = _control_support(element) if point_type is PointType.BINARY_OUTPUT else ((), ())
        point = ProfilePoint(
            type=point_type,
            index=index,
            name=fields.get("name", ""),
            description=fields.get("description", ""),
            units=fields.get("units", ""),
            scale_factor=check_number(where, "scaleFactor", fields.get("scaleFactor")),
            scale_offset=check_number(where, "scaleOffset", fields.get("scaleOffset")),
            state0=fields.get("nameState0", ""),
            state1=fields.get("nameState1", ""),
            control_operations=operations,
            control_modes=modes,
        )
        yield point
        if point_type is PointType.COUNTER and fields.get("frozenCounterExists", "").lower() in ("true", "1"):
            yield replace(point, type=PointType.FROZEN_COUNTER)


def parse_profile(data: bytes, source: str) -> PointProfile:
    """Read the data points list of a device profile document."""
    if len(data) > MAX_PROFILE_BYTES:
        raise ProfileError(f"profile is larger than {MAX_PROFILE_BYTES // 1_000_000} MB")
    # The builder refuses any DOCTYPE, so no entities can be declared and expanded.
    parser = ET.XMLParser(target=_Builder())  # nosec B314
    try:
        parser.feed(data)
        root = parser.close()
    except ProfileError:
        raise
    # Expat raises ValueError or LookupError, not ParseError, for a multi-byte or unknown declared encoding.
    except (ET.ParseError, ValueError, LookupError) as exc:
        raise ProfileError(f"not valid XML: {exc}") from None
    if _local(root.tag) != "DNP3DeviceProfileDocument":
        raise ProfileError("not a DNP3 device profile: the root element is not DNP3DeviceProfileDocument")
    points_list = next((e for e in root.iter() if _local(e.tag) == "dataPointsList"), None)
    if points_list is None:
        raise ProfileError("the profile has no dataPointsList")
    points: list[ProfilePoint] = []
    for section in points_list:
        name = _local(section.tag)
        if name in _SECTIONS:
            points.extend(_section_points(section, name, _SECTIONS[name]))
    return PointProfile(source, sorted_unique(points))


def profile_to_dict(profile: PointProfile) -> dict[str, Any]:
    return {
        "source": profile.source,
        "points": [
            asdict(point)
            | {
                "type": point.type.value,
                "control_operations": list(point.control_operations),
                "control_modes": list(point.control_modes),
            }
            for point in profile.points
        ],
    }


def _text(where: str, data: Mapping[str, object], name: str) -> str:
    value = data.get(name, "")
    if not isinstance(value, str):
        raise ProfileError(f"{where}: {name} must be text")
    return value


def profile_from_dict(data: Mapping[str, object]) -> PointProfile:
    """Rebuild a profile from `profile_to_dict` output, holding it to the same rules as a parsed file."""
    source = data.get("source")
    items = data.get("points")
    if not isinstance(source, str) or not isinstance(items, list):
        raise ProfileError("a profile needs a source name and a list of points")
    points = []
    for item in items:
        if not isinstance(item, dict):
            raise ProfileError("each point must be an object")
        try:
            point_type = PointType(str(item.get("type")))
        except ValueError:
            raise ProfileError(f"unknown point type {item.get('type')!r}") from None
        index = check_index(point_type.value, item.get("index"))
        where = f"{point_type.value} index {index}"
        points.append(
            ProfilePoint(
                type=point_type,
                index=index,
                name=_text(where, item, "name"),
                description=_text(where, item, "description"),
                units=_text(where, item, "units"),
                scale_factor=check_number(where, "scale_factor", item.get("scale_factor")),
                scale_offset=check_number(where, "scale_offset", item.get("scale_offset")),
                state0=_text(where, item, "state0"),
                state1=_text(where, item, "state1"),
                control_operations=_code_list(where, item, "control_operations", _OPERATIONS),
                control_modes=_code_list(where, item, "control_modes", _MODES),
            )
        )
    return PointProfile(source, sorted_unique(points))


def load_profile(path: Path) -> tuple[PointProfile | None, str | None]:
    """Load the saved profile; an unusable file gives no profile and a warning."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"cannot read {path}: {exc}; no profile loaded"
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ProfileError("top level must be an object")
        return profile_from_dict(data), None
    except ValueError as exc:
        return None, f"ignored {path}: {exc}; no profile loaded"


def save_profile(path: Path, profile: PointProfile | None) -> None:
    """Save the profile, or delete the saved one when `profile` is None."""
    if profile is None:
        path.unlink(missing_ok=True)
    else:
        write_json_atomic(path, profile_to_dict(profile))
