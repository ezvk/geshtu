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
