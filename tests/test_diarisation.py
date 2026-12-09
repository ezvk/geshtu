"""diarisation: the faster forbidden pairs and the shorter filter bank give
EXACTLY what the old code gave; an empty recording and a silent one."""
import struct
import sys
import types

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("kaldi_native_fbank")

from geshtu import diarisation                      # noqa: E402
from geshtu.builtin import diarise                  # noqa: E402


def anciens_interdits(contexte, pas_trame):
    """The loop before, verbatim."""
    interdits = []
    for i in range(len(contexte)):
        for j in range(i + 1, len(contexte)):
            if contexte[i][0] != contexte[j][0]:
                continue
            ensemble = float((contexte[i][1] & contexte[j][1]).sum()) * pas_trame
            if ensemble >= diarisation.MIN_SIMULT:
                interdits.append((i, j))
    return interdits


def test_forbidden_pairs_identical():
    rnd = np.random.default_rng(3)
    for essai in range(20):
        contexte = []
        for nfen in range(int(rnd.integers(1, 40))):
            for _ in range(int(rnd.integers(0, 4))):        # 0 to 3 excerpts per window
                contexte.append((nfen, rnd.random(589) < rnd.random()))
        pas = 10.0 / 589
        assert diarisation._interdits(contexte, pas) == anciens_interdits(contexte, pas)


def test_forbidden_pairs_refuse_an_unsorted_context():
    """The early stop holds only if excerpts come window by window: out of
    order, a pair was silently missed. Said, rather than wrong."""
    tout = np.ones(589, dtype=bool)
    contexte = [(0, tout), (1, tout), (0, tout)]       # window 0 split by window 1
    with pytest.raises(AssertionError):
        diarisation._interdits(contexte, 10.0 / 589)


class Modele:
    """Stands for the compiled print model: keeps what it was given."""
    def __init__(self):
        self.vus = []

    def output(self, i):
        return "sortie"

    def __call__(self, x):
        self.vus.append(x.copy())
        return {"sortie": np.array([x.reshape(-1)[:256].astype(np.float64) + 1.0])}


@pytest.mark.parametrize("secondes", [1.0, 2.9, 3.0, 3.05, 3.1, 4.5, 10.0, 37.0])
def test_print_identical_with_the_shorter_bank(monkeypatch, secondes):
    rnd = np.random.default_rng(int(secondes * 100))
    audio = (rnd.standard_normal(int(secondes * 16000) + 500) * 0.1).astype(np.float32)
    fin = len(audio) / 16000
    # active stretches, as segmentation gives them: several, with gaps
    intervalles = [(0.0, fin * 0.3), (fin * 0.4, fin * 0.7), (fin * 0.75, fin)]
    nouveau, ancien = Modele(), Modele()
    v1 = diarisation.empreinte(nouveau, audio, intervalles)
    monkeypatch.setattr(diarisation, "LIMITE_EMB", 10 ** 9)     # = no cut: the old code
    v0 = diarisation.empreinte(ancien, audio, intervalles)
    if v0 is None:
        assert v1 is None
        return
    assert np.array_equal(nouveau.vus[0], ancien.vus[0])          # bit for bit
    assert np.array_equal(v1, v0)


def wav_vide(path):
    fmt = struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16)
    corps = b"WAVEfmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", 0)
    path.write_bytes(b"RIFF" + struct.pack("<I", len(corps)) + corps)
    return path


def test_empty_recording_gives_no_turn(tmp_path, monkeypatch):
    class Core:
        available_devices = ["CPU"]

        def read_model(self, chemin):
            return types.SimpleNamespace(reshape=lambda forme: None)

        def compile_model(self, modele, device):
            def jamais(x):
                raise AssertionError("no window to segment")
            return jamais
    monkeypatch.setitem(sys.modules, "openvino", types.SimpleNamespace(Core=Core))
    assert diarisation.analyse(wav_vide(tmp_path / "vide.wav"), str(tmp_path),
                               device="CPU", trace=lambda *a: None) == []


@pytest.mark.parametrize("trouve, sherpa_attendu", [([], False), (None, True)])
def test_silence_is_not_a_failure(tmp_path, monkeypatch, trouve, sherpa_attendu):
    (tmp_path / "segmentation.xml").write_text("")
    monkeypatch.setenv("GESHTU_DIARISATION", str(tmp_path))
    monkeypatch.setattr(diarise.audio, "ensure_mixed", lambda *a: True)
    appels = []
    if trouve is None:
        def echec(*a, **k):
            raise RuntimeError("NPU gone")
        monkeypatch.setattr(diarisation, "analyse", echec)
    else:
        monkeypatch.setattr(diarisation, "analyse", lambda *a, **k: trouve)
    monkeypatch.setattr(diarise.Diarise, "_sherpa", lambda self, *a: appels.append("sherpa") or [])
    session = types.SimpleNamespace(mixed=tmp_path / "m.wav", locuteurs=None, turns=[])
    cfg = types.SimpleNamespace(raw={})
    diarise.Diarise().run(session, cfg, lambda *a: None)
    assert (appels == ["sherpa"]) is sherpa_attendu
    assert session.turns == []


def test_models_missing_still_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("GESHTU_DIARISATION", str(tmp_path))     # no segmentation.xml
    monkeypatch.setattr(diarise.audio, "ensure_mixed", lambda *a: True)
    appels = []
    monkeypatch.setattr(diarise.Diarise, "_sherpa", lambda self, *a: appels.append("sherpa") or [])
    session = types.SimpleNamespace(mixed=tmp_path / "m.wav", locuteurs=None, turns=[])
    diarise.Diarise().run(session, types.SimpleNamespace(raw={}), lambda *a: None)
    assert appels == ["sherpa"]

