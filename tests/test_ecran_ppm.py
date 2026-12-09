"""ecran `_vignette`: a truncated or malformed grim PPM is an error, never a hang."""
import subprocess
import types

import pytest

from geshtu import ecran


def vignette(monkeypatch, data):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(
        returncode=0, stdout=data, stderr=b""))
    return ecran._vignette(["grim"])


def test_valid_picture(monkeypatch):
    # 2x1: pure red, pure white -> grey 76, 255
    gris, w, h = vignette(monkeypatch, b"P6\n# grim\n2 1\n255\n" + bytes([255, 0, 0, 255, 255, 255]))
    assert (w, h) == (2, 1)
    assert gris == bytes([76, 255])


@pytest.mark.parametrize("data", [
    b"P6",                      # nothing after the magic
    b"P6 10",                   # header cut in the middle of a number
    b"P6 10 10",                # header cut before maxval
    b"P6\n# comment",           # comment without its newline
    b"P6 x 10 255\n",           # not a number
    b"P6 2 1 255\n" + bytes(5),  # pixels cut short
])
def test_truncated_picture_raises(monkeypatch, data):
    with pytest.raises(RuntimeError):
        vignette(monkeypatch, data)
