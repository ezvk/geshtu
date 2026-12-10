"""ezvk, 2026-12-10 : « quand je change l'adresse du llm il garde gemma4 ».
The model menu of the Preferences must follow the engine's new server."""
import contextlib
import types

import pytest

gui = pytest.importorskip("geshtu.gui")


class Menu:
    def __init__(self):
        self.liste, self.choisi, self.actif = None, None, None

    def set_model(self, m):
        self.liste = [m.get_string(i) for i in range(m.get_n_items())]

    def set_selected(self, i):
        self.choisi = i

    def set_sensitive(self, v):
        self.actif = v


def fenetre():
    f = types.SimpleNamespace(affichage=0, menus_modeles={}, envoye=[])
    @contextlib.contextmanager
    def montre():
        f.affichage += 1
        try:
            yield
        finally:
            f.affichage -= 1
    f.montre = montre
    return f


def test_the_model_menu_shows_the_new_servers_models():
    f, menu = fenetre(), Menu()
    f.menus_modeles["llm"] = (menu, [])
    gui.Window.montre_modeles(f, "llm", {"current": "gemma4-26b",
                                          "available": [{"name": "gemma4-26b"}]})
    assert menu.liste == ["gemma4-26b"]
    gui.Window.montre_modeles(f, "llm", {"current": "qwen3", "available": [
        {"name": "llama-3"}, {"name": "qwen3"}]})
    assert (menu.liste, menu.choisi, menu.actif) == (["llama-3", "qwen3"], 1, True)
    assert f.menus_modeles["llm"][1] == ["llama-3", "qwen3"]   # what set_model picks from


def test_showing_the_models_sends_no_choice(monkeypatch):
    f, menu = fenetre(), Menu()
    f.menus_modeles["llm"] = (menu, ["a", "b"])
    monkeypatch.setattr(gui, "demande", lambda msg, suite, **k: f.envoye.append(msg))
    f.affichage = 1                           # as inside montre_modeles()
    gui.Window.set_model(f, types.SimpleNamespace(get_selected=lambda: 1), None, "llm")
    assert f.envoye == []
    f.affichage = 0                           # témoin : un vrai choix part
    gui.Window.set_model(f, types.SimpleNamespace(get_selected=lambda: 1), None, "llm")
    assert f.envoye == [{"cmd": "set-model", "engine": "llm", "model": "b"}]
