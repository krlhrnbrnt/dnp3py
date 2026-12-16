"""Wire-level helpers shared by the web GUI tests."""

from __future__ import annotations

from dnp3.application.fragment import RequestFragment
from dnp3.datalink.builder import build_reset_link_state, build_unconfirmed_user_data
from dnp3.transport.segment import TransportSegment

MASTER = 1
OUTSTATION = 10


def link_frame(user_data: bytes = b"", *, from_master: bool = True) -> bytes:
    """One unconfirmed user data frame carrying `user_data` verbatim."""
    dst, src = (OUTSTATION, MASTER) if from_master else (MASTER, OUTSTATION)
    return build_unconfirmed_user_data(dst, src, from_master, user_data).to_bytes()


def reset_link() -> bytes:
    """A RESET_LINK_STATES frame from the master."""
    return build_reset_link_state(OUTSTATION, MASTER, True).to_bytes()


def fragment_frames(app: bytes, *, from_master: bool, seq: int = 0, max_payload: int = 249) -> list[bytes]:
    """Frame one application fragment as one or more transport segments."""
    chunks = [app[i : i + max_payload] for i in range(0, len(app), max_payload)] or [b""]
    frames = []
    for i, chunk in enumerate(chunks):
        segment = TransportSegment.build(fir=i == 0, fin=i == len(chunks) - 1, seq=(seq + i) % 64, payload=chunk)
        frames.append(link_frame(segment.to_bytes(), from_master=from_master))
    return frames


def request_frames(request: RequestFragment) -> list[bytes]:
    """Frame a master request."""
    return fragment_frames(request.to_bytes(), from_master=True)
