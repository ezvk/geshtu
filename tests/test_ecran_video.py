"""ecran.dans_video: a chatty or failing ffmpeg never hangs the pipeline."""
import os
import stat
import subprocess
import threading

import pytest

from geshtu import ecran

FAUX = """#!/bin/sh
# A damaged file: lots of decoding errors on stderr, a few frames, then failure.
head -c %d /dev/zero
i=0
while [ $i -lt 4000 ]; do
  echo "[h264 @ 0x0] error while decoding MB 12 34, bytestream -5" >&2
  i=$((i+1))
done
exit 1
"""


@pytest.fixture
def ffmpeg(tmp_path, monkeypatch):
    f = tmp_path / "ffmpeg"
    f.write_text(FAUX % (160 * 90 * 3))
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", "%s:%s" % (tmp_path, os.environ["PATH"]))


def test_a_chatty_failing_ffmpeg_raises_instead_of_hanging(ffmpeg, tmp_path):
    # Bounded by a thread rather than pytest-timeout, which the project does
    # not depend on: without it the old code would hang the suite for good.
    sortie = {}

    def lance():
        try:
            ecran.dans_video(tmp_path / "abime.mp4", tmp_path / "ecrans",
                             ecran.Reglages(), report=lambda *_: None)
        except Exception as exc:                         # noqa: BLE001
            sortie["exc"] = exc
    fil = threading.Thread(target=lance, daemon=True)
    fil.start()
    fil.join(10)
    assert not fil.is_alive(), "dans_video hangs on a chatty ffmpeg"
    assert isinstance(sortie.get("exc"), subprocess.CalledProcessError)
    assert b"error while decoding" in sortie["exc"].stderr
