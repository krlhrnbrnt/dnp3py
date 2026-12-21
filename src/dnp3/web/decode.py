"""Summary line and layer tree for each logged frame.

Each direction gets its own transport reassembler, so a fragment split over
several frames is decoded on the frame that completes it. Decoding never
raises: whatever the outstation sent, the log shows it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from dnp3.application.fragment import ObjectBlock, Truncation
from dnp3.application.header import ApplicationControl
from dnp3.application.parser import parse_request, parse_response
from dnp3.core.enums import FunctionCode
from dnp3.core.flags import IIN
from dnp3.master.trace import describe_iin, describe_link_frame, describe_object_block, describe_segment
from dnp3.transport.reassembler import Reassembler, ReassemblyError
from dnp3.transport.segment import TransportSegment
from dnp3.web.frames import JUNK, Direction, RawFrame

# Link frame layout (IEEE 1815-2012 9.2.4): a 10-octet header with its CRC, then user data in
# blocks of up to 16 octets, each followed by a 2-octet CRC.
_LINK_HEADER = 10
_DATA_BLOCK = 16
_CRC = 2
# Application header: control and function code, plus IIN in a response (4.2.2).
_REQUEST_HEADER = 2
_RESPONSE_HEADER = 4

Spans = tuple[tuple[int, int], ...]

_OBJECT = re.compile(r"^(g\d+v\d+) qual=0x[0-9a-f]+(?: (all)| range (\d+)-(\d+)| count (\d+)| (range unreadable))?")


@dataclass(frozen=True)
class TreeNode:
    """One line of a frame's decode tree.

    Attributes:
        spans: The frame octets this line describes, as [start, end) runs that skip the link CRCs.
            Empty when the line's octets are not all in this frame.
    """

    label: str
    children: tuple[TreeNode, ...] = ()
    spans: Spans = ()


@dataclass(frozen=True)
class FrameDecode:
    """What the log shows for one frame.

    Attributes:
        summary: One line for the frame list.
        tree: Link, transport and application nodes, as far as the frame decodes.
        iin: IIN of a response fragment this frame completes; None otherwise.
        function: Function code of the fragment this frame completes; None otherwise.
        control: Application control of that fragment; None otherwise.
        malformed: The frame's transport or application layer would not decode,
            or the fragment's objects were cut short.
    """

    summary: str
    tree: tuple[TreeNode, ...]
    iin: IIN | None = None
    function: FunctionCode | None = None
    control: ApplicationControl | None = None
    malformed: bool = False


def _short_object(block: ObjectBlock) -> str:
    match = _OBJECT.match(describe_object_block(block))
    if match is None:  # pragma: no cover - describe_object_block always starts with gXvY qual=
        return describe_object_block(block)
    name, everything, start, stop, count, unreadable = match.groups()
    if everything:
        return f"{name} all"
    if start is not None:
        return f"{name} [{start}-{stop}]"
    if count is not None:
        return f"{name} count {count}"
    if unreadable:
        return f"{name} ?"
    return name


def _flags(control: ApplicationControl) -> str:
    flags = (("FIR", control.fir), ("FIN", control.fin), ("CON", control.con), ("UNS", control.uns))
    return " ".join(flag for flag, on in flags if on)


def _wire(start: int, end: int) -> Spans:
    """Frame octets of user data octets [start, end)."""
    runs = []
    while start < end:
        block, at = divmod(start, _DATA_BLOCK)
        stop = min(end, (block + 1) * _DATA_BLOCK)
        first = _LINK_HEADER + block * (_DATA_BLOCK + _CRC) + at
        runs.append((first, first + stop - start))
        start = stop
    return tuple(runs)


def _object_nodes(
    data: bytes, header_size: int, objects: tuple[ObjectBlock, ...], truncation: Truncation | None, *, whole: bool
) -> tuple[TreeNode, ...]:
    """Object lines; with `whole`, the fragment is this frame's user data after the transport octet."""
    nodes = []
    offset = header_size
    for block in objects:
        octets = block.to_bytes()
        # Spans only while the re-serialised block matches the received octets, so they never point at the wrong bytes.
        whole = whole and data[offset : offset + len(octets)] == octets
        spans = _wire(1 + offset, 1 + offset + len(octets)) if whole else ()
        nodes.append(TreeNode(describe_object_block(block), spans=spans))
        offset += len(octets)
    if truncation is not None:
        spans = _wire(1 + header_size + truncation.offset, 1 + len(data)) if whole else ()
        label = f"parsing stopped at offset {truncation.offset}: {truncation.reason.value}"
        nodes.append(TreeNode(label, spans=spans))
    return tuple(nodes)


class FragmentDecoder:
    """Decode one direction's frames, reassembling fragments across them."""

    def __init__(self, direction: Direction) -> None:
        self._direction = direction
        self._reassembler = Reassembler()

    def reset(self) -> None:
        """Forget any partial fragment."""
        self._reassembler.reset()

    def decode(self, raw: RawFrame) -> FrameDecode:
        if raw.frame is None:
            if raw.error == JUNK:
                return FrameDecode(f"junk, {len(raw.data)} bytes", ())
            return FrameDecode(f"bad frame: {raw.error}", ())
        link_text = describe_link_frame(raw.frame).split(" | ")[0]
        link = TreeNode(f"Link: {link_text}", spans=((0, _LINK_HEADER),))
        if not raw.frame.user_data:
            return FrameDecode(" ".join(link_text.split()[:2]), (link,))
        try:
            segment = TransportSegment.from_bytes(raw.frame.user_data)
        except (ValueError, IndexError) as exc:
            return FrameDecode(f"transport error: {exc}", (link,), malformed=True)
        transport = TreeNode(f"Transport: {describe_segment(segment)}", spans=_wire(0, 1))
        try:
            fragment = self._reassembler.add(segment)
        except ReassemblyError as exc:
            self._reassembler.reset()
            return FrameDecode(f"transport error: {exc}", (link, transport), malformed=True)
        if fragment is None:
            if not segment.is_first and self._reassembler.segments_buffered == 0:
                return FrameDecode("segment without FIR, ignored", (link, transport), malformed=True)
            return FrameDecode(f"segment {self._reassembler.segments_buffered} of fragment", (link, transport))
        return self._decode_app(fragment.data, link, transport, whole=segment.is_only)

    def _decode_app(self, data: bytes, link: TreeNode, transport: TreeNode, *, whole: bool) -> FrameDecode:
        try:
            fragment = parse_request(data) if self._direction is Direction.TX else parse_response(data)
        except Exception as exc:  # whatever the peer sent, the log shows it rather than raising
            return FrameDecode(f"app parse error: {exc}", (link, transport), malformed=True)
        header = fragment.header
        iin = getattr(header, "iin", None)
        objects, truncation = tuple(fragment.objects), fragment.truncation
        function = header.function.name
        seq = header.control.seq
        app_label = f"App: {function} seq={seq} {_flags(header.control)}"
        parts = [function, "seq", str(seq)]
        if iin is not None:
            app_label += f" IIN {describe_iin(iin)}"
            names = [str(flag.name) for flag in IIN if flag & iin]
            if names:
                parts += ["IIN", "|".join(names)]
        parts += [_short_object(block) for block in objects]
        if truncation is not None:
            parts.append("(truncated)")
        header_size = _REQUEST_HEADER if self._direction is Direction.TX else _RESPONSE_HEADER
        children = _object_nodes(data, header_size, objects, truncation, whole=whole)
        app = TreeNode(app_label, children, _wire(1, 1 + header_size) if whole else ())
        return FrameDecode(
            " ".join(parts),
            (link, transport, app),
            iin,
            function=header.function,
            control=header.control,
            malformed=truncation is not None,
        )
