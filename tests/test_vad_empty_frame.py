from freefall.audio.vad import EnergyVAD


def test_empty_frame_does_not_reset_speech_onset_or_repeat_partial():
    vad = EnergyVAD(rate=1000, start_ms=20)
    pcm = b"\x00\x20" * 10

    assert vad.feed(pcm) == []
    assert vad.feed(b"") == []
    (start,) = vad.feed(pcm)
    assert (start.kind, start.t) == ("start", 0.02)
    assert vad.feed(b"") == []
    (end,) = vad.flush()
    assert end.pcm == pcm * 2
