import wave

import numpy as np
import pytest

from score2video.autosync import SR, detect_onsets, match, suggest_anchors
from score2video.score import load_score
from score2video.sync import _attack_times, build_warp

from .conftest import EXAMPLE


def _tones(times, length, sr=SR):
    """Decaying piano-like bursts at `times` (seconds)."""
    y = np.zeros(int(length * sr), np.float32)
    rng = np.random.default_rng(1)
    for i, t in enumerate(times):
        n = int(0.4 * sr)
        k = np.arange(n) / sr
        f = 220 * 2 ** ((i % 7) / 12)
        burst = sum(np.sin(2 * np.pi * f * h * k) / h for h in (1, 2, 3, 4)) * np.exp(-k * 14)
        burst = burst + 0.2 * rng.standard_normal(n) * np.exp(-k * 60)
        a = int(t * sr)
        y[a : a + n] += (burst[: len(y) - a] * 0.2).astype(np.float32)
    return y


@pytest.fixture(scope="module")
def score():
    return load_score(EXAMPLE)


def test_onsets_are_found_close_to_where_they_were_placed():
    truth = np.arange(1.0, 9.0, 0.5)
    found = detect_onsets(_tones(truth, 10.0)).times
    assert len(found) == len(truth)
    assert np.abs(found - truth).max() < 0.05


def test_match_follows_a_ritardando():
    s = np.arange(0.0, 12.0, 0.6)
    audio = 1.0 + s + 0.012 * np.maximum(s - 6, 0) ** 2 * 3  # slows down after 6 s
    on = detect_onsets(_tones(audio, audio[-1] + 2))
    path = match(s, on)
    assert len(path) >= len(s) - 1
    err = [abs(p.audio_t - audio[p.index]) for p in path]
    assert max(err) < 0.06


def test_suggested_anchors_reproduce_a_slowed_down_recording(score, tmp_path):
    attacks = np.array([t for m in _attack_times(score) for t in m])
    warp = lambda t: 0.5 + 1.1 * t + 0.0008 * t**2  # slower than written, and slowing further
    audio = _tones([warp(t) for t in attacks], warp(attacks[-1]) + 2)
    result = suggest_anchors(score, audio)
    assert result.matched >= 0.9 * result.total
    fitted = build_warp(score, anchors=result.anchors)
    err = [abs(fitted.to_audio(t) - warp(t)) for t in attacks]
    assert max(err) < 0.08


def test_too_little_audio_is_an_error(score):
    with pytest.raises(ValueError):
        suggest_anchors(score, np.zeros(SR, np.float32))


def test_wav_is_read_without_ffmpeg(tmp_path):
    from score2video.autosync import decode_mono

    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.sin(np.arange(SR) / 10) * 12000).astype(np.int16).tobytes())
    y = decode_mono(path)
    assert len(y) == SR and abs(float(y.max()) - 12000 / 32768) < 0.01
