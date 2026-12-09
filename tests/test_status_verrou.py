"""status() reads every helper's state BEFORE taking the daemon's lock."""
import pathlib
import threading
import types

from geshtu import daemon, models


def test_lost_source_is_read_outside_the_lock(tmp_path, monkeypatch):
    st = daemon.State.__new__(daemon.State)
    st.lock = threading.RLock()
    st.session = models.Session(id="2026-12-09_10-00", root=pathlib.Path(tmp_path))
    st.dictee_session = st.commande_session = None
    st.busy = st.travail = ""
    st.log = []
    st.cfg = types.SimpleNamespace(raw={})
    st.ecran_actif = lambda: False
    for nom in ("lecteur", "traducteur", "direct"):
        setattr(st, nom, types.SimpleNamespace(status=lambda: {}))
    tenu = []

    def suivi(root):
        tenu.append(st.lock._is_owned())     # file read + import: never under our lock
        return {"perdu": True, "pertes": []}
    monkeypatch.setattr(daemon, "_suivi", suivi)
    r = st.status()
    assert tenu == [False]
    assert r["source_perdue"] is True
