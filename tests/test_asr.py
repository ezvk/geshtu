"""asr: one failed slice is a hole, a dead server stops the stage."""
import types

import pytest

from geshtu.builtin import asr


def montage(tmp_path, monkeypatch, echoue):
    """Ten slices of 120 s; `echoue(i)` says whether slice i fails."""
    monkeypatch.setattr(asr.audio, "ensure_mixed", lambda *a: True)
    monkeypatch.setattr(asr.audio, "is_silent", lambda *a: False)
    monkeypatch.setattr(asr.audio, "duration", lambda *a: 1200.0)
    monkeypatch.setattr(asr.audio, "silence_cuts", lambda *a: [120.0 * k for k in range(1, 10)])
    monkeypatch.setattr(asr.audio, "slice_out", lambda src, dst, a, b, rate: dst)
    appels = []

    def transcribe(engine, piece, langue):
        i = int(piece.stem)
        appels.append(i)
        if echoue(i):
            raise RuntimeError("HTTP 500")
        return "tranche %d" % i
    monkeypatch.setattr(asr.engines, "transcribe", transcribe)
    session = types.SimpleNamespace(mixed=tmp_path / "m.wav", root=tmp_path, turns=[],
                                    langue_entree="fr", segments=[])
    cfg = types.SimpleNamespace(engine=lambda n: n, rate=16000)
    return session, cfg, appels


def test_one_failed_slice_is_a_hole(tmp_path, monkeypatch):
    session, cfg, _ = montage(tmp_path, monkeypatch, lambda i: i == 3)
    journal = []
    asr.Transcribe().run(session, cfg, journal.append)
    assert [s.text for s in session.segments] == ["tranche %d" % i for i in range(10) if i != 3]
    assert any("1 slices lost (120 s)" in line for line in journal)


def test_server_down_from_the_start_fails_the_stage(tmp_path, monkeypatch):
    session, cfg, appels = montage(tmp_path, monkeypatch, lambda i: True)
    with pytest.raises(RuntimeError):
        asr.Transcribe().run(session, cfg, lambda *a: None)
    assert appels == [0, 1, 2, 3, 4]                # not ten timeouts


def test_server_down_midway_keeps_what_was_heard(tmp_path, monkeypatch):
    session, cfg, appels = montage(tmp_path, monkeypatch, lambda i: i >= 3)
    journal = []
    asr.Transcribe().run(session, cfg, journal.append)
    assert [s.text for s in session.segments] == ["tranche 0", "tranche 1", "tranche 2"]
    assert appels == list(range(8))                 # five failures in a row, then stop
    assert any("7 slices lost (840 s)" in line for line in journal)


def test_short_meeting_with_the_server_down_fails_the_stage(tmp_path, monkeypatch):
    # 3 slices, all failing: fewer than SUITE in a row, still nothing heard
    session, cfg, appels = montage(tmp_path, monkeypatch, lambda i: True)
    monkeypatch.setattr(asr.audio, "duration", lambda *a: 360.0)
    monkeypatch.setattr(asr.audio, "silence_cuts", lambda *a: [120.0, 240.0])
    with pytest.raises(RuntimeError):
        asr.Transcribe().run(session, cfg, lambda *a: None)
    assert appels == [0, 1, 2]


def test_a_slice_ffmpeg_cannot_cut_is_a_hole(tmp_path, monkeypatch):
    session, cfg, _ = montage(tmp_path, monkeypatch, lambda i: False)

    def coupe(src, dst, a, b, rate):
        if dst.stem == "004":
            raise asr.audio.subprocess.CalledProcessError(1, ["ffmpeg"])
        return dst
    monkeypatch.setattr(asr.audio, "slice_out", coupe)
    journal = []
    asr.Transcribe().run(session, cfg, journal.append)
    assert len(session.segments) == 9
    assert any("1 slices lost (120 s)" in line for line in journal)
