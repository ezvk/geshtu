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
    return types.SimpleNamespace(cfg=cfg, session=None, report=journal.append,
                                 source=lambda: src), src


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
