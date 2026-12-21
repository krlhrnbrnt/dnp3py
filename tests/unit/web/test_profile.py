"""Reading a DNP3 Device Profile's point list."""

from __future__ import annotations

from pathlib import Path

import pytest

from dnp3.web.points import PointType
from dnp3.web.profile import (
    MAX_PROFILE_BYTES,
    ProfileError,
    ProfilePoint,
    load_profile,
    parse_profile,
    profile_from_dict,
    profile_to_dict,
    save_profile,
)

SAMPLE = Path(__file__).parent / "data" / "profile_sample.xml"
NAMESPACE = ' xmlns="http://www.dnp3.org/DNP3/DeviceProfile/July2012"'


def doc(body: str) -> bytes:
    """A profile whose dataPointsList holds `body`."""
    return (
        f"<DNP3DeviceProfileDocument{NAMESPACE}><referenceDevice><dataPointsList>"
        f"{body}</dataPointsList></referenceDevice></DNP3DeviceProfileDocument>"
    ).encode()


def keys(points: tuple[ProfilePoint, ...]) -> list[tuple[PointType, int]]:
    return [(point.type, point.index) for point in points]


def test_sample_points() -> None:
    profile = parse_profile(SAMPLE.read_bytes(), "profile_sample.xml")
    assert profile.source == "profile_sample.xml"
    by_key = {(p.type, p.index): p for p in profile.points}
    assert set(by_key) == {
        (PointType.BINARY_INPUT, 0),
        (PointType.BINARY_INPUT, 1),
        (PointType.ANALOG_INPUT, 0),
        (PointType.ANALOG_INPUT, 3),
        (PointType.COUNTER, 0),
        (PointType.FROZEN_COUNTER, 0),
        (PointType.BINARY_OUTPUT, 0),
        (PointType.ANALOG_OUTPUT, 0),
    }
    assert len(profile.points) == 8
    bi = by_key[(PointType.BINARY_INPUT, 0)]
    assert (bi.name, bi.description, bi.state0, bi.state1) == ("Breaker 1 status", "Main breaker", "Open", "Closed")
    ai = by_key[(PointType.ANALOG_INPUT, 0)]
    assert (ai.name, ai.units, ai.scale_factor, ai.scale_offset) == ("Bus voltage", "kV", 0.1, 0.0)
    assert by_key[(PointType.ANALOG_INPUT, 3)].scale_factor is None
    assert by_key[(PointType.ANALOG_INPUT, 3)].scale_offset is None
    assert by_key[(PointType.FROZEN_COUNTER, 0)].name == "Energy"


def test_points_sorted_by_type_then_index() -> None:
    profile = parse_profile(
        doc(
            "<analogInputPoints><dataPoint><index>5</index></dataPoint><dataPoint><index>2</index></dataPoint>"
            "</analogInputPoints><binaryInputPoints><dataPoint><index>9</index></dataPoint></binaryInputPoints>"
        ),
        "x.xml",
    )
    assert keys(profile.points) == [
        (PointType.BINARY_INPUT, 9),
        (PointType.ANALOG_INPUT, 2),
        (PointType.ANALOG_INPUT, 5),
    ]


def test_no_namespace_parses_the_same() -> None:
    plain = SAMPLE.read_bytes().replace(NAMESPACE.encode(), b"")
    assert parse_profile(plain, "s.xml") == parse_profile(SAMPLE.read_bytes(), "s.xml")


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_bom_and_utf16(encoding: str) -> None:
    text = SAMPLE.read_text(encoding="utf-8").replace('encoding="utf-8"', f'encoding="{encoding.removesuffix("-sig")}"')
    assert parse_profile(text.encode(encoding), "s.xml") == parse_profile(SAMPLE.read_bytes(), "s.xml")


def test_empty_point_lists_give_no_points() -> None:
    body = "".join(
        f"<{section}><dataPoints /></{section}>"
        for section in ("binaryInputPoints", "counterPoints", "analogInputPoints", "octetStringPoints")
    )
    assert parse_profile(doc(body), "x.xml").points == ()


def test_octet_string_and_double_bit_sections() -> None:
    profile = parse_profile(
        doc(
            "<doubleBitInputPoints><dataPoint><index>1</index></dataPoint></doubleBitInputPoints>"
            "<octetStringPoints><dataPoint><index>2</index></dataPoint></octetStringPoints>"
            "<virtualTerminalPoints><dataPoint><index>3</index></dataPoint></virtualTerminalPoints>"
        ),
        "x.xml",
    )
    assert keys(profile.points) == [(PointType.DOUBLE_BIT, 1), (PointType.OCTET_STRING, 2)]


@pytest.mark.parametrize(("text", "frozen"), [("true", True), (" TRUE ", True), ("1", True), ("false", False)])
def test_frozen_counter_flag(text: str, frozen: bool) -> None:
    profile = parse_profile(
        doc(
            f"<counterPoints><dataPoint><index>4</index>"
            f"<frozenCounterExists>{text}</frozenCounterExists></dataPoint></counterPoints>"
        ),
        "x.xml",
    )
    assert ((PointType.FROZEN_COUNTER, 4) in keys(profile.points)) is frozen


def test_nested_names_are_not_point_fields() -> None:
    profile = parse_profile(
        doc(
            "<binaryOutputPoints><dataPoint><index>0</index>"
            "<supportedControlOperations><supportPulseOn /></supportedControlOperations>"
            "</dataPoint></binaryOutputPoints>"
        ),
        "x.xml",
    )
    assert profile.points[0].name == ""


def test_doctype_refused() -> None:
    laughs = (
        b'<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]>'
        b"<DNP3DeviceProfileDocument>&b;</DNP3DeviceProfileDocument>"
    )
    with pytest.raises(ProfileError, match=r"^profiles with a DOCTYPE are refused$"):
        parse_profile(laughs, "x.xml")


def _bi(points: str) -> bytes:
    return doc(f"<binaryInputPoints><dataPoints>{points}</dataPoints></binaryInputPoints>")


@pytest.mark.parametrize(
    ("xml", "message"),
    [
        (b"not xml", "not valid XML"),
        (b"<DNP3DeviceProfileDocument>", "not valid XML"),
        (b"<other/>", "not a DNP3 device profile"),
        (b"<DNP3DeviceProfileDocument/>", "no dataPointsList"),
        (_bi("<dataPoint><name>x</name></dataPoint>"), "binaryInputPoints: a dataPoint element has no index"),
        (_bi("<dataPoint><index>70000</index></dataPoint>"), "binaryInputPoints: index 70000"),
        (_bi("<dataPoint><index>-1</index></dataPoint>"), "binaryInputPoints: index -1"),
        (_bi("<dataPoint><index>x</index></dataPoint>"), "binaryInputPoints: index"),
        (
            _bi("<dataPoint><index>2</index></dataPoint><dataPoint><index>2</index></dataPoint>"),
            "binaryInputPoints: index 2 appears twice",
        ),
        (
            doc("<analogInputPoints><dataPoint><index>1</index><scaleFactor>big</scaleFactor></dataPoint>"),
            "not valid XML",
        ),
        (
            doc(
                "<analogInputPoints><dataPoint><index>1</index><scaleFactor>big</scaleFactor></dataPoint></analogInputPoints>"
            ),
            "analogInputPoints index 1: scaleFactor",
        ),
        (
            doc(
                "<analogInputPoints><dataPoint><index>1</index><scaleOffset>nan</scaleOffset></dataPoint></analogInputPoints>"
            ),
            "analogInputPoints index 1: scaleOffset",
        ),
    ],
)
def test_bad_profiles(xml: bytes, message: str) -> None:
    with pytest.raises(ProfileError, match=message):
        parse_profile(xml, "x.xml")


def test_too_large() -> None:
    with pytest.raises(ProfileError, match="larger than"):
        parse_profile(b" " * (MAX_PROFILE_BYTES + 1), "x.xml")


def test_round_trip(tmp_path: Path) -> None:
    profile = parse_profile(SAMPLE.read_bytes(), "s.xml")
    save_profile(tmp_path / "profile.json", profile)
    assert load_profile(tmp_path / "profile.json") == (profile, None)


def test_dict_round_trip() -> None:
    profile = parse_profile(SAMPLE.read_bytes(), "s.xml")
    data = profile_to_dict(profile)
    assert data["source"] == "s.xml"
    assert data["points"][0] == {
        "type": "binary_input",
        "index": 0,
        "name": "Breaker 1 status",
        "description": "Main breaker",
        "units": "",
        "scale_factor": None,
        "scale_offset": None,
        "state0": "Open",
        "state1": "Closed",
        "control_operations": [],
        "control_modes": [],
    }
    assert profile_from_dict(data) == profile


def test_missing_file_is_no_profile(tmp_path: Path) -> None:
    assert load_profile(tmp_path / "profile.json") == (None, None)


def test_save_none_deletes(tmp_path: Path) -> None:
    path = tmp_path / "profile.json"
    save_profile(path, parse_profile(SAMPLE.read_bytes(), "s.xml"))
    save_profile(path, None)
    assert not path.exists()
    save_profile(path, None)


def test_unreadable_file_warns(tmp_path: Path) -> None:
    (tmp_path / "profile.json").mkdir()
    profile, warning = load_profile(tmp_path / "profile.json")
    assert profile is None and warning is not None and "cannot read" in warning


@pytest.mark.parametrize(
    "text",
    [
        "{oops",
        "[]",
        '{"points": []}',
        '{"source": "s", "points": {}}',
        '{"source": "s", "points": [1]}',
        '{"source": "s", "points": [{"type": "nope", "index": 0}]}',
        '{"source": "s", "points": [{"type": "counter", "index": -1}]}',
        '{"source": "s", "points": [{"type": "counter", "index": true}]}',
        '{"source": "s", "points": [{"type": "counter", "index": 0, "name": 5}]}',
        '{"source": "s", "points": [{"type": "analog_input", "index": 0, "scale_factor": "x"}]}',
        '{"source": "s", "points": [{"type": "analog_input", "index": 0, "scale_factor": [1]}]}',
        '{"source": "s", "points": [{"type": "counter", "index": 0}, {"type": "counter", "index": 0}]}',
    ],
)
def test_bad_file_warns(tmp_path: Path, text: str) -> None:
    (tmp_path / "profile.json").write_text(text, encoding="utf-8")
    profile, warning = load_profile(tmp_path / "profile.json")
    assert profile is None and warning is not None and "profile.json" in warning


@pytest.mark.parametrize("encoding", ["Shift_JIS", "GB2312", "foo", "idna"])
def test_unsupported_encoding_declaration_is_a_profile_error(encoding: str) -> None:
    xml = f'<?xml version="1.0" encoding="{encoding}"?><DNP3DeviceProfileDocument/>'.encode("ascii")
    with pytest.raises(ProfileError, match="not valid XML"):
        parse_profile(xml, "x.xml")


def test_ten_megabytes_is_the_limit() -> None:
    assert MAX_PROFILE_BYTES == 10_000_000


def test_type_named_point_elements() -> None:
    # Schema 2.11 profiles name each point after its type instead of "dataPoint".
    profile = parse_profile(
        doc(
            "<binaryInputPoints><configuration><pointListDefinition /></configuration><dataPoints>"
            "<binaryInput><index>0</index><name>Breaker</name></binaryInput>"
            "<binaryInput><index>1</index><name>Door</name></binaryInput>"
            "</dataPoints></binaryInputPoints>"
            "<analogInputPoints><dataPoints>"
            "<analogInput><index>2</index><name>Volts</name><units>V</units></analogInput>"
            "</dataPoints></analogInputPoints>"
        ),
        "x.xml",
    )
    assert [(p.type, p.index, p.name) for p in profile.points] == [
        (PointType.BINARY_INPUT, 0, "Breaker"),
        (PointType.BINARY_INPUT, 1, "Door"),
        (PointType.ANALOG_INPUT, 2, "Volts"),
    ]


def test_point_element_without_index_is_named_in_the_error() -> None:
    with pytest.raises(ProfileError, match="binaryInputPoints: a binaryInput element has no index"):
        parse_profile(
            doc(
                "<binaryInputPoints><dataPoints><binaryInput><name>x</name></binaryInput></dataPoints></binaryInputPoints>"
            ),
            "x.xml",
        )


def _output(operations: str) -> bytes:
    return doc(
        "<binaryOutputPoints><dataPoints><binaryOutput><index>0</index>"
        f"{operations}</binaryOutput></dataPoints></binaryOutputPoints>"
    )


def test_binary_output_lists_its_supported_operations() -> None:
    profile = parse_profile(
        _output(
            "<supportedControlOperations><supportLatchOff /><supportSelectOperate />"
            "<supportLatchOn /><supportPulseOn>false</supportPulseOn><supportTrip>0</supportTrip>"
            "<supportClose>TRUE</supportClose><somethingElse /></supportedControlOperations>"
        ),
        "x.xml",
    )
    point = profile.points[0]
    assert point.control_operations == ("latch_on", "latch_off", "close")
    assert point.control_modes == ("sbo",)


def test_operations_and_modes_come_in_a_fixed_order() -> None:
    profile = parse_profile(
        _output(
            "<supportedControlOperations><supportTrip /><supportClose /><supportPulseOff /><supportPulseOn />"
            "<supportLatchOff /><supportLatchOn /><supportDirectOperate /><supportSelectOperate />"
            "</supportedControlOperations>"
        ),
        "x.xml",
    )
    point = profile.points[0]
    assert point.control_operations == ("latch_on", "latch_off", "pulse_on", "pulse_off", "close", "trip")
    assert point.control_modes == ("sbo", "direct")


@pytest.mark.parametrize("operations", ["", "<supportedControlOperations />"])
def test_point_without_supported_operations_lists_none(operations: str) -> None:
    point = parse_profile(_output(operations), "x.xml").points[0]
    assert point.control_operations == ()
    assert point.control_modes == ()


def test_only_binary_outputs_get_control_operations() -> None:
    profile = parse_profile(
        doc(
            "<analogOutputPoints><dataPoints><analogOutput><index>0</index>"
            "<supportedControlOperations><supportLatchOn /></supportedControlOperations>"
            "</analogOutput></dataPoints></analogOutputPoints>"
        ),
        "x.xml",
    )
    assert profile.points[0].control_operations == ()


def test_control_operations_survive_a_save_and_load() -> None:
    profile = parse_profile(
        _output("<supportedControlOperations><supportLatchOn /><supportDirectOperate /></supportedControlOperations>"),
        "x.xml",
    )
    data = profile_to_dict(profile)
    assert data["points"][0]["control_operations"] == ["latch_on"]
    assert data["points"][0]["control_modes"] == ["direct"]
    assert profile_from_dict(data) == profile


def test_saved_profile_without_control_keys_loads() -> None:
    data = {"source": "s", "points": [{"type": "binary_output", "index": 0}]}
    point = profile_from_dict(data).points[0]
    assert point.control_operations == ()
    assert point.control_modes == ()


@pytest.mark.parametrize("field, value", [("control_operations", ["jump"]), ("control_modes", "sbo")])
def test_bad_control_operations_refused(field: str, value: object) -> None:
    data = {"source": "s", "points": [{"type": "binary_output", "index": 0, field: value}]}
    with pytest.raises(ProfileError, match=field):
        profile_from_dict(data)
