"""lecture: the latest summary found without parsing everything, a stopped
reading leaves no thread and no file behind."""
import json
import os
import threading
import time
import types

from geshtu import lecture


def seance(racine, nom, resume, mtime):
    d = racine / nom
    d.mkdir()
    f = d / "session.json"
    f.write_text(json.dumps({"id": nom, "title": nom, "summary": resume, "chapters": []}))
    os.utime(f, (mtime, mtime))
    return d


def test_latest_summary_and_a_broken_file(tmp_path):
    seance(tmp_path, "ancienne", "résumé ancien", 1000)
    seance(tmp_path, "recente", "résumé récent", 3000)
    seance(tmp_path, "sans-resume", "", 4000)
    casse = tmp_path / "en-ecriture"
    casse.mkdir()
    (casse / "session.json").write_text('{"id": "en-ecri')       # being rewritten
    os.utime(casse / "session.json", (5000, 5000))
    r = lecture.dernier_resume(tmp_path)
    assert r["id"] == "recente" and "résumé récent" in r["texte"]


def test_no_summary_at_all(tmp_path):
    seance(tmp_path, "a", "", 1000)
    assert lecture.dernier_resume(tmp_path) is None
    assert lecture.dernier_resume(tmp_path / "absent") is None


def test_stopped_reading_leaves_no_thread_and_no_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    racine = tmp_path / "seance"
    racine.mkdir()
    fmt = b"\x01\x00\x01\x00\x80\x3e\x00\x00\x00\x7d\x00\x00\x02\x00\x10\x00"
    monkeypatch.setattr(lecture.engines, "speak", lambda *a: lecture._wav(fmt, b"\0\0" * 100))
    st = types.SimpleNamespace(
        cfg=types.SimpleNamespace(raw={}, engine=lambda n: types.SimpleNamespace(endpoint="e", model="m")),
        report=lambda *a: None)
    st.active = lambda: st.cfg
    lecteur = lecture.Lecteur(st)
    joues = []

    def joue(self, f, jeton, arret):            # the listener presses stop during passage 1
        joues.append(f)
        arret.set()
        return False
    monkeypatch.setattr(lecture.Lecteur, "_joue", joue)
    cible = {"root": racine, "id": "s", "title": "", "language": "fr", "cache": True,
             "texte": ". ".join(["Une phrase assez longue pour remplir un passage"] * 80)}
    assert len(lecture.morceaux(cible["texte"])) >= 5
    avant = threading.active_count()
    lecteur.jeton = 1
    lecteur._lire(cible, 1)
    fin = time.time() + 3
    while threading.active_count() > avant and time.time() < fin:
        time.sleep(0.05)
    assert threading.active_count() == avant        # the producer did not stay blocked
    assert joues and joues[0].parent != racine      # played from RAM, not the session folder
    assert not list(racine.glob("lecture-*")) and not list((tmp_path / "run").rglob("lecture-*"))


def test_stop_during_the_synthesis_ends_the_reading(tmp_path, monkeypatch):
    """Stopped while Kokoro works on the first passage: the reader, waiting
    for that passage, must end too -- not wait on the queue for ever."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    fmt = b"\x01\x00\x01\x00\x80\x3e\x00\x00\x00\x7d\x00\x00\x02\x00\x10\x00"
    en_synthese, relache = threading.Event(), threading.Event()

    appels = []

    def speak(*a):
        appels.append(a)
        if len(appels) == 2:                        # the first passage goes through
            en_synthese.set()
            relache.wait(5)
        return lecture._wav(fmt, b"\0\0" * 100)
    monkeypatch.setattr(lecture.engines, "speak", speak)
    monkeypatch.setattr(lecture.commandes, "dire", lambda *a: None)
    st = types.SimpleNamespace(
        cfg=types.SimpleNamespace(raw={}, engine=lambda n: types.SimpleNamespace(endpoint="e", model="m")),
        report=lambda *a: None, language=lambda: "fr")
    st.active = lambda: st.cfg
    lecteur = lecture.Lecteur(st)
    joues = []

    def joue(self, f, jeton, arret):
        joues.append(f.name if f.is_file() else None)   # really written
        return True
    monkeypatch.setattr(lecture.Lecteur, "_joue", joue)
    avant = threading.active_count()
    assert lecteur.bascule("Un premier passage.\n\nUn second passage.")["ok"]
    assert en_synthese.wait(5)
    fin = time.time() + 5
    while not joues and time.time() < fin:          # the first one is played
        time.sleep(0.01)
    lecteur.stop()                                  # during the second synthesis
    relache.set()
    fin = time.time() + 3
    while threading.active_count() > avant and time.time() < fin:
        time.sleep(0.05)
    assert threading.active_count() == avant        # reader and producer both ended
    assert lecteur.status()["etat"] == "idle"
    assert len(joues) == 1 and joues[0] and joues[0].startswith("lecture-")
    assert not list((tmp_path / "run").rglob("lecture-*"))     # it was there, it is gone
