"""Sample-for-sample checks for the integer and half-sample resampling paths."""

import array

import pytest

from freefall.audio.sources import resample


@pytest.mark.parametrize(
    ("src", "dst", "expected"),
    [
        (48_000, 16_000, [-32768, 32767, -9, 8]),
        (48_000, 24_000, [-32768, -1, 3, -9, 32767, 5]),
        # The averages include negative halves, positive halves and opposite extremes.
        (24_000, 16_000, [-32768, -2, 32767, 3, -9, 0, 8, 1]),
    ],
)
def test_downsample_pcm16_prefixes(src, dst, expected):
    samples = array.array("h", [-32768, -4, -1, 32767, 3, 4, -9, -32768, 32767, 8, 5, -2])
    # Try every final group length, including an input shorter than one output sample.
    for size in range(len(samples) + 1):
        pcm = samples[:size].tobytes()
        assert resample(pcm, src, dst) == array.array("h", expected[: size * dst // src]).tobytes()


@pytest.mark.parametrize("src", [24_000, 48_000])
def test_downsample_rejects_incomplete_pcm16(src):
    with pytest.raises(ValueError):
        resample(b"\x01\x00\x02", src, 16_000)
