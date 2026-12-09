"""markdown/mp3: two sessions with the same title on the same day keep their
own notes and their own MP3."""
import pathlib
import subprocess
import time
import types

import pytest

from geshtu import models
from geshtu.builtin import markdown, mp3


def seance(tmp_path, ident, heure, titre="Point hebdo"):
    racine = tmp_path / "sessions" / ident
    racine.mkdir(parents=True)
    debut = time.mktime((2026, 12, 9, heure, 5, 0, 0, 0, -1))
    s = models.Session(id=ident, root=racine, language="fr", started=debut, title=titre)
    s.segments = [models.Segment(start=0.0, end=4.0, text="bonjour à tous")]
    return s


def config(tmp_path):
    return types.SimpleNamespace(raw={"markdown": {"folder": str(tmp_path / "notes")}}, rate=16000)


def test_same_title_same_day_two_notes(tmp_path):
    cfg, journal = config(tmp_path), []
    a = seance(tmp_path, "2026-12-09_09-05", 9)
    b = seance(tmp_path, "2026-12-09_14-05", 14)
    markdown.MarkdownSink().deliver(a, cfg, journal.append)
    markdown.MarkdownSink().deliver(b, cfg, journal.append)
    notes = sorted(p.name for p in (tmp_path / "notes").iterdir())
    assert notes == ["2026-12-09-point-hebdo-1405-transcription.md",
                     "2026-12-09-point-hebdo-transcription.md"]
    assert "id: 2026-12-09_09-05" in (tmp_path / "notes" / notes[1]).read_text()
    # asked again (a reprocess, the names given later): the same names
    assert markdown.emplacement(a, cfg)[1] == "2026-12-09-point-hebdo"
    assert markdown.emplacement(b, cfg)[1] == "2026-12-09-point-hebdo-1405"
    markdown.MarkdownSink().deliver(b, cfg, journal.append)
    assert sorted(p.name for p in (tmp_path / "notes").iterdir()) == notes


def test_third_one_in_the_same_minute(tmp_path):
    cfg = config(tmp_path)
    for i, ident in enumerate(("2026-12-09_14-05", "2026-12-09_14-05_2", "2026-12-09_14-05_3")):
        markdown.MarkdownSink().deliver(seance(tmp_path, ident, 14), cfg, lambda *_: None)
    assert sorted(p.name for p in (tmp_path / "notes").iterdir()) == [
        "2026-12-09-point-hebdo-1405-2-transcription.md",
        "2026-12-09-point-hebdo-1405-transcription.md",
        "2026-12-09-point-hebdo-transcription.md"]


def test_mp3_never_overwrites_another_recording(tmp_path, monkeypatch):
    cfg, journal = config(tmp_path), []
    (tmp_path / "notes").mkdir()
    autre = tmp_path / "notes" / "2026-12-09-point-hebdo.mp3"   # its note deleted by hand
    autre.write_bytes(b"ID3 the only copy")
    b = seance(tmp_path, "2026-12-09_14-05", 14)
    monkeypatch.setattr(mp3.audio, "ensure_mixed", lambda *a: True)

    cibles = []

    class Arret(Exception):
        pass

    def ffmpeg(cmd, **k):
        cibles.append(cmd[-1])
        raise Arret
    monkeypatch.setattr(subprocess, "run", ffmpeg)
    with pytest.raises(Arret):
        mp3.Mp3Sink().deliver(b, cfg, journal.append)
    assert autre.read_bytes() == b"ID3 the only copy"
    # The name is seen as taken: B's MP3 goes beside it, under its own name.
    assert [pathlib.Path(c).name for c in cibles] == ["2026-12-09-point-hebdo-1405.mp3.part"]


def test_an_mp3_left_alone_still_takes_its_name(tmp_path):
    """A's note was deleted by hand, its MP3 kept: B must not get that name
    (the mp3 sink would refuse it on every reprocess -- no MP3, WAV for good)."""
    cfg = config(tmp_path)
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "2026-12-09-point-hebdo.mp3").write_bytes(b"ID3 audio de A")
    b = seance(tmp_path, "2026-12-09_14-05", 14)
    assert markdown.emplacement(b, cfg)[1] == "2026-12-09-point-hebdo-1405"
    b.audio = notes / "2026-12-09-point-hebdo-1405.mp3"
    b.audio.write_bytes(b"ID3 audio de B")      # its own MP3 does not move it on
    assert markdown.emplacement(b, cfg)[1] == "2026-12-09-point-hebdo-1405"
    a = seance(tmp_path, "2026-12-09_09-05", 9)
    a.audio = notes / "2026-12-09-point-hebdo.mp3"
    assert markdown.emplacement(a, cfg)[1] == "2026-12-09-point-hebdo"


def test_mp3_last_guard_when_one_appears_after_the_name_was_chosen(tmp_path, monkeypatch):
    """emplacement() saw the name free, then an MP3 appeared under it (another
    worker, a copy by hand): never written over -- the WAV stay."""
    cfg, journal = config(tmp_path), []
    notes = tmp_path / "notes"
    b = seance(tmp_path, "2026-12-09_14-05", 14)
    monkeypatch.setattr(mp3.audio, "ensure_mixed", lambda *a: True)
    vrai = mp3.emplacement

    def puis_arrive(session, c):
        out, base = vrai(session, c)
        out.mkdir(parents=True, exist_ok=True)
        (out / (base + ".mp3")).write_bytes(b"ID3 arrived meanwhile")
        return out, base
    monkeypatch.setattr(mp3, "emplacement", puis_arrive)

    def ffmpeg(*a, **k):
        raise AssertionError("ffmpeg was about to write over it")
    monkeypatch.setattr(subprocess, "run", ffmpeg)
    mp3.Mp3Sink().deliver(b, cfg, journal.append)
    assert (notes / "2026-12-09-point-hebdo.mp3").read_bytes() == b"ID3 arrived meanwhile"
    assert b.audio is None
    assert any("not this session's" in line for line in journal)
