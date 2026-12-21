import struct
import wave

import pytest

from freefall.audio.sources import read_wav


def write_pcm(path, channels, pcm):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((channels, 2, 16_000, 0, "NONE", "not compressed"))
        audio.writeframes(pcm)


@pytest.mark.parametrize("channels", [1, 2])
def test_read_wav_rejects_missing_pcm_bytes(tmp_path, channels):
    path = tmp_path / "truncated.wav"
    write_pcm(path, channels, struct.pack("<h", 300) * channels * 2)
    path.write_bytes(path.read_bytes()[:-2])
    with pytest.raises(ValueError, match="truncated PCM WAV"):
        read_wav(path)


@pytest.mark.parametrize(("channels", "extra_bytes"), [(1, 1), (2, 1), (2, 2), (2, 3)])
def test_read_wav_rejects_an_incomplete_final_frame(tmp_path, channels, extra_bytes):
    path = tmp_path / "partial.wav"
    # The data chunk declares exactly the bytes present, including the partial frame.
    write_pcm(path, channels, struct.pack("<h", 300) * channels * 2 + bytes(extra_bytes))
    with pytest.raises(ValueError, match="incomplete final frame"):
        read_wav(path)


def test_read_wav_ignores_a_chunk_after_complete_audio(tmp_path):
    path = tmp_path / "complete.wav"
    write_pcm(path, 2, struct.pack("<hhhh", 100, 300, 200, 400))
    wav = bytearray(path.read_bytes())
    wav.extend(b"JUNK" + struct.pack("<I", 4) + b"abcd")
    struct.pack_into("<I", wav, 4, len(wav) - 8)  # RIFF size includes the extra chunk.
    path.write_bytes(wav)
    assert read_wav(path) == (struct.pack("<hh", 200, 300), 16_000)
