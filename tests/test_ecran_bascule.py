"""daemon `set-ecran`: the window switch wins over [ecran] actif, and persists."""
import json
import pathlib
import threading
import types

from geshtu import daemon


def etat(tmp_path, actif_config):
    st = daemon.State.__new__(daemon.State)
    st.cfg = types.SimpleNamespace(raw={"ecran": {"actif": actif_config}},
                                   sessions=pathlib.Path(tmp_path))
    st.prefs = {}
    st.lock = threading.RLock()
    st.report = lambda line: None
    return st


def test_config_is_the_default(tmp_path):
    assert etat(tmp_path, True).ecran_actif() is True
    assert etat(tmp_path, False).ecran_actif() is False


def test_switch_wins_and_is_saved(tmp_path):
    st = etat(tmp_path, True)
    assert st.set_ecran(False) == {"ok": True, "ecran": False}
    assert st.ecran_actif() is False
    assert json.loads(st._prefs_path().read_text())["ecran"] is False
    st.set_ecran(True)
    assert st.ecran_actif() is True


def test_refuses_non_booleans(tmp_path):
    st = etat(tmp_path, True)
    assert st.set_ecran("off")["ok"] is False
    assert st.set_ecran(None)["ok"] is False
    assert st.ecran_actif() is True
