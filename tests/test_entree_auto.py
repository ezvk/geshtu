"""Spoken language left to Whisper (`auto`). ezvk, 2026-12-10: « faudrait un
toggle langue parlée auto ». Measured on OVMS 2026.5.0 (utu, :8094): without a
`language` field Whisper detects each slice; `language=auto` is a 400."""
import types

from test_abandon_en_vol import etat

from geshtu import engines, traduction


class _Rep:
    def __init__(self, corps):
        self.corps = corps

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b'{"text": "bonjour"}'


def _envoye(monkeypatch, tmp_path, langue):
    vu = {}

    def faux_urlopen(req, timeout=None):
        vu["corps"] = req.data
        return _Rep(req.data)

    monkeypatch.setattr(engines.urllib.request, "urlopen", faux_urlopen)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF")
    eng = types.SimpleNamespace(model="whisper", endpoint="http://x/v3/audio/transcriptions",
                                timeout=5, format="", serveur="")
    assert engines.transcribe(eng, wav, langue) == "bonjour"
    return vu["corps"]


def test_auto_sends_no_language_field(monkeypatch, tmp_path):
    assert b'name="language"' not in _envoye(monkeypatch, tmp_path, engines.AUTO)


def test_a_chosen_language_is_still_sent(monkeypatch, tmp_path):
    # témoin : le même chemin envoie bien le champ quand une langue est choisie
    corps = _envoye(monkeypatch, tmp_path, "en")
    assert b'name="language"\r\n\r\nen\r\n' in corps


def _etat_prefs(tmp_path):
    st = etat(tmp_path)
    st.cfg.raw = {"transcription": {"language": "fr"}}
    st.prefs = {}
    return st


def test_auto_keeps_the_fixed_language_for_when_it_is_turned_off(tmp_path):
    st = _etat_prefs(tmp_path)
    assert st.set_langue_entree("en")["ok"]
    assert st.set_langue_entree("auto")["ok"]
    assert st.langue_entree() == "auto"
    lu = st.get_langue_entree()
    assert (lu["auto"], lu["fixe"], lu["langue_entree"]) == (True, "en", "auto")
    assert st.set_langue_entree("en")["ok"]
    assert st.get_langue_entree() == {"ok": True, "langue_entree": "en",
                                      "fixe": "en", "auto": False}


def test_auto_survives_a_restart(tmp_path):
    st = _etat_prefs(tmp_path)
    st.set_langue_entree("auto")
    relu = _etat_prefs(tmp_path)
    relu.prefs = relu._load_prefs()
    assert relu.langue_entree() == "auto"


def test_a_bad_code_is_still_refused(tmp_path):
    st = _etat_prefs(tmp_path)
    assert st.set_langue_entree("français")["ok"] is False
    assert st.prefs == {}


def test_translation_prompt_names_no_source_in_auto(monkeypatch):
    vu = {}
    monkeypatch.setattr(engines, "chat",
                        lambda eng, texte, system="", **k: vu.setdefault("s", system) and "salut")
    state = types.SimpleNamespace(
        cfg=types.SimpleNamespace(traducteur=lambda n: None, raw={}),
        traducteur_choisi=lambda: "",
        active=lambda: types.SimpleNamespace(engine=lambda r: types.SimpleNamespace(model="m")),
        report=lambda l: None)
    t = traduction.Traducteur(state)
    t._traduit("hello", engines.AUTO, "fr")
    assert "ce texte parlé vers le français" in vu["s"]
    vu.clear()
    t._traduit("hello", "en", "fr")           # témoin : la source reste nommée sinon
    assert "parlé du anglais vers le français" in vu["s"]
