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
    st.incomplets = set()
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


def test_names_after_a_finished_run_are_queued_not_delivered_here(tmp_path, monkeypatch):
    st = etat(tmp_path)
    st.busy = st.travail = ""                # the run finished
    seance = types.SimpleNamespace(id="2026-12-08_10-00", segments=[1], noms={},
                                   save=lambda: None)
    st.derniere = seance
    monkeypatch.setattr(pipeline, "deliver",
                        lambda *a: (_ for _ in ()).throw(AssertionError("sink in socket thread")))
    r = st.noms({"Speaker 1": "Régis"})
    assert r["ok"] is True
    assert st.jobs.get_nowait() == (seance, [])


def seance_de(st):
    seance = types.SimpleNamespace(id="2026-12-08_10-00", segments=[1], noms={},
                                   save=lambda: None)
    st.derniere = seance
    return seance


def test_names_refused_while_the_abandoned_run_is_still_in_flight(tmp_path):
    st = etat(tmp_path)
    seance_de(st)
    st.abandon()                             # busy "" but travail still set
    assert st.noms({"Speaker 1": "Régis"})["ok"] is False
    assert st.jobs.empty()


def test_names_refused_behind_a_queued_reprocess(tmp_path):
    st = etat(tmp_path)
    st.busy, st.travail = "autre", "autre"   # the worker is on another job
    seance_de(st)
    st.jobs.put(("reprocess of the same session, a NEW object", None))
    assert st.noms({"Speaker 1": "Régis"})["ok"] is False
    assert st.jobs.qsize() == 1


def test_names_on_a_partial_transcript_run_no_sink(tmp_path):
    st = etat(tmp_path)
    st.busy = st.travail = ""
    seance = seance_de(st)
    st.incomplets.add(seance.id)             # abandoned: segments are partial
    r = st.noms({"Speaker 1": "Régis"})
    assert r["ok"] is True and r["queued"] is False
    assert st.jobs.empty() and seance.noms == {"Speaker 1": "Régis"}


def test_the_worker_marks_unfinished_runs(monkeypatch):
    st = etat(None)
    st.busy = st.travail = ""
    st.report = lambda line: None
    st._verifier_modeles = lambda: None
    st.active = lambda: None
    resultats = iter([False, True])
    monkeypatch.setattr(pipeline, "process", lambda *a, **k: next(resultats))
    threading.Thread(target=st._worker, daemon=True).start()
    s = types.SimpleNamespace(id="x")
    st.jobs.put((s, None))
    for _ in range(200):
        if "x" in st.incomplets:
            break
        threading.Event().wait(0.01)
    assert "x" in st.incomplets
    st.jobs.put((s, None))
    for _ in range(200):
        if "x" not in st.incomplets:
            break
        threading.Event().wait(0.01)
    assert "x" not in st.incomplets
