"""pipewire._alive / stop(): a recorder that exited is not waited for."""
import os
import subprocess
import sys
import time

from geshtu import models
from geshtu.builtin import pipewire


def etat(pid):
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0]
    except OSError:
        return ""


def test_an_exited_child_is_not_alive():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    fin = time.time() + 10
    while etat(p.pid) not in ("Z", "") and time.time() < fin:
        time.sleep(0.01)
    assert etat(p.pid) == "Z"                       # exited, not reaped
    assert pipewire._alive(p.pid) is False
    assert p.wait(timeout=1) == 0                   # subprocess copes with the reaped child


def test_a_running_process_is_alive():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert pipewire._alive(p.pid) is True
        assert pipewire._alive(os.getppid()) is True    # not our child: probed only
    finally:
        p.kill()
        p.wait()


def test_stop_does_not_wait_for_an_exited_recorder(tmp_path, monkeypatch):
    # A recorder that ends on SIGINT, as pw-record does.
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    (tmp_path / "default-mic.pid").write_text(str(p.pid))
    session = models.Session(id="t", root=tmp_path)
    monkeypatch.setattr(pipewire.PipeWireSource, "_cut_links", lambda self, s: None)
    monkeypatch.setattr(pipewire.PipeWireSource, "_destroy_sink", lambda self: None)
    t0 = time.time()
    pipewire.PipeWireSource().stop(session)
    assert time.time() - t0 < 2.0                   # was the full 5 s
    p.wait(timeout=1)
    assert etat(p.pid) == ""                        # gone, not left as a zombie


def test_pid_zero_reaps_no_other_child():
    """waitpid(0) reaps ANY child of the group: another thread's ffmpeg lost
    its exit code to a pid file holding 0."""
    p = subprocess.Popen([sys.executable, "-c", "raise SystemExit(3)"])
    fin = time.time() + 10
    while etat(p.pid) != "Z" and time.time() < fin:
        time.sleep(0.01)
    assert pipewire._alive(0) is False and pipewire._alive(-1) is False
    assert p.wait(timeout=5) == 3


def test_stop_signals_no_group(tmp_path, monkeypatch):
    """kill(0) is the daemon's own group, kill(-1) every process of the user."""
    s = models.Session(id="x", root=tmp_path, language="fr", started=0.0)
    (tmp_path / "a.pid").write_text("0")
    (tmp_path / "b.pid").write_text("-1")
    envoyes = []
    monkeypatch.setattr(pipewire.os, "kill", lambda pid, sig: envoyes.append(pid))
    monkeypatch.setattr(pipewire.PipeWireSource, "_cut_links", lambda self, s: None)
    # Never the real PipeWire: on utu it would destroy a live geshtu-tap.
    monkeypatch.setattr(pipewire.PipeWireSource, "_destroy_sink", lambda self: None)
    pipewire.PipeWireSource().stop(s)
    assert envoyes == []
