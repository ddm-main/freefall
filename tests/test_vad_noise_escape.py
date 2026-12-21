"""Noise escape: a steady sound well below the speech level after a request
(a fan or a hum near the mic) ends the utterance instead of holding it open;
speech, its pauses and softer words are never cut short by it."""

import array
import math
import random
from pathlib import Path

from freefall.audio import EnergyVAD, read_wav
from freefall.audio.sources import resample

RATE = 16000
FIX = Path(__file__).parent / "fixtures" / "voice"


def tone(seconds, amp=8000.0, freq=220):
    n = int(RATE * seconds)
    return array.array("h", (int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n))).tobytes()


def silence(seconds):
    return b"\x00\x00" * int(RATE * seconds)


def fan(seconds, level=600.0, seed=3):
    """Steady low-passed noise, about -35 dBFS."""
    rng = random.Random(seed)
    out, lp = array.array("h"), 0.0
    for _ in range(int(RATE * seconds)):
        lp = 0.9 * lp + 0.1 * rng.gauss(0, 1)
        out.append(max(-32768, min(32767, int(lp * level * 4.4))))
    return out.tobytes()


def boundaries(pcm, vad=None, chunk_ms=40):
    vad = vad or EnergyVAD(rate=RATE)
    step = RATE * chunk_ms // 1000 * 2
    out = []
    for i in range(0, len(pcm), step):
        out += [(e.kind, round(e.t, 3)) for e in vad.feed(pcm[i : i + step]) if e.kind != "speech"]
    return out


def test_a_fan_after_speech_ends_the_utterance():
    pcm = silence(0.3) + tone(1.0) + fan(4.0)
    events = boundaries(pcm)
    assert [k for k, _ in events] == ["start", "end"]
    end = events[1][1]
    assert 1.3 + 0.7 <= end <= 1.3 + 0.9, events  # the escape (750 ms), not the 20 s cap

    # The fan is the room now: a request over it starts and ends again.
    events = boundaries(pcm + tone(1.0) + fan(2.0, seed=4))
    assert [k for k, _ in events] == ["start", "end", "start", "end"], events

    # Without the escape it never ends while the fan runs: the old behaviour.
    held = boundaries(pcm, EnergyVAD(rate=RATE, noise_escape_ms=0))
    assert [k for k, _ in held] == ["start"]


def test_silence_still_ends_after_the_hangover():
    events = boundaries(silence(0.3) + tone(1.0) + silence(1.5))
    assert [k for k, _ in events] == ["start", "end"]
    assert 1.3 + 0.48 <= events[1][1] <= 1.3 + 0.56


def syllables(seconds, amp=8000.0):
    """A tone that rises and falls four times a second, like syllables."""
    n = int(RATE * seconds)
    return array.array(
        "h",
        (
            int(amp * (0.15 + 0.85 * abs(math.sin(math.pi * 4 * i / RATE))) * math.sin(2 * math.pi * 220 * i / RATE))
            for i in range(n)
        ),
    ).tobytes()


def test_softer_speech_is_not_taken_for_noise():
    # A loud word, then 1.5 s of softer speech (about 14 dB down) that rises
    # and falls like syllables: not steady, so nothing ends until the silence.
    pcm = silence(0.3) + tone(0.5) + syllables(1.5, amp=1600) + silence(1.0)
    events = boundaries(pcm)
    assert [k for k, _ in events] == ["start", "end"]
    assert events[1][1] >= 0.3 + 0.5 + 1.5 + 0.48


def test_speech_loud_sound_never_escapes():
    # Steady but as loud as the speech (a held vowel): only silence ends it.
    pcm = silence(0.3) + tone(2.0) + silence(1.0)
    events = boundaries(pcm)
    assert [k for k, _ in events] == ["start", "end"]
    assert events[1][1] >= 2.3 + 0.48


def test_recorded_speech_with_pauses_is_never_cut_before_it_ends():
    """The `say` fixtures with natural pauses between words end only after the
    last voiced sound, with room noise mixed in."""
    rng = random.Random(1)
    for name in ("en_open_type", "fr_open_type", "ar_open_type", "en_stop"):
        pcm, rate = read_wav(FIX / f"{name}.wav")
        pcm = resample(pcm, rate, RATE)
        a = array.array("h")
        a.frombytes(pcm + silence(1.5))
        noisy = array.array("h", (max(-32768, min(32767, x + int(rng.gauss(0, 30)))) for x in a)).tobytes()
        step = RATE // 50 * 2
        last = max(i for i in range(0, len(pcm), step) if _db(pcm[i : i + step]) > -40) / 2 / RATE
        events = boundaries(noisy)
        ends = [t for k, t in events if k == "end"]
        assert len(ends) == 1 and ends[0] > last, (name, events, last)


def _db(pcm):
    from freefall.audio import rms_dbfs

    return rms_dbfs(pcm)
