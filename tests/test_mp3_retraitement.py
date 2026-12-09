"""mp3: a reprocess of a session already kept as MP3 leaves no WAV behind."""
from geshtu import models
from geshtu.builtin import mp3


def test_reprocess_clears_what_it_decoded(tmp_path):
    racine = tmp_path / "seance"
    (racine / "slices").mkdir(parents=True)
    (racine / "slices" / "000.wav").write_bytes(b"x" * 1000)
    (racine / "mixed.wav").write_bytes(b"x" * 1000)           # decoded back from the MP3
    (racine / "resume-abc.wav").write_bytes(b"cache")          # read-aloud cache: stays
    garde = tmp_path / "notes" / "2026-12-09-point.mp3"
    garde.parent.mkdir()
    garde.write_bytes(b"ID3")
    s = models.Session(id="s", root=racine)
    s.audio, s.mixed = garde, racine / "mixed.wav"
    journal = []
    mp3.Mp3Sink().deliver(s, None, journal.append)
    assert sorted(p.name for p in racine.iterdir()) == ["resume-abc.wav", "session.json"]
    assert garde.read_bytes() == b"ID3" and s.mixed is None


def test_already_done_and_clean_touches_nothing(tmp_path):
    racine = tmp_path / "seance"
    racine.mkdir()
    garde = tmp_path / "a.mp3"
    garde.write_bytes(b"ID3")
    s = models.Session(id="s", root=racine)
    s.audio = garde
    journal = []
    mp3.Mp3Sink().deliver(s, None, journal.append)
    assert journal == [] and list(racine.iterdir()) == []
