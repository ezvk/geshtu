"""direct / traduction / lecture: an engine chosen while the daemon runs
(set-model, State.active()) is the one used -- not the one of the file."""
import threading
import types

import pytest

from geshtu import direct, lecture, traduction


def etat(tmp_path):
    fichier = types.SimpleNamespace(raw={"traduction": {"attenuation_db": 0}},
                                    engine=lambda n: "fichier:" + n,
                                    traducteur=lambda choix: None)
    choisi = types.SimpleNamespace(raw=fichier.raw, engine=lambda n: "a-chaud:" + n,
                                   traducteur=lambda choix: None)
    return types.SimpleNamespace(cfg=fichier, active=lambda: choisi, session=None,
                                 report=lambda *a: None, traducteur_choisi=lambda: "",
                                 language=lambda: "fr")


@pytest.fixture
def vus(monkeypatch):
    vus = []

    def transcribe(eng, *a):
        vus.append(eng)
        return ""

    def chat(eng, *a, **k):
        vus.append(eng)
        return ""

    def speak(eng, *a):
        vus.append(eng)
        raise RuntimeError("stop here")
    for m in (direct, traduction, lecture):
        monkeypatch.setattr(m.engines, "transcribe", transcribe)
        monkeypatch.setattr(m.engines, "chat", chat, raising=False)
        monkeypatch.setattr(m.engines, "speak", speak, raising=False)
    return vus


def test_live_transcript(tmp_path, vus):
    d = direct.Direct(etat(tmp_path))
    seance = types.SimpleNamespace(langue_entree="fr")
    d._phrase(seance, b"\0\0" * 1600, 0.0, 0.1, tmp_path / "clip.wav", threading.Event())
    assert vus == ["a-chaud:asr"]


def test_translation_listens_translates_and_speaks(tmp_path, monkeypatch, vus):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    t = traduction.Traducteur(etat(tmp_path))
    t.session = types.SimpleNamespace(root=tmp_path)
    t._phrase(b"\0\0" * 1600, "en", "fr", threading.Event())
    t._traduit("hello", "en", "fr")
    t.cible = "fr"
    a_dire = __import__("queue").Queue()
    a_dire.put("bonjour")
    a_dire.put(None)
    t._parle(threading.Event(), a_dire)
    assert vus == ["a-chaud:asr", "a-chaud:llm", "a-chaud:tts"]


def test_reading_aloud_keys_and_speaks_with_the_chosen_voice_model(tmp_path, monkeypatch, vus):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    st = etat(tmp_path)
    moteur = {"fichier": types.SimpleNamespace(endpoint="e", model="fichier"),
              "a-chaud": types.SimpleNamespace(endpoint="e", model="a-chaud")}
    st.cfg.engine = lambda n: moteur["fichier"]
    st.active = lambda: types.SimpleNamespace(raw={}, engine=lambda n: moteur["a-chaud"])
    st.cfg.raw = {}
    lecteur = lecture.Lecteur(st)
    cible = {"id": "x", "texte": "Un passage.", "root": tmp_path, "cache": True, "language": "fr"}
    a = lecteur._cache(cible, "ff_siwis", "fr")
    st.active = lambda: types.SimpleNamespace(raw={}, engine=lambda n: moteur["fichier"])
    assert lecteur._cache(cible, "ff_siwis", "fr") != a     # the key follows the chosen model
    st.active = lambda: types.SimpleNamespace(raw={}, engine=lambda n: moteur["a-chaud"])
    monkeypatch.setattr(lecture.commandes, "dire", lambda *a: None)
    journal = []
    st.report = journal.append
    lecteur._lire(dict(cible, cache=False), 1)
    assert vus == [moteur["a-chaud"]], journal
