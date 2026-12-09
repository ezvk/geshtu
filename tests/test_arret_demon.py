"""The daemon stopping (SIGTERM from systemd) ends what is running, in parallel."""
import pathlib
import threading
import types

from geshtu import daemon, models, serveur


def test_a_recording_is_closed_and_saved(tmp_path):
    st = daemon.State.__new__(daemon.State)
    st.lock = threading.RLock()
    journal, arretes = [], []
    st.report = journal.append
    session = models.Session(id="2026-12-09_10-00", root=pathlib.Path(tmp_path))
    st.session, st.dictee_session, st.commande_session = session, None, None
    st.capture_ecran = types.SimpleNamespace(stop=lambda: arretes.append("ecran"))
    st.direct = types.SimpleNamespace(stop=lambda: arretes.append("direct"))
    st.lecteur = types.SimpleNamespace(stop=lambda: arretes.append("lecteur"))
    st.source_for = lambda s: types.SimpleNamespace(stop=lambda s: arretes.append("source"))
    st.arrete_en_cours()
    assert st.session is None and st.capture_ecran is None
    assert arretes == ["source", "direct", "lecteur", "ecran"]
    assert models.Session.load(tmp_path).ended is not None
    assert "geshtu reprocess 2026-12-09_10-00" in journal[-1]


def test_nothing_running_is_fine():
    st = daemon.State.__new__(daemon.State)
    st.lock = threading.RLock()
    st.session = st.dictee_session = st.commande_session = st.capture_ecran = None
    st.direct = types.SimpleNamespace(stop=lambda: None)
    st.lecteur = None
    st.arrete_en_cours()


def test_servers_are_all_signalled_before_any_wait(tmp_path):
    ordre = []

    class Proc:
        def __init__(self, nom):
            self.nom, self.fini = nom, False

        def poll(self):
            return 0 if self.fini else None

        def terminate(self):
            ordre.append(("term", self.nom))
            if self.nom == "weekly":
                self.fini = True             # a fast one: gone at SIGTERM

        def wait(self, delai=None):
            ordre.append(("wait", self.nom))
            self.fini = True

    g = serveur.Serveurs.__new__(serveur.Serveurs)
    g.tous = {}
    for nom in ("stable", "weekly"):
        s = serveur.Serveur(nom, "/bin/true", 1, tmp_path, report=lambda _l: None)
        s.proc = Proc(nom)
        g.tous[nom] = s
    assert g.arrete_tout("test") == ["stable", "weekly"]
    assert ordre.index(("term", "weekly")) < ordre.index(("wait", "stable"))
    assert ("wait", "weekly") not in ordre
