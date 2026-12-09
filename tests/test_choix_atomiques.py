"""Remembered choices (preferences.json, engines.json, endpoints.json) survive a
write cut short: the old file, or the new one, never half of one."""
import json
import pathlib
import threading
import types

import pytest

from geshtu import daemon


def etat(tmp_path):
    st = daemon.State.__new__(daemon.State)
    st.cfg = types.SimpleNamespace(raw={}, sessions=pathlib.Path(tmp_path))
    st.lock = threading.RLock()
    st.prefs = {}
    st.report = lambda line: None
    return st


def test_a_write_cut_short_keeps_the_previous_choices(tmp_path, monkeypatch):
    st = etat(tmp_path)
    st.set_ecran(False)
    st.prefs = st._load_prefs()
    assert st.prefs == {"ecran": False}

    vraie = pathlib.Path.write_text

    def disque_plein(self, texte, *a, **k):
        vraie(self, texte[: len(texte) // 2], *a, **k)    # half of it lands
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(pathlib.Path, "write_text", disque_plein)
    with pytest.raises(OSError):
        st.set_ecran(True)
    monkeypatch.undo()

    assert json.loads((tmp_path / "preferences.json").read_text()) == {"ecran": False}
    assert st.ecran_actif() is False                 # memory agrees with the file
    assert not (tmp_path / "preferences.tmp").exists()
