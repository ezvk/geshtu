"""An abandoned run is still in flight until its next progress line: nothing may act
as if it were over, and the sinks, once started, finish."""
import json
import queue
import threading
import types

from geshtu import daemon, models, pipeline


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



SID = "2026-12-08_10-00"


def etat(tmp_path, stages=("diarise", "transcribe")):
    st = daemon.State.__new__(daemon.State)
    st.lock = threading.RLock()
    st.annule = threading.Event()
    st.jobs = queue.Queue()
    st.session = None
    st.derniere = None
    st.cfg = types.SimpleNamespace(sessions=tmp_path, stages=list(stages))
    st.report = lambda line: None
    st.busy = st.travail = SID
    st.incomplets = set()
    return st


def ecris_seance(tmp_path, sid, texte):
    """A session as the worker leaves it on disk."""
    (tmp_path / sid).mkdir(exist_ok=True)
    (tmp_path / sid / "session.json").write_text(json.dumps(
        {"id": sid, "segments": [{"start": 0, "end": 1, "text": texte}]}))
    return models.Session.load(tmp_path / sid)


def test_after_abandon_resumer_waits_for_the_worker(tmp_path):
    # the PREVIOUS meeting, transcribed: what resumer would wrongly pick
    ecris_seance(tmp_path, "2026-12-07_10-00", "x")
    st = etat(tmp_path)
    assert st.abandon()["ok"] is True
    assert st.busy == ""                     # the window is free at once
    r = st.resumer()                         # but the run is not over
    assert r["ok"] is False and "en cours" in r["error"]
    assert st.jobs.empty()


def test_resumer_refuses_a_partial_transcript(tmp_path):
    ecris_seance(tmp_path, SID, "début seulement")
    st = etat(tmp_path)
    st.busy = st.travail = ""
    st.incomplets.add(SID)                   # the last transcription was abandoned
    r = st.resumer()
    assert r["ok"] is False and "reprocess" in r["error"]
    assert st.jobs.empty()


def test_names_after_a_finished_run_are_queued_not_delivered_here(tmp_path, monkeypatch):
    st = etat(tmp_path)
    st.busy = st.travail = ""                # the run finished
    ecris_seance(tmp_path, SID, "x")
    st.derniere = models.Session.load(tmp_path / SID)
    monkeypatch.setattr(pipeline, "deliver",
                        lambda *a: (_ for _ in ()).throw(AssertionError("sink in socket thread")))
    r = st.noms({"Speaker 1": "Régis"})
    assert r["ok"] is True
    seance, etapes = st.jobs.get_nowait()
    assert (seance.id, etapes) == (SID, [])


def test_names_use_the_session_on_disk_not_the_one_kept_in_memory(tmp_path):
    st = etat(tmp_path)
    st.busy = st.travail = ""
    st.derniere = ecris_seance(tmp_path, SID, "transcription partielle")   # first run
    ecris_seance(tmp_path, SID, "transcription complète")                  # reprocess, since
    assert st.noms({"Speaker 1": "Régis"})["ok"] is True
    seance, _ = st.jobs.get_nowait()
    assert seance.segments[0].text == "transcription complète"
    sur_disque = models.Session.load(tmp_path / SID)
    assert sur_disque.segments[0].text == "transcription complète"
    assert sur_disque.noms == {"Speaker 1": "Régis"}


def seance_de(st, tmp_path):
    st.derniere = ecris_seance(tmp_path, SID, "x")
    return st.derniere


def test_names_refused_while_the_abandoned_run_is_still_in_flight(tmp_path):
    st = etat(tmp_path)
    seance_de(st, tmp_path)
    st.abandon()                             # busy "" but travail still set
    assert st.noms({"Speaker 1": "Régis"})["ok"] is False
    assert st.jobs.empty()


def test_names_refused_behind_a_queued_reprocess(tmp_path):
    st = etat(tmp_path)
    st.busy, st.travail = "autre", "autre"   # the worker is on another job
    seance_de(st, tmp_path)
    st.jobs.put(("reprocess of the same session, a NEW object", None))
    assert st.noms({"Speaker 1": "Régis"})["ok"] is False
    assert st.jobs.qsize() == 1


def test_names_on_a_partial_transcript_run_no_sink(tmp_path):
    st = etat(tmp_path)
    st.busy = st.travail = ""
    seance_de(st, tmp_path)
    st.incomplets.add(SID)                   # abandoned: segments are partial
    r = st.noms({"Speaker 1": "Régis"})
    assert r["ok"] is True and r["queued"] is False
    assert st.jobs.empty()
    assert models.Session.load(tmp_path / SID).noms == {"Speaker 1": "Régis"}


def lance(st, jobs):
    """Run the real worker on `jobs`, wait until it has taken them all."""
    st.busy = st.travail = ""
    st._verifier_modeles = lambda: None
    threading.Thread(target=st._worker, daemon=True).start()
    for job in jobs:
        st.jobs.put(job)
    for _ in range(300):
        if st.jobs.empty() and not st.travail:
            threading.Event().wait(0.05)
            if st.jobs.empty() and not st.travail:
                return
        threading.Event().wait(0.01)
    raise AssertionError("worker did not finish")


def test_the_real_process_leaves_a_finished_run_out(tmp_path, monkeypatch):
    abandonner = threading.Event()

    class Transcrit:
        def run(self, session, cfg, report):
            report("slice 1")
            if abandonner.is_set():
                st.annule.set()
                report("slice 2")            # the abort is taken here

    monkeypatch.setattr(pipeline.plugins, "stages", lambda: {"transcribe": Transcrit})
    monkeypatch.setattr(pipeline.plugins, "sinks", lambda: {})
    st = etat(tmp_path, stages=["transcribe"])
    st.active = lambda: types.SimpleNamespace(stages=["transcribe"], sinks=[])
    seance = models.Session(id=SID, root=tmp_path)
    abandonner.set()
    lance(st, [(seance, None)])
    assert SID in st.incomplets              # abandoned during transcription
    abandonner.clear()
    lance(st, [(seance, None)])
    assert SID not in st.incomplets          # finished: the real process says True


def test_only_a_transcribing_run_decides(tmp_path, monkeypatch):
    st = etat(tmp_path)
    st.active = lambda: None
    resultats = iter([False, True, False, True])
    monkeypatch.setattr(pipeline, "process", lambda *a, **k: next(resultats))
    s = types.SimpleNamespace(id=SID)
    lance(st, [(s, None)])                          # transcription abandoned
    assert SID in st.incomplets
    lance(st, [(s, ["chapter", "summarise"])])      # resumer finishes: still partial
    assert SID in st.incomplets
    st.incomplets.clear()
    lance(st, [(s, ["chapter", "summarise"])])      # resumer fails: transcript is whole
    assert SID not in st.incomplets
    lance(st, [(s, None)])                          # a full run that finishes
    assert SID not in st.incomplets
