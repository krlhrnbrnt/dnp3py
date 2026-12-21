"""Summaries and layer trees for logged frames."""

from __future__ import annotations

import struct

from dnp3.application.builder import build_integrity_poll, build_response, build_unsolicited_response
from dnp3.application.fragment import ObjectBlock
from dnp3.application.qualifiers import ObjectHeader
from dnp3.core.flags import IIN
from dnp3.web.decode import FragmentDecoder, TreeNode
from dnp3.web.frames import Direction, FrameSplitter, RawFrame
from tests.unit.web.wire import fragment_frames, link_frame, request_frames, reset_link


def raw(data: bytes, direction: Direction) -> RawFrame:
    [frame] = FrameSplitter(direction).feed(data, 1.0)
    return frame


def analog_range_block(start: int, values: list[int]) -> ObjectBlock:
    """g30v2 (16-bit with flags), 1-octet start-stop range."""
    header = ObjectHeader(group=30, variation=2, qualifier=0x00)
    body = bytes([start, start + len(values) - 1]) + b"".join(struct.pack("<Bh", 0x01, v) for v in values)
    return ObjectBlock(header=header, data=body)


def labels(nodes: tuple[TreeNode, ...]) -> list[str]:
    return [node.label.split(":")[0] for node in nodes]


def test_link_only_frame() -> None:
    decode = FragmentDecoder(Direction.TX).decode(raw(reset_link(), Direction.TX))
    assert decode.summary == "RESET_LINK_STATE 1->10"
    assert labels(decode.tree) == ["Link"]
    assert decode.iin is None


def test_read_request_summary() -> None:
    [frame] = request_frames(build_integrity_poll(seq=3))
    decode = FragmentDecoder(Direction.TX).decode(raw(frame, Direction.TX))
    assert decode.summary.startswith("READ seq 3 ")
    assert "g60v1 all" in decode.summary and "g60v2 all" in decode.summary
    assert labels(decode.tree) == ["Link", "Transport", "App"]
    app = decode.tree[2]
    assert len(app.children) == 4
    assert decode.iin is None


def test_response_iin_and_objects() -> None:
    response = build_response((analog_range_block(0, [5, 6, 7]),), iin=IIN.DEVICE_RESTART, seq=4)
    [frame] = fragment_frames(response.to_bytes(), from_master=False)
    decode = FragmentDecoder(Direction.RX).decode(raw(frame, Direction.RX))
    assert decode.summary == "RESPONSE seq 4 IIN DEVICE_RESTART g30v2 [0-2]"
    assert decode.iin == IIN.DEVICE_RESTART
    assert "DEVICE_RESTART" in decode.tree[2].label


def test_unsolicited_response() -> None:
    response = build_unsolicited_response(objects=(analog_range_block(3, [1]),), seq=2)
    [frame] = fragment_frames(response.to_bytes(), from_master=False)
    decode = FragmentDecoder(Direction.RX).decode(raw(frame, Direction.RX))
    assert decode.summary.startswith("UNSOLICITED_RESPONSE seq 2")
    assert "UNS" in decode.tree[2].label


def test_multi_frame_fragment_decodes_on_last_frame() -> None:
    response = build_response((analog_range_block(0, list(range(100))),), seq=1)
    frames = fragment_frames(response.to_bytes(), from_master=False)
    assert len(frames) == 2
    decoder = FragmentDecoder(Direction.RX)
    first = decoder.decode(raw(frames[0], Direction.RX))
    assert first.summary == "segment 1 of fragment"
    last = decoder.decode(raw(frames[1], Direction.RX))
    assert last.summary.startswith("RESPONSE seq 1 g30v2 [0-99]")


def test_garbage_app_layer_keeps_link_and_transport() -> None:
    [frame] = fragment_frames(b"\xc0", from_master=False)
    decode = FragmentDecoder(Direction.RX).decode(raw(frame, Direction.RX))
    assert decode.summary.startswith("app parse error")
    assert labels(decode.tree) == ["Link", "Transport"]


def test_out_of_order_segment_is_reported() -> None:
    response = build_response((analog_range_block(0, list(range(100))),), seq=1)
    frames = fragment_frames(response.to_bytes(), from_master=False)
    decode = FragmentDecoder(Direction.RX).decode(raw(frames[1], Direction.RX))
    assert decode.summary.startswith("segment")
    assert labels(decode.tree) == ["Link", "Transport"]


def test_empty_user_data_frame() -> None:
    decode = FragmentDecoder(Direction.RX).decode(raw(link_frame(b"", from_master=False), Direction.RX))
    assert decode.summary.startswith("UNCONFIRMED_USER_DATA")


def test_junk() -> None:
    decode = FragmentDecoder(Direction.RX).decode(RawFrame(Direction.RX, b"\x00", 0.0, None, "junk"))
    assert decode.summary == "junk, 1 bytes"
    assert decode.tree == ()


def test_bad_frame() -> None:
    decode = FragmentDecoder(Direction.RX).decode(RawFrame(Direction.RX, b"\x05\x64", 0.0, None, "CRC mismatch"))
    assert decode.summary == "bad frame: CRC mismatch"


def covered(frame: bytes, node: TreeNode) -> bytes:
    return b"".join(frame[start:end] for start, end in node.spans)


def test_link_and_transport_spans() -> None:
    [frame] = request_frames(build_integrity_poll(seq=3))
    decode = FragmentDecoder(Direction.TX).decode(raw(frame, Direction.TX))
    link, transport, _ = decode.tree
    assert link.spans == ((0, 10),)
    assert transport.spans == ((10, 11),)


def test_link_only_frame_spans_its_header() -> None:
    decode = FragmentDecoder(Direction.TX).decode(raw(reset_link(), Direction.TX))
    assert decode.tree[0].spans == ((0, 10),)


def test_request_header_and_objects_span_their_bytes() -> None:
    request = build_integrity_poll(seq=3)
    [frame] = request_frames(request)
    app = FragmentDecoder(Direction.TX).decode(raw(frame, Direction.TX)).tree[2]
    assert covered(frame, app) == request.to_bytes()[:2]
    assert [covered(frame, node) for node in app.children] == [block.to_bytes() for block in request.objects]


def test_response_objects_skip_the_crcs_between_data_blocks() -> None:
    blocks = (analog_range_block(0, list(range(10))), analog_range_block(20, [1, 2]))
    response = build_response(blocks, iin=IIN.DEVICE_RESTART, seq=4)
    [frame] = fragment_frames(response.to_bytes(), from_master=False)
    app = FragmentDecoder(Direction.RX).decode(raw(frame, Direction.RX)).tree[2]
    assert covered(frame, app) == response.to_bytes()[:4]
    first, second = app.children
    # The first block's 35 octets cross two CRCs, so they come in three runs.
    assert len(first.spans) == 3
    assert covered(frame, first) == blocks[0].to_bytes()
    assert covered(frame, second) == blocks[1].to_bytes()


def test_truncation_spans_what_was_left_unparsed() -> None:
    response = build_response((analog_range_block(0, [5]),), seq=1).to_bytes() + b"\x1e"
    [frame] = fragment_frames(response, from_master=False)
    app = FragmentDecoder(Direction.RX).decode(raw(frame, Direction.RX)).tree[2]
    assert app.children[-1].label.startswith("parsing stopped")
    assert covered(frame, app.children[-1]) == b"\x1e"


def test_fragment_over_several_frames_has_no_application_spans() -> None:
    response = build_response((analog_range_block(0, list(range(100))),), seq=1)
    frames = fragment_frames(response.to_bytes(), from_master=False)
    decoder = FragmentDecoder(Direction.RX)
    decoder.decode(raw(frames[0], Direction.RX))
    link, transport, app = decoder.decode(raw(frames[1], Direction.RX)).tree
    assert link.spans and transport.spans
    assert app.spans == () and all(node.spans == () for node in app.children)
