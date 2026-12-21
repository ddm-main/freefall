"""An identical screen heartbeat is a fresh observation of the same pixels."""

import asyncio
import json
from unittest.mock import patch

import pytest
from PIL import Image

from freefall.capture import encode_jpeg
from freefall.config import Config
from freefall.privacy import FrameGuard
from freefall.server.session import HEADER, Session


@pytest.fixture
def session():
    s = Session(Config(log_sessions=False))
    try:
        yield s
    finally:
        s.tasks.close()


def packet(seq, jpeg):
    return HEADER.pack(1, seq / 4, seq) + jpeg


def test_heartbeat_reuses_only_the_jpeg(session):
    jpeg = encode_jpeg(Image.new("RGB", (160, 90), "blue"))
    with (
        patch.object(session.clock, "now", side_effect=[10.0, 11.0]),
        patch.object(Image, "open", wraps=Image.open) as decode,
    ):
        session.media(packet(1, jpeg))
        session.media(packet(2, jpeg))
    assert decode.call_count == 1

    meta = {"seq": 2, "display": 3, "changed_rect": []}
    asyncio.run(session.receive(json.dumps({"type": "media.frame.meta", "data": meta})))
    first, latest = session.ring.latest(2)
    assert (first.seq, first.t, first.changed) == (1, 10.0, True)
    assert (latest.seq, latest.t, latest.changed) == (2, 11.0, False)
    assert (latest.width, latest.height) == (160, 90)
    assert latest.jpeg is first.jpeg and latest.jpeg == jpeg
    assert first.meta == {"client_ts": 0.25, "display": 0}
    assert latest.meta == {"client_ts": 0.5, "display": 3, "changed_rect": [], "meta_received": True}
    assert (session.ring.changes, session.ring.last_changed_t) == (1, 10.0)


def test_only_consecutive_exact_matches_reuse_validation(session):
    jpeg = encode_jpeg(Image.new("RGB", (32, 32)))
    # A different JPEG comment can leave both the length and pixels unchanged.
    a = jpeg[:2] + b"\xff\xfe\x00\x03a" + jpeg[2:]
    b = jpeg[:2] + b"\xff\xfe\x00\x03b" + jpeg[2:]
    with patch.object(Image, "open", wraps=Image.open) as decode:
        for seq, data in enumerate((a, a, b, a), 1):
            session.media(packet(seq, data))
    assert decode.call_count == 3
    assert [f.changed for f in session.ring.latest(4)] == [True, False, True, True]
    with pytest.raises(OSError):
        session.media(packet(5, a[:-5]))
    assert session.ring.seq == 4


def test_heartbeat_still_checks_header_and_current_privacy_mask(session):
    jpeg = encode_jpeg(Image.new("RGB", (80, 60), "white"))
    session.media(packet(1, jpeg))
    with pytest.raises(ValueError, match="sequence"):
        session.media(packet(1, jpeg))
    with pytest.raises(ValueError, match="timestamp"):
        session.media(HEADER.pack(1, float("nan"), 2) + jpeg)

    session.frame_guard = FrameGuard([[0, 0, 10, 10]])
    session.media(packet(2, jpeg))
    assert session.frame_guard.tripped and session.frame_guard.blocked == 1
    assert session.ring.seq == 1


def test_dropped_jpeg_is_not_reused(session):
    jpeg = encode_jpeg(Image.new("RGB", (80, 60)))
    # The guard has not learned this window size yet.
    session.frame_guard = FrameGuard([])
    session.media(packet(1, jpeg))
    assert session.frame_guard.held == 1 and session.ring.newest() is None
    session.frame_guard = None
    with patch.object(Image, "open", wraps=Image.open) as decode:
        session.media(packet(2, jpeg))
    assert decode.call_count == 1
    assert session.ring.newest().changed
