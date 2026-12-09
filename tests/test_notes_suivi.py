"""markdown: a summary note kept by a rewrite without summary is still
removed once the session is renamed."""
import time
import types

from geshtu import models
from geshtu.builtin import markdown


def test_kept_summary_note_is_removed_after_a_rename(tmp_path):
    cfg = types.SimpleNamespace(raw={"markdown": {"folder": str(tmp_path / "notes")}})
    racine = tmp_path / "s"
    racine.mkdir()
    s = models.Session(id="2026-12-09_10-00", root=racine, language="fr",
                       started=time.mktime((2026, 12, 9, 10, 0, 0, 0, 0, -1)), title="Budget")
    s.segments = [models.Segment(start=0.0, end=4.0, text="bonjour")]
    s.summary = "Le budget."
    ecrit = markdown.MarkdownSink().deliver
    ecrit(s, cfg, lambda *a: None)                          # summary + transcript
    s.summary = ""
    ecrit(s, cfg, lambda *a: None)                          # rewritten without summary
    assert (tmp_path / "notes" / "2026-12-09-budget-resume.md").exists()   # kept, as before
    s.title, s.summary = "Budget 2027", "Le budget 2027."
    ecrit(s, cfg, lambda *a: None)                          # renamed
    assert sorted(p.name for p in (tmp_path / "notes").iterdir()) == [
        "2026-12-09-budget-2027-resume.md", "2026-12-09-budget-2027-transcription.md"]
