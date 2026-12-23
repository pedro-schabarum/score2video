import wave

import numpy as np
import pytest

from score2video.autosync import SR, Onsets, detect_onsets, drop_lead_in, match, suggest_anchors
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


def test_a_note_sounding_from_the_very_start_is_found():
    # exported tracks start right on the first note (~0.05 s of MP3 encoder delay): the first
    # window had no silence to rise from, the note went unseen and an edge peak came later
    truth = np.array([0.05, 0.9, 1.75, 2.6, 3.45, 4.3, 5.15])
    found = detect_onsets(_tones(truth, 7.0)).times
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


def _rubato(tmp_path):
    """The example piece and a recording that is played with rubato, accelerando and fermatas."""
    import importlib.util

    path = EXAMPLE.parent / "make_rubato.py"
    spec = importlib.util.spec_from_file_location("make_rubato", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    xml, events = module.build()
    (tmp_path / "rubato.musicxml").write_text(xml, encoding="utf-8")
    module.synthesise(events, tmp_path / "rubato.wav")
    return module, tmp_path / "rubato.musicxml", tmp_path / "rubato.wav"


def test_sync_follows_accelerando_ritardando_and_a_long_fermata(tmp_path):
    module, xml, wav = _rubato(tmp_path)
    score = load_score(xml)
    attacks = np.array([t for m in _attack_times(score) for t in m])
    truth = np.array([module.performed_time(t * module.WRITTEN_TEMPO / 60) + 0.35 for t in attacks])

    # as written, the video would drift by seconds: that is what the sync has to fix
    written = np.abs(attacks - truth)
    assert written.max() > 3

    result = suggest_anchors(score, wav)
    assert result.matched == result.total  # every attack, including after the 3 s hold
    assert len(result.anchors) < result.total / 4
    fitted = build_warp(score, anchors=result.anchors)
    error = np.array([fitted.to_audio(t) for t in attacks]) - truth
    assert np.abs(error).max() < 0.06


def test_beam_keeps_only_the_cheapest_candidates():
    from score2video.autosync import BEAM, _prune

    cands = {j: (float(-j), None, 1.0) for j in range(BEAM * 3)}
    kept = _prune(cands)
    assert len(kept) == BEAM
    assert min(kept) == BEAM * 2  # the cheapest are the highest j here


def test_chroma_fallback_follows_legato_tones():
    """Soft sine tones with no clear attacks, played 1.3x slower than written after 0.5 s of
    silence: the chroma path still places the notes, to the ~0.1 s that chroma allows."""
    from types import SimpleNamespace

    from score2video.autosync import SR, Onsets, chroma_path

    pitches = [60, 64, 67, 72, 65, 69, 62, 67, 60, 64, 71, 67]
    score = SimpleNamespace(
        notes=[(float(k), 1.0, p) for k, p in enumerate(pitches)], duration=float(len(pitches))
    )
    stretch, lead = 1.3, 0.5
    y = np.zeros(int(SR * (lead + stretch * len(pitches) + 1)), np.float32)
    for k, p in enumerate(pitches):
        a, n = int(SR * (lead + stretch * k)), int(SR * stretch)
        t = np.arange(n) / SR
        env = np.minimum(1, np.minimum(t / 0.15, (n / SR - t) / 0.15))  # slow fade in and out
        y[a : a + n] += 0.3 * env * np.sin(2 * np.pi * 440 * 2 ** ((p - 69) / 12) * t)
    attacks = np.arange(len(pitches), dtype=float)
    got = chroma_path(score, y, Onsets(np.zeros(0), np.zeros(0)), attacks)
    want = lead + stretch * attacks
    err = np.abs(got - want)
    assert np.median(err) < 0.15 and err.max() < 0.35


def test_anchors_never_tie_after_rounding_to_milliseconds():
    """A chroma path that holds still gave two anchors 1 µs apart; saved to JSON (ms) they tied
    and the warp refused them ("anchors must be strictly increasing")."""
    from score2video.autosync import Match, _increasing

    pts = [
        Match(0.0, 1.0, 0),
        Match(0.5, 1.0000004, 1),  # same audio time once rounded
        Match(1.0, 1.6, 2),
        Match(0.9, 1.9, 3),  # score time going backwards (a broken timemap)
        Match(1.5, 2.2, 4),
    ]
    kept = _increasing(pts)
    assert [p.index for p in kept] == [0, 2, 4]


def test_guide_lets_the_match_recover_from_rubato():
    """Attacks that speed up and slow down far faster than the tempo model follows: without help
    the match loses its place; inside the band of a rough guide it stays on the right notes."""
    from score2video.autosync import _trusted

    rng = np.random.default_rng(3)
    s = np.arange(0.0, 30.0, 0.5)
    ioi = 0.5 * np.exp(0.6 * np.sin(s / 1.3) + 0.15 * rng.standard_normal(len(s)))
    audio = 1.0 + np.concatenate([[0], np.cumsum(ioi[:-1])])
    on = detect_onsets(_tones(audio, audio[-1] + 2))
    guide = audio + 0.12 * np.sin(np.arange(len(s)))  # chroma-like: right place, ~0.1 s off

    path = match(s, on, guide=guide)
    assert len(path) >= 0.9 * len(s)
    err = np.array([abs(p.audio_t - audio[p.index]) for p in path])
    assert np.median(err) < 0.03 and err.max() < 0.06
    assert _trusted(path, guide, len(s))


def _thump(y, t, level=0.004, sr=SR):
    """A soft broadband bump, like the pedal or the dampers going up."""
    rng = np.random.default_rng(2)
    n = int(0.15 * sr)
    k = np.arange(n) / sr
    a = int(t * sr)
    y[a : a + n] += (level * rng.standard_normal(n) * np.exp(-k * 30)).astype(np.float32)


def test_final_chord_after_a_long_ritardando_is_waited_for(score):
    # real recordings hold back the last chord far longer than the tempo before it explains;
    # the matching used to leave it out and the warp carried the old tempo on, seconds early
    attacks = np.array([t for m in _attack_times(score) for t in m])
    times = 0.5 + 1.1 * attacks
    times[-1] += 2.5
    audio = _tones(times, times[-1] + 4)
    _thump(audio, times[-1] + 1.5)  # and the pedal coming up after it
    result = suggest_anchors(score, audio)
    fitted = build_warp(score, anchors=result.anchors)
    assert abs(fitted.to_audio(attacks[-1]) - times[-1]) < 0.05
    assert abs(fitted.to_audio(attacks[-2]) - times[-2]) < 0.05


def test_final_chord_is_not_put_on_the_pedal_after_it(score):
    attacks = np.array([t for m in _attack_times(score) for t in m])
    times = 0.5 + 1.1 * attacks
    audio = _tones(times, times[-1] + 4)
    _thump(audio, times[-1] + 0.9)
    _thump(audio, times[-1] + 2.2)
    result = suggest_anchors(score, audio)
    fitted = build_warp(score, anchors=result.anchors)
    assert abs(fitted.to_audio(attacks[-1]) - times[-1]) < 0.05


def test_final_chord_is_not_put_on_a_faint_sound_after_the_end():
    # Chopin op. 10 no. 10 on MAESTRO: 6 s after the last chord a faint sound in the silence
    # (0.8% of the music's level) rose from nothing and was taken for the chord
    from score2video.autosync import Match, _final_chord

    rng = np.random.default_rng(3)
    y = np.zeros(int(20 * SR), np.float32)
    y[: int(10 * SR)] = 0.1 * rng.standard_normal(int(10 * SR))  # the music, up to the end
    k = np.arange(int(3 * SR)) / SR
    chord = 0.3 * np.sin(2 * np.pi * 220 * k) * np.exp(-k * 1.5)
    y[int(10 * SR) : int(13 * SR)] = chord  # the final chord, ringing away
    faint = 0.001 * np.sin(2 * np.pi * 330 * k[: int(0.4 * SR)])
    y[int(15.5 * SR) : int(15.9 * SR)] += faint  # and a faint sound in the silence after
    score_t = np.arange(0.0, 11.0)
    path = [Match(float(t), float(t), i) for i, t in enumerate(score_t[:-1])]
    onsets = Onsets(np.array([*score_t[:-1], 10.0, 15.5]), np.ones(12))
    final = _final_chord(path, score_t, onsets, y)[-1]
    assert final.index == 10 and abs(final.audio_t - 10.0) < 1e-6


def test_lead_in_noise_is_dropped_but_a_quiet_opening_is_kept():
    # Teo's Berceuse on MAESTRO: three bumps, then the first note
    noisy = Onsets(
        np.array([0.17, 0.24, 0.35, 1.03, 1.99]), np.array([0.24, 0.22, 0.25, 0.74, 0.3])
    )
    assert drop_lead_in(noisy).times[0] == 1.03
    # a fugue opening pp: the first notes are as weak as the ones after them
    quiet = Onsets(np.array([0.51, 1.04, 1.54, 2.09, 2.6]), np.array([0.2, 0.27, 0.23, 0.25, 0.3]))
    assert drop_lead_in(quiet).times[0] == 0.51


def test_a_quiet_opening_that_swells_later_is_given_back_when_chroma_hears_it():
    from score2video.autosync import restore_quiet_opening

    # Yule (orchestra): soft strings from 0.73 s, a swell at 13.12 s far stronger than them
    raw = Onsets(
        np.array([0.73, 1.36, 1.62, 2.02, 7.24, 13.12, 14.43]),
        np.array([0.26, 0.33, 0.28, 0.27, 0.33, 0.97, 0.3]),
    )
    kept = drop_lead_in(raw)
    assert kept.times[0] == 13.12
    assert restore_quiet_opening(raw, kept, music_start=0.56).times[0] == 0.73
    # Teo's Berceuse: chroma starts near the first note, the bumps before it stay out
    noisy = Onsets(
        np.array([0.17, 0.24, 0.35, 1.03, 1.99]), np.array([0.24, 0.22, 0.25, 0.74, 0.3])
    )
    kept = drop_lead_in(noisy)
    assert restore_quiet_opening(noisy, kept, music_start=0.4) is kept


def test_sync_starts_on_the_first_note_not_on_the_noise_before_it(score):
    # a soft bump one beat before the music (the pedal, a breath): the matching used to start
    # the piece on it, 0.65 s early, rather than pay for waiting
    attacks = np.array([t for m in _attack_times(score) for t in m])
    times = 1.5 + 1.1 * attacks
    audio = _tones(times, times[-1] + 2) + 0.04 * _tones([times[0] - 0.66], times[-1] + 2)
    result = suggest_anchors(score, audio)
    fitted = build_warp(score, anchors=result.anchors)
    assert abs(fitted.to_audio(attacks[0]) - times[0]) < 0.05


def test_sync_command_reports_when_the_first_note_comes(score, tmp_path, capsys):
    # it used to print the median offset over the opening as "lead-in" (6.96 s for Bach's
    # C major prelude on MAESTRO, whose first note is at 1.03 s)
    from score2video import cli

    attacks = np.array([t for m in _attack_times(score) for t in m])
    y = _tones(2.4 + 1.6 * attacks, 2.4 + 1.6 * attacks[-1] + 2)
    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype(np.int16).tobytes())
    report = tmp_path / "a.sync.html"
    args = ["sync", str(EXAMPLE), str(wav), "-o", str(tmp_path / "a.json"), "--report", str(report)]
    assert cli.main(args) == 0
    assert report.exists()
    err = capsys.readouterr().err
    assert "first note at 2.40 s (m. 1)" in err
    assert "lead-in" not in err


def test_a_run_of_notes_the_detector_misses_does_not_shift_the_rest(score):
    # a soft passage or the pedal can hide several notes in a row; skipping at most three, the
    # matching slipped by one attack from there to the end (2.6 s off with 4 missing, lost
    # with 8)
    attacks = np.array([t for m in _attack_times(score) for t in m])
    times = 0.5 + 1.1 * attacks
    keep = np.ones(len(times), bool)
    keep[20:28] = False
    result = suggest_anchors(score, _tones(times[keep], times[-1] + 2))
    fitted = build_warp(score, anchors=result.anchors)
    err = np.abs([fitted.to_audio(t) - a for t, a in zip(attacks, times)])
    assert err.max() < 0.05


def test_two_pass_dtw_finds_the_same_path_as_the_full_one():
    from score2video.autosync import _dtw, _dtw_two_pass, _row_cost, _unit

    rng = np.random.default_rng(4)
    n_s = 900  # 45 s of score frames
    us = _unit(rng.random((n_s, 12)) ** 4)
    # the recording: the score played with rubato (0.8x to 1.3x), 2 s of silence first
    rate = np.clip(1 + 0.25 * np.sin(np.arange(n_s) / 60), 0.8, 1.3)
    pos = np.concatenate([[0], np.cumsum(rate)])[:-1] + 40
    n_a = int(pos[-1]) + 60
    src = np.interp(np.arange(n_a), pos, np.arange(n_s)).round().astype(int)
    ua = _unit(us[np.clip(src, 0, n_s - 1)] + 0.15 * rng.random((n_a, 12)))
    ua[:40] = 0
    silent_s = np.zeros(n_s, bool)
    silent_a = np.linalg.norm(ua, axis=1) < 1e-6
    full = np.stack(
        [_row_cost(us, ua, silent_s, silent_a, None, None, i, 0, n_a) for i in range(n_s)]
    )
    assert _dtw_two_pass(us, ua, silent_s, silent_a, None, None, 100) == _dtw(full, 100)


def test_chroma_times_move_to_where_the_notes_own_pitches_rise():
    from score2video.autosync import Match, _refine_by_pitch
    from score2video.score import Score

    # a held drone (like strings under the harp) and soft notes over it; the chroma times
    # come 0.12 s late, as under notes still sounding, and no onset was detected
    pitches = [60, 64, 67, 72, 67, 64, 60, 64, 67, 72, 67, 64]
    starts = [0.5 * k for k in range(len(pitches))]
    true = [1.0 + t for t in starts]
    y = np.zeros(int(9 * SR), np.float32)
    k = np.arange(int(9 * SR)) / SR
    y += 0.05 * np.sin(2 * np.pi * 110 * k)  # the drone
    for t, p in zip(true, pitches):
        a = int(t * SR)
        n = int(0.45 * SR)
        kk = np.arange(n) / SR
        y[a : a + n] += 0.1 * np.sin(2 * np.pi * 440 * 2 ** ((p - 69) / 12) * kk) * np.exp(-kk * 3)
    score = Score.__new__(Score)
    score.notes = [(st, 0.45, p) for st, p in zip(starts, pitches)]
    path = [Match(st, t + 0.12, i) for i, (st, t) in enumerate(zip(starts, true))]
    out = _refine_by_pitch(path, score, y, Onsets(np.zeros(0), np.zeros(0)))
    err = np.array([p.audio_t for p in out]) - np.array(true)
    assert np.median(np.abs(err)) < 0.03  # from 0.12 s late to within 30 ms
