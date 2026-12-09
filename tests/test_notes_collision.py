"""markdown/mp3: two sessions with the same title on the same day keep their
own notes and their own MP3."""
import subprocess
import time
import types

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

    def ffmpeg(*a, **k):
        raise AssertionError("ffmpeg was about to write over %s" % autre.name)
    monkeypatch.setattr(subprocess, "run", ffmpeg)
    mp3.Mp3Sink().deliver(b, cfg, journal.append)
    assert autre.read_bytes() == b"ID3 the only copy"
    assert b.audio is None
    assert any("not this session's" in line for line in journal)
