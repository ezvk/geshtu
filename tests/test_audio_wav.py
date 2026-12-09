"""audio.debut_data / is_silent and direct._data: the header is walked, the
samples read in blocks, and the verdict is the one the old code gave."""
import array
import pathlib
import random
import struct

import pytest

from geshtu import audio, direct


def wav(path, samples, liste=b""):
    """A 16 kHz mono WAV; `liste`: a LIST chunk written before the samples."""
    fmt = struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16)
    pcm = array.array("h", samples).tobytes()
    corps = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
    if liste:
        corps += b"LIST" + struct.pack("<I", len(liste)) + liste + b"\0" * (len(liste) & 1)
    corps += b"data" + struct.pack("<I", len(pcm)) + pcm
    path.write_bytes(b"RIFF" + struct.pack("<I", len(corps)) + corps)
    return path


def ancien_is_silent(path, rms_threshold=120.0):
    """The code before blocks, verbatim: the reference for the verdict."""
    blob = path.read_bytes()
    at = blob.find(b"data")
    body = blob[at + 8:] if at >= 0 else blob[44:]
    if len(body) < 2:
        return True
    pcm = array.array("h")
    pcm.frombytes(body[:len(body) - (len(body) % 2)])
    if not pcm:
        return True
    rms = (sum(float(v) * v for v in pcm) / len(pcm)) ** 0.5
    return rms < rms_threshold


def cas(tmp_path):
    rnd = random.Random(7)
    yield wav(tmp_path / "vide.wav", [])
    yield wav(tmp_path / "zeros.wav", [0] * 16000)
    yield wav(tmp_path / "parole.wav", [rnd.randint(-9000, 9000) for _ in range(48000)])
    for a in (119, 120, 121):                       # right at the threshold
        yield wav(tmp_path / ("constant-%d.wav" % a), [a, -a] * 8000)
    # silence for a long while, then one loud second: decided late, not early
    yield wav(tmp_path / "tardif.wav", [0] * 160000 + [rnd.randint(-3000, 3000) for _ in range(16000)])
    # quiet noise just under, then just over the threshold
    yield wav(tmp_path / "bruit-bas.wav", [rnd.randint(-200, 200) for _ in range(32000)])
    yield wav(tmp_path / "bruit-haut.wav", [rnd.randint(-215, 215) for _ in range(32000)])
    (tmp_path / "court.wav").write_bytes(b"RIFF")
    yield tmp_path / "court.wav"


def test_same_verdict_as_before(tmp_path):
    vus = set()
    for f in cas(tmp_path):
        for seuil in (120.0, 350.0):
            # small blocks too, so a decision can fall on a block boundary
            for bloc in (1 << 20, 4096, 2):
                assert audio.is_silent(f, seuil, bloc) == ancien_is_silent(f, seuil), (f.name, seuil, bloc)
        vus.add(audio.is_silent(f))
    assert vus == {True, False}                      # both verdicts were exercised


def test_missing_file_is_silent(tmp_path):
    assert audio.is_silent(tmp_path / "absent.wav") is True


def test_speech_is_decided_on_the_first_block(tmp_path, monkeypatch):
    f = wav(tmp_path / "long.wav", [5000, -5000] * 400000)     # 1.6 MB of loud audio
    lus = []
    vrai = pathlib.Path.open

    def compte(self, *a, **k):
        fh = vrai(self, *a, **k)
        lire = fh.read

        def read(n=-1):
            b = lire(n)
            lus.append(len(b))
            return b
        fh.read = read
        return fh
    monkeypatch.setattr(pathlib.Path, "open", compte)
    assert audio.is_silent(f, bloc=1 << 16) is False
    assert sum(lus) < 1 << 17                        # not the 1.6 MB


def test_data_inside_a_list_chunk_is_not_the_samples(tmp_path):
    # The bytes « data » in a LIST chunk, then loud bytes, then true silence.
    # Searching found the LIST and counted its bytes as audio: not silent.
    f = wav(tmp_path / "liste.wav", [0] * 16000, liste=b"INFOISFT" + b"xxdata" + b"\x7f" * 200)
    assert ancien_is_silent(f) is False              # the witness: the old reading was wrong
    assert audio.is_silent(f) is True
    with f.open("rb") as fh:
        debut = audio.debut_data(fh)
    assert f.read_bytes()[debut - 8:debut - 4] == b"data"
    assert f.read_bytes()[debut:] == b"\0" * 32000


def test_header_being_written(tmp_path):
    f = tmp_path / "debut.wav"
    f.write_bytes(b"")
    with f.open("rb") as fh:
        assert audio.debut_data(fh) is None          # ecoute() keeps waiting
    f.write_bytes(b"RIFF\0\0\0\0WAVEfmt ")
    with f.open("rb") as fh:
        assert audio.debut_data(fh) is None
    wav(f, [1, 2, 3])
    with f.open("rb") as fh:
        assert audio.debut_data(fh) == 44


def test_direct_data_reads_the_header_only(tmp_path, monkeypatch):
    f = wav(tmp_path / "capture.wav", [3] * 1000, liste=b"INFOdata" + b"\x7f" * 10)
    with f.open("rb") as fh:
        attendu = audio.debut_data(fh)

    def interdit(self):
        raise AssertionError("the whole capture was read")
    monkeypatch.setattr(pathlib.Path, "read_bytes", interdit)
    debut, n = direct._data(f)
    assert (debut, n) == (attendu, 2000)
    with f.open("ab") as fh:                         # still growing, an odd byte
        fh.write(b"\1\0\1")
    assert direct._data(f) == (attendu, 2002)
    assert direct._duree(f) == pytest.approx(2002 / 2 / 16000)


def test_a_header_still_being_written_has_no_data_yet(tmp_path):
    """The chunks written so far end exactly at the end of the file, one of
    them a LIST holding « data »: the samples have not begun -- None, not the
    offset of that word."""
    fmt = struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16)
    liste = b"INFOICMT\x0c\x00\x00\x00data is here"
    corps = (b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt
             + b"LIST" + struct.pack("<I", len(liste)) + liste)
    f = tmp_path / "partiel.wav"
    f.write_bytes(b"RIFF" + struct.pack("<I", 0) + corps)
    with f.open("rb") as fh:
        assert audio.debut_data(fh) is None
    f.write_bytes(b"RIFF" + struct.pack("<I", 0) + corps + b"da")   # next id half written
    with f.open("rb") as fh:
        assert audio.debut_data(fh) is None


def test_a_size_past_the_end_still_falls_back_to_the_search(tmp_path):
    fmt = struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16)
    corps = (b"WAVE" + b"fmt " + struct.pack("<I", 9999) + fmt
             + b"data" + struct.pack("<I", 4) + b"\0\0\0\0")
    f = tmp_path / "abime.wav"
    f.write_bytes(b"RIFF" + struct.pack("<I", 0) + corps)
    with f.open("rb") as fh:
        assert audio.debut_data(fh) == 44
