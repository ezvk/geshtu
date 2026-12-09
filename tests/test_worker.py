"""daemon worker and socket handler: one failing job never stops the daemon."""
import io
import json
import queue
import threading
import types

from geshtu import daemon, pipeline


def etat(monkeypatch, faits):
    st = daemon.State.__new__(daemon.State)
    st.lock = threading.RLock()
    st.annule = threading.Event()
    st.jobs = queue.Queue()
    st.busy = ""
    st.travail = ""
    st.incomplets = set()
    st.cfg = types.SimpleNamespace(stages=["transcribe"])
    st.journal = []
    st.report = st.journal.append
    st._verifier_modeles = lambda: None
    st.active = lambda: None

    def process(session, cfg, report, etapes, annule=None):
        if session.id == "casse":
            raise SystemExit("no engine named 'x'; declare [engines.x] in the config")
        faits.append(session.id)
    monkeypatch.setattr(pipeline, "process", process)
    return st


def test_systemexit_in_a_job_does_not_kill_the_worker(monkeypatch):
    faits = []
    st = etat(monkeypatch, faits)
    threading.Thread(target=st._worker, daemon=True).start()
    st.jobs.put((types.SimpleNamespace(id="casse"), None))
    st.jobs.put((types.SimpleNamespace(id="suivant"), None))
    for _ in range(200):
        if faits:
            break
        threading.Event().wait(0.01)
    assert faits == ["suivant"]
    assert any("SystemExit" in line for line in st.journal)


def test_handler_answers_a_systemexit(monkeypatch):
    h = daemon.Handler.__new__(daemon.Handler)
    h.rfile = io.BytesIO(b'{"cmd": "x"}\n')
    h.wfile = io.BytesIO()

    def boum(msg):
        raise SystemExit("no engine named 'embed'")
    h._dispatch = boum
    h.handle()
    assert json.loads(h.wfile.getvalue()) == {"ok": False, "error": "no engine named 'embed'"}
