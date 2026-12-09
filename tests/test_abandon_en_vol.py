"""An abandoned run is still in flight until its next progress line: nothing may act
as if it were over, and the sinks, once started, finish."""
import queue
import threading
import types

from geshtu import daemon, pipeline


def test_an_abort_during_the_sinks_lets_them_finish(monkeypatch):
    annule, journal = threading.Event(), []

    class Mp3:
        def deliver(self, session, cfg, report):
            annule.set()                      # the button, pressed during mp3
            report("mp3 written, WAVs deleted")

    class Note:
        def deliver(self, session, cfg, report):
            journal.append("note")

    monkeypatch.setattr(pipeline.plugins, "stages", lambda: {})
    monkeypatch.setattr(pipeline.plugins, "sinks", lambda: {"mp3": Mp3, "markdown": Note})
    cfg = types.SimpleNamespace(stages=[], sinks=["mp3", "markdown"])
    s = types.SimpleNamespace(save=lambda: None)
    assert pipeline.process(s, cfg, journal.append, annule=annule) is True
    assert "note" in journal
    assert not any(line.startswith("abandoned") for line in journal)


def etat(tmp_path):
    st = daemon.State.__new__(daemon.State)
    st.lock = threading.RLock()
    st.annule = threading.Event()
    st.jobs = queue.Queue()
    st.session = None
    st.cfg = types.SimpleNamespace(sessions=tmp_path)
    st.report = lambda line: None
    st.busy = st.travail = "2026-12-08_10-00"
    return st


def test_after_abandon_resumer_waits_for_the_worker(tmp_path):
    # the PREVIOUS meeting, transcribed: what resumer would wrongly pick
    (tmp_path / "2026-12-07_10-00").mkdir()
    (tmp_path / "2026-12-07_10-00" / "session.json").write_text(
        '{"id": "2026-12-07_10-00", "segments": [{"start": 0, "end": 1, "text": "x"}]}')
    st = etat(tmp_path)
    assert st.abandon()["ok"] is True
    assert st.busy == ""                     # the window is free at once
    r = st.resumer()                         # but the run is not over
    assert r["ok"] is False and "en cours" in r["error"]
    assert st.jobs.empty()


def test_names_after_abandon_are_queued_not_delivered_here(tmp_path, monkeypatch):
    st = etat(tmp_path)
    st.abandon()
    st.travail = ""                          # the worker has let go of it
    seance = types.SimpleNamespace(id="2026-12-08_10-00", segments=[1], noms={},
                                   save=lambda: None)
    st.derniere = seance
    monkeypatch.setattr(pipeline, "deliver",
                        lambda *a: (_ for _ in ()).throw(AssertionError("sink in socket thread")))
    r = st.noms({"Speaker 1": "Régis"})
    assert r["ok"] is True
    assert st.jobs.get_nowait() == (seance, [])
