import pytest

from freefall.audio.sources import write_wav


@pytest.mark.parametrize(("pcm", "rate"), [(b"\x00", 16000), (b"\x00\x00", 0)])
def test_invalid_pcm_does_not_replace_an_existing_wav(tmp_path, pcm, rate):
    path = tmp_path / "recording.wav"
    write_wav(path, b"\x00\x00" * 10, 16000)
    original = path.read_bytes()
    with pytest.raises(ValueError):
        write_wav(path, pcm, rate)
    assert path.read_bytes() == original
