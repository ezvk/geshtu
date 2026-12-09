"""ecran.Capture: a failed save is said and retried; fenetre() prefers a meeting."""
import itertools
import json
import pathlib
import subprocess
import threading
import time
import types

from geshtu import ecran


class Rapide(threading.Event):
    """The capture loop's one-second tick, made fast for the test."""

    def wait(self, timeout=None):
        return super().wait(0.01)


def capture(tmp_path, monkeypatch, sauve):
    """A Capture on a still picture; `sauve(cmd)` stands for the JPEG grim."""
    monkeypatch.setattr(ecran, "_vignette", lambda cmd: (bytes(64), 8, 8))
    monkeypatch.setattr(ecran, "_ecran", lambda t, image: image)
    def run(cmd, **k):
        assert k.get("timeout"), "grim without a timeout can hang the capture"
        return sauve(cmd)
    monkeypatch.setattr(subprocess, "run", run)
    session = types.SimpleNamespace(root=tmp_path, started=time.time(), ecrans=[])
    lignes = []
    c = ecran.Capture(session, {}, report=lignes.append)
    c.arret = Rapide()
    return c, session, lignes


def test_a_save_that_hangs_is_said_and_retried(tmp_path, monkeypatch):
    essais = []

    def sauve(cmd):
        essais.append(cmd)
        if len(essais) == 1:
            raise subprocess.TimeoutExpired(cmd, 10)
        return types.SimpleNamespace(returncode=0, stderr=b"")
    c, session, lignes = capture(tmp_path, monkeypatch, sauve)
    c.start()
    for _ in range(200):
        if session.ecrans:
            break
        time.sleep(0.01)
    c.stop()
    assert any("screen save failed" in ligne for ligne in lignes)
    # The picture lost to the failure is taken again, not lost for good.
    assert len(session.ecrans) == 1


def test_a_failed_save_keeps_the_picture_pending(tmp_path, monkeypatch):
    essais = []

    def sauve(cmd):
        essais.append(cmd)
        ok = len(essais) > 1
        return types.SimpleNamespace(returncode=0 if ok else 1, stderr=b"" if ok else b"boom")
    c, session, lignes = capture(tmp_path, monkeypatch, sauve)
    c.start()
    for _ in range(200):
        if session.ecrans:
            break
        time.sleep(0.01)
    c.stop()
    assert any("boom" in ligne for ligne in lignes)
    assert len(session.ecrans) == 1


def lswt(monkeypatch, fenetres):
    sortie = json.dumps({"toplevels": fenetres})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(
        returncode=0, stdout=sortie, stderr=""))


def test_exact_app_id_prefers_the_meeting_window(monkeypatch):
    lswt(monkeypatch, [
        {"app-id": "chromium-browser", "title": "Docs", "identifier": "a"},
        {"app-id": "chromium-browser", "title": "Google Meet - Point", "identifier": "b"},
    ])
    assert ecran.fenetre("chromium-browser") == "b"


def test_exact_app_id_alone(monkeypatch):
    lswt(monkeypatch, [{"app-id": "teams-for-linux", "title": "x", "identifier": "t"}])
    assert ecran.fenetre("teams-for-linux") == "t"


def test_a_save_that_keeps_failing_is_said_once_then_again(tmp_path, monkeypatch):
    # Disk full: the thumbnail works, the JPEG never does.
    essais = []

    def sauve(cmd):
        essais.append(cmd)
        return types.SimpleNamespace(returncode=1, stderr=b"No space left on device")
    c, session, lignes = capture(tmp_path, monkeypatch, sauve)
    c.start()
    for _ in range(500):
        if len(essais) >= 40:
            break
        time.sleep(0.01)
    c.stop()
    dites = [ligne for ligne in lignes if "screen save failed" in ligne]
    assert len(essais) >= 40 and len(dites) == 2      # the 1st and the 30th


def test_a_partial_picture_is_removed(tmp_path, monkeypatch):
    essais = []

    def sauve(cmd):
        essais.append(cmd)
        if len(essais) == 1:
            pathlib.Path(cmd[-1]).write_bytes(b"\xff\xd8 half a jpeg")
            raise subprocess.TimeoutExpired(cmd, 10)
        pathlib.Path(cmd[-1]).write_bytes(b"\xff\xd8 whole")
        return types.SimpleNamespace(returncode=0, stderr=b"")
    c, session, lignes = capture(tmp_path, monkeypatch, sauve)
    # Each try at its own second, as in real life: another file name.
    secondes = itertools.count()
    monkeypatch.setattr(ecran, "_hms", lambda t: "%06d" % next(secondes))
    c.start()
    for _ in range(200):
        if session.ecrans:
            break
        time.sleep(0.01)
    c.stop()
    gardes = sorted(p.name for p in (tmp_path / "ecrans").iterdir())
    assert gardes == [pathlib.Path(session.ecrans[0]).name]


def test_a_failing_save_does_not_look_the_window_up_every_second(tmp_path, monkeypatch):
    # The thumbnail of that same window works: the window is not lost.
    essais, recherches = [], []

    def sauve(cmd):
        essais.append(cmd)
        return types.SimpleNamespace(returncode=1, stderr=b"No space left on device")
    c, session, lignes = capture(tmp_path, monkeypatch, sauve)
    c.raw = {"fenetre": "teams-for-linux"}
    monkeypatch.setattr(ecran, "fenetre", lambda motif: recherches.append(motif) or "w1")
    c.start()
    for _ in range(500):
        if len(essais) >= 40:
            break
        time.sleep(0.01)
    c.stop()
    assert len(essais) >= 40 and len(recherches) == 1
