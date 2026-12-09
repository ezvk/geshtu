"""client.call(): a daemon that does not answer is an error, never `{}` (= « idle »)."""
import socket
import subprocess
import sys
import threading
import time

import pytest

from geshtu import cli
from geshtu import client


@pytest.fixture
def demon(tmp_path, monkeypatch):
    """A fake daemon on the real socket path; `comportement(conn)` answers."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    serveurs = []

    def lance(comportement):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(str(client.socket_path()))
        s.listen(1)
        serveurs.append(s)

        def boucle():
            conn, _ = s.accept()
            with conn:
                conn.makefile("rb").readline()
                comportement(conn)
        threading.Thread(target=boucle, daemon=True).start()
    yield lance
    for s in serveurs:
        s.close()


def test_answer(demon):
    demon(lambda c: c.sendall(b'{"ok": true, "mode": "idle"}\n'))
    assert cli.call({"cmd": "status"}) == {"ok": True, "mode": "idle"}


def test_no_answer_is_not_idle(demon):
    # The daemon closes without a word: this used to be {} -> « idle ».
    demon(lambda c: None)
    with pytest.raises(client.DemonInjoignable):
        cli.call({"cmd": "status"})


def test_half_an_answer(demon):
    demon(lambda c: c.sendall(b'{"ok": tr'))
    with pytest.raises(client.DemonInjoignable):
        cli.call({"cmd": "status"})


def test_a_stuck_daemon_times_out(demon):
    demon(lambda c: time.sleep(3))
    t = time.monotonic()
    with pytest.raises(client.DemonSansReponse):
        client.call({"cmd": "status"}, timeout=0.3)
    assert time.monotonic() - t < 2


def test_no_daemon(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    with pytest.raises(client.DemonInjoignable) as exc:
        client.call({"cmd": "status"})
    # Refused at once: not to be read as « maybe still running ».
    assert not isinstance(exc.value, client.DemonSansReponse)
    # The CLI says so on stderr and exits non-zero; no SystemExit from deep inside.
    assert cli.main(["status"]) == 2
    assert "geshtu daemon" in capsys.readouterr().err


def test_a_garbled_answer_is_an_exit_not_a_traceback(demon, capsys):
    demon(lambda c: c.sendall(b"pas du json\n"))
    assert cli.main(["status"]) == 2
    assert "geshtu daemon" in capsys.readouterr().err


def test_clients_do_not_load_the_daemon():
    code = ("import sys, geshtu.cli, geshtu.client; "
            "sys.exit(1 if 'geshtu.daemon' in sys.modules else 0)")
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0



@pytest.mark.parametrize("avant, recu, nouveau", [
    ([], ["a", "b"], ["a", "b"]),
    (["a", "b"], ["a", "b"], []),
    (["a", "b"], ["b", "c"], ["c"]),
    (["a", "b"], ["b", "b"], ["b"]),          # a line repeated is shown again
    (["x", "b", "b"], ["b", "b", "b"], ["b"]),
    (["a"], ["z"], ["z"]),                    # no overlap: all of it is new
])
def test_nouvelles_lignes(avant, recu, nouveau):
    assert client.nouvelles_lignes(avant, recu) == nouveau


def test_a_garbled_answer_is_unreachable_not_a_valueerror(demon):
    demon(lambda c: c.sendall(b"\xff\xfe pas du json\n"))
    with pytest.raises(client.DemonInjoignable):
        client.call({"cmd": "status"})


def test_a_local_valueerror_is_not_blamed_on_the_daemon(monkeypatch):
    def casse(msg, *a, **k):
        raise ValueError("a bug of ours")
    monkeypatch.setattr(cli, "call", casse)
    with pytest.raises(ValueError):
        cli.main(["status"])
