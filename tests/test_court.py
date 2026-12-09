"""dictation / voice command use the engines as chosen at runtime; start needs a target."""
import pathlib
import threading
import types

from geshtu import audio, config, daemon, engines, models

ASR = "http://127.0.0.1:18194/v3/audio/transcriptions"


def etat(tmp_path):
    st = daemon.State.__new__(daemon.State)
    eng = config.Engine(name="asr", endpoint=ASR, model="whisper")
    st.cfg = config.Config(sessions=pathlib.Path(tmp_path), rate=16000, channels=1,
                           engines={"asr": eng}, stages=[], sinks=[], raw={})
    st.models, st.endpoints, st.prefs = {}, {}, {}
    st.lock = threading.RLock()
    st.session = None
    st.report = lambda line: None
    return st


def test_dictation_uses_the_endpoint_chosen_at_runtime(tmp_path, monkeypatch):
    st = etat(tmp_path)
    st.endpoints["asr"] = "http://ailleurs:9/v1/audio/transcriptions"
    wav = tmp_path / "prise.wav"
    wav.write_bytes(b"RIFF")
    vus = []
    monkeypatch.setattr(audio, "is_silent", lambda *a, **k: False)
    monkeypatch.setattr(engines, "transcribe", lambda e, p, lang: vus.append(e.endpoint) or "ok")
    session = types.SimpleNamespace(tracks=[types.SimpleNamespace(segments=[wav])])
    assert st._transcris_court(session) == "ok"
    assert vus == ["http://ailleurs:9/v1/audio/transcriptions"]


def test_start_without_target_is_refused(tmp_path):
    st = etat(tmp_path)
    st.traducteur = types.SimpleNamespace(status=lambda: {"etat": "idle"})
    st.source_name = "pipewire"
    st.sources = {"pipewire": types.SimpleNamespace(targets=lambda: [])}
    st.direct = types.SimpleNamespace(start=lambda *a: None)
    st.ecran_actif = lambda: False
    st.langue_entree = lambda: "fr"
    assert st.start([], "fr") == {"ok": False, "error": "no target -- see `geshtu targets`"}
    assert st.session is None
    assert list(tmp_path.iterdir()) == []


def test_two_recordings_in_one_minute_get_two_folders(tmp_path, monkeypatch):
    st = etat(tmp_path)
    st.traducteur = types.SimpleNamespace(status=lambda: {"etat": "idle"})
    st.source_name = "pipewire"
    piste = models.Track(kind="output", source="x")
    src = types.SimpleNamespace(
        targets=lambda: [types.SimpleNamespace(key="default:output", kind="output",
                                               label="tout")],
        start=lambda session, target, i: piste,
        stop=lambda session: None)
    st.sources = {"pipewire": src}
    st.direct = types.SimpleNamespace(start=lambda *a: None)
    st.ecran_actif = lambda: False
    st.langue_entree = lambda: "fr"
    monkeypatch.setattr(daemon.time, "strftime", lambda f, *a: "2026-12-09_10-00")
    a = st.start(["default:output"], "fr")["session"]
    st.session = None                       # stopped
    b = st.start(["default:output"], "fr")["session"]
    assert (a, b) == ("2026-12-09_10-00", "2026-12-09_10-00_2")
    assert sorted(["2026-12-09_10-01", b, a]) == [a, b, "2026-12-09_10-01"]
