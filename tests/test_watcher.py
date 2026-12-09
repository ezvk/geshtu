"""pipewire WATCHER.resolve: a stream that dies is replaced only by the one
stream with its title, never by a neighbour tab."""
import json
import sys

from geshtu.builtin import pipewire


def resolveur(tmp_path, monkeypatch, spec):
    """The watcher's own code, run as the script it becomes. Without
    watch.pid its loop ends at once: only the definitions remain."""
    monkeypatch.setattr(sys, "argv", ["watch.py", str(tmp_path), json.dumps(spec)])
    ns = {"__name__": "watch"}
    exec(compile(pipewire.WATCHER, "watch.py", "exec"), ns)
    return ns["resolve"], ns["spec"]


def flux(pid, titre, nom="Firefox"):
    return {"media.class": "Stream/Output/Audio", "application.name": nom,
            "application.process.id": pid, "media.name": titre}


def test_the_live_node_is_kept(tmp_path, monkeypatch):
    resolve, _ = resolveur(tmp_path, monkeypatch, {"node": 50, "pid": 7, "media": "AudioStream"})
    assert resolve([], {50: flux(7, "AudioStream"), 51: flux(7, "AudioStream")}) == [50]


def test_generic_title_is_not_followed_to_the_next_tab(tmp_path, monkeypatch):
    # The meeting tab (node 50, "AudioStream") was reloaded; another tab of the
    # same Firefox plays a video, also "AudioStream".
    resolve, spec = resolveur(tmp_path, monkeypatch, {"node": 50, "pid": 7, "media": "AudioStream"})
    assert resolve([], {61: flux(7, "AudioStream")}) == []
    assert spec["node"] == 50


def test_two_candidates_neither_is_taken(tmp_path, monkeypatch):
    resolve, _ = resolveur(tmp_path, monkeypatch, {"node": 50, "pid": 7, "media": "Réunion — Meet"})
    assert resolve([], {61: flux(7, "Réunion — Meet"), 62: flux(7, "Réunion — Meet")}) == []


def test_a_reload_with_a_specific_title_is_followed(tmp_path, monkeypatch):
    resolve, spec = resolveur(tmp_path, monkeypatch, {"node": 50, "pid": 7, "media": "Réunion — Meet"})
    assert resolve([], {61: flux(7, "Réunion — Meet"), 62: flux(7, "AudioStream"),
                        63: flux(9, "Réunion — Meet")}) == [61]
    assert spec["node"] == 61


def test_whole_application_unchanged(tmp_path, monkeypatch):
    resolve, _ = resolveur(tmp_path, monkeypatch, {"node": None, "appli": "teams-for-linux"})
    assert resolve([], {3: flux(1, "a", "teams-for-linux"), 4: flux(1, "b", "teams-for-linux"),
                        5: flux(2, "c")}) == [3, 4]


def test_a_lost_stream_is_written_down_then_its_recovery(tmp_path):
    """The real watcher script, with pw-dump/pw-link faked on PATH: the
    followed node dies (silence from then on), then its unique title comes
    back. Both are written, and suivi() reads them."""
    import os
    import subprocess
    import time
    outils = tmp_path / "bin"
    outils.mkdir()
    (outils / "pw-dump").write_text('#!/bin/sh\ncat "$FAUX_DUMP"\n')
    (outils / "pw-link").write_text("#!/bin/sh\nexit 1\n")
    for f in outils.iterdir():
        f.chmod(0o755)
    dump = tmp_path / "dump.json"

    def joue(*noeuds):
        dump.write_text(json.dumps([{"id": n, "type": "PipeWire:Interface:Node",
                                     "info": {"props": flux(7, "Réunion — Meet")}} for n in noeuds]))
    seance = tmp_path / "seance"
    seance.mkdir()
    (seance / "watch.pid").write_text("1")
    (seance / "watch.py").write_text(pipewire.WATCHER)
    joue(50)
    env = dict(os.environ, PATH="%s:%s" % (outils, os.environ["PATH"]), FAUX_DUMP=str(dump))
    p = subprocess.Popen([sys.executable, str(seance / "watch.py"), str(seance),
                          json.dumps({"node": 50, "pid": 7, "media": "Réunion — Meet"})], env=env)

    def attend(cond):
        fin = time.time() + 8
        while not cond() and time.time() < fin:
            time.sleep(0.1)
        return cond()
    try:
        time.sleep(0.5)
        assert pipewire.suivi(seance) == {"perdu": False, "pertes": 0}
        joue()                                          # the tab is reloaded: node gone
        assert attend(lambda: pipewire.suivi(seance)["perdu"])
        joue(61)                                        # its title is back, once
        assert attend(lambda: not pipewire.suivi(seance)["perdu"])
        assert pipewire.suivi(seance) == {"perdu": False, "pertes": 1}
    finally:
        (seance / "watch.pid").unlink()
        p.wait(timeout=10)


def test_suivi_without_a_watcher(tmp_path):
    assert pipewire.suivi(tmp_path) == {"perdu": False, "pertes": 0}
    (tmp_path / "perdu.log").write_text("1 perdu 50\n2 repris 61\n3 perdu 61\n")
    assert pipewire.suivi(tmp_path) == {"perdu": True, "pertes": 2}
