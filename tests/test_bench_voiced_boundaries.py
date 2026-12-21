import struct

import pytest

from freefall.bench_live import voiced_span


@pytest.mark.parametrize(("rate", "samples"), [(1000, 21), (20, 1)])
def test_voiced_span_ends_at_the_last_sample_of_a_short_frame(rate, samples):
    pcm = struct.pack("<h", 16000) * samples

    assert voiced_span(pcm, rate) == pytest.approx((0, samples / rate))
