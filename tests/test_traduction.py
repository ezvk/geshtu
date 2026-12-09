"""traduction: who gets Kokoro's voice, and a daemon that starts whatever the
volume file left behind holds."""
import types

import pytest

from geshtu import models, plugins, traduction


class Source:
    def __init__(self):
        self.arrets = 0

    def targets(self):
        return [plugins.Target("default:mic", "My microphone", "mic"),
                plugins.Target("default:output", "Everything I hear", "output"),
                plugins.Target("node:42", "Firefox", "app"),
                plugins.Target("appli:teams", "teams", "app")]

    def start(self, session, target, index):
        wav = session.root / "capture.wav"
        wav.write_bytes(b"")
        return models.Track(kind=target.kind, source=target.label, segments=[wav])

    def stop(self, session):
        self.arrets += 1


def etat(journal):
    src = Source()
    cfg = types.SimpleNamespace(raw={"traduction": {"attenuation_db": 0}})
    return types.SimpleNamespace(cfg=cfg, active=lambda: cfg, session=None,
                                 report=journal.append, source=lambda: src), src


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("cle, voix", [("default:mic", False), ("default:output", False),
                                       ("node:42", True), ("appli:teams", True)])
def test_voice_only_on_an_application_stream(runtime, cle, voix):
    journal = []
    st, _ = etat(journal)
    t = traduction.Traducteur(st)
    r = t.start(cle, "en", "fr")
    try:
        assert r == {"ok": True, "voix": voix}
    finally:
        t.stop()


@pytest.mark.parametrize("contenu", ["[]", "null", "[12]", '["x", 0.5]', "{}", "[1, ", '"texte"'])
def test_unreadable_volume_file_does_not_stop_the_daemon(runtime, contenu):
    f = runtime / "geshtu-traduction-baisse.json"
    f.write_text(contenu)
    journal = []
    st, _ = etat(journal)
    traduction.Traducteur(st)                       # the daemon starts
    assert not f.exists()                           # nothing to restore: it goes


def test_valid_volume_file_is_restored(runtime, monkeypatch):
    f = runtime / "geshtu-traduction-baisse.json"
    f.write_text('[42, 0.5, "Firefox"]')
    rendus = []
    monkeypatch.setattr(traduction.Traducteur, "_rendre",
                        lambda self, node, v0, app: rendus.append((node, v0, app)))
    st, _ = etat([])
    traduction.Traducteur(st)
    assert rendus == [(42, 0.5, "Firefox")]


def test_stop_then_start_never_revives_the_previous_listener(runtime, monkeypatch):
    st, _ = etat([])
    t = traduction.Traducteur(st)
    t.start("node:42", "en", "fr")
    premier = t.arret
    t.stop()
    t.start("node:42", "en", "fr")
    try:
        assert premier.is_set()                     # the first run stays stopped
        assert not t.arret.is_set()
        # The first listener comes back from a Whisper call after the restart:
        # its phrase is not shown, not spoken, not translated.
        monkeypatch.setattr(traduction.engines, "transcribe", lambda *a: "hello")
        monkeypatch.setattr(t, "_traduit", lambda *a: "bonjour")
        st.cfg.engine = lambda name: None
        t._phrase(b"\0\0" * 1600, "en", "fr", premier)
        assert t.lignes == [] and t.a_dire.empty()
        t._phrase(b"\0\0" * 1600, "en", "fr", t.arret)      # the current run's does
        assert [x["traduction"] for x in t.lignes] == ["bonjour"]
    finally:
        t.stop()


def test_stop_cuts_the_phrase_being_spoken(runtime):
    st, _ = etat([])
    t = traduction.Traducteur(st)
    t.start("node:42", "en", "fr")

    class PwPlay:
        coupe = False

        def poll(self):
            return None

        def terminate(self):
            self.coupe = True
    t.joue = joue = PwPlay()
    t.stop()
    assert joue.coupe and t.joue is None


def test_no_start_while_the_previous_run_is_stopping(runtime):
    """stop() releases the capture outside its lock (it waits for the
    recorder): a start in that window got its queue poisoned and its capture
    file deleted by the end of the old stop."""
    import threading
    st, src = etat([])
    t = traduction.Traducteur(st)
    dans_stop, relache = threading.Event(), threading.Event()

    def stop_lent(session):
        dans_stop.set()
        relache.wait(5)
    src.stop = stop_lent
    t.start("node:42", "en", "fr")
    arret = threading.Thread(target=t.stop)
    arret.start()
    assert dans_stop.wait(5)
    r = t.start("node:42", "en", "fr")
    assert r["ok"] is False and t.status()["etat"] == "stopping"
    relache.set()
    arret.join(5)
    assert t.status()["etat"] == "idle"
    assert t.start("node:42", "en", "fr")["ok"] is True
    src.stop = lambda session: None
    t.stop()


def test_a_phrase_back_from_whisper_after_the_stop_is_dropped(runtime, monkeypatch):
    st, _ = etat([])
    t = traduction.Traducteur(st)
    t.start("node:42", "en", "fr")
    arret = t.arret

    def whisper(*a):
        arret.set()                                 # the stop lands during the call
        return "hello"
    monkeypatch.setattr(traduction.engines, "transcribe", whisper)
    monkeypatch.setattr(t, "_traduit", lambda *a: "bonjour")
    st.cfg.engine = lambda name: None
    try:
        t._phrase(b"\0\0" * 1600, "en", "fr", arret)
        assert t.lignes == [] and t.a_dire.empty()
    finally:
        t.stop()


@pytest.mark.parametrize("contenu, attendu", [('[42, 0.5, null]', (42, 0.5, "")),
                                              ('[42, 0.5]', (42, 0.5, ""))])
def test_no_application_name_is_empty_not_none(runtime, monkeypatch, contenu, attendu):
    (runtime / "geshtu-traduction-baisse.json").write_text(contenu)
    rendus = []
    monkeypatch.setattr(traduction.Traducteur, "_rendre",
                        lambda self, node, v0, app: rendus.append((node, v0, app)))
    traduction.Traducteur(etat([])[0])
    assert rendus == [attendu]


def test_a_string_is_not_a_volume_record(runtime, monkeypatch):
    f = runtime / "geshtu-traduction-baisse.json"
    f.write_text('"12"')                            # would read as node 1, volume 2.0
    rendus, journal = [], []
    monkeypatch.setattr(traduction.Traducteur, "_rendre",
                        lambda self, node, v0, app: rendus.append((node, v0, app)))
    traduction.Traducteur(etat(journal)[0])
    assert rendus == [] and not f.exists()
    assert any("unreadable" in line for line in journal)     # said, not silent


def test_stop_never_stays_stopping(runtime):
    """Whatever fails after the state became « stopping », it ends « idle »:
    a stuck « stopping » would refuse every start until the daemon restarts."""
    st, _ = etat([])
    t = traduction.Traducteur(st)
    t.start("node:42", "en", "fr")

    class Rebelle:
        def poll(self):
            return None

        def terminate(self):
            raise OSError("no such process")
    t.joue = Rebelle()
    with pytest.raises(OSError):
        t.stop()
    assert t.status()["etat"] == "idle"
