"""Talking to the daemon: the socket, one request, one answer. Standard library only.

⚠️ THE WINDOW AND THE TRAY IMPORT THIS, NOT THE DAEMON. They used to get
`call()` from cli.py, which imported daemon.py whole for its socket path: every
click on the icon and every keyboard shortcut loaded the daemon's code.

⚠️ A DAEMON THAT DOES NOT ANSWER IS AN ERROR, NEVER AN EMPTY ANSWER. The
previous `call()` returned `{}` when the daemon closed the socket without a
reply, and `etat.depuis({})` reads « idle »: a dead daemon looked like one at
rest. It also raised SystemExit when there was no daemon, which in the
window's polling thread killed that thread silently and froze the window on
its last state -- the failure the window's docstring warns about.
"""
from __future__ import annotations

import json
import os
import pathlib
import socket


class DemonInjoignable(OSError):
    """No daemon, a daemon that does not answer in time, or half an answer."""


class DemonSansReponse(DemonInjoignable):
    """Connected, but no answer within the caller's timeout: the request may
    still be running on the daemon's side (a model server starting)."""


def socket_path() -> pathlib.Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return pathlib.Path(base) / "geshtu.sock"


def call(msg: dict, timeout: float | None = None) -> dict:
    """One request. `timeout` is the caller's: None for the CLI, whose
    `dictee` or `lire` may wait minutes for a model server to start; a few
    seconds for a window or an icon polling `status`."""
    path = socket_path()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(path))
            s.sendall((json.dumps(msg) + "\n").encode())
            ligne = s.makefile("rb").readline()
    except TimeoutError as exc:
        raise DemonSansReponse("no answer from %s within %s s" % (path, timeout)) from exc
    except OSError as exc:
        raise DemonInjoignable("%s: %s" % (path, exc)) from exc
    if not ligne.endswith(b"\n"):
        raise DemonInjoignable("incomplete answer from %s" % path)
    try:
        return json.loads(ligne)
    except ValueError as exc:      # JSONDecodeError and UnicodeDecodeError are ones
        raise DemonInjoignable("unreadable answer from %s: %s" % (path, exc)) from exc


def hms(seconds: float) -> str:
    s = int(seconds)
    return "%02d:%02d:%02d" % (s // 3600, (s % 3600) // 60, s % 60)



def nouvelles_lignes(anciennes: list[str], recues: list[str]) -> list[str]:
    """The lines of `recues` (the daemon's last N log lines) not yet shown,
    given the previous answer `anciennes`: what follows their longest overlap.

    ⚠️ NOT « is this line already somewhere in the window's text ». That test
    dropped a line repeated, a line contained in a longer one, or one the
    window had written itself, and re-read the whole log every second.
    """
    for k in range(min(len(anciennes), len(recues)), 0, -1):
        if anciennes[-k:] == recues[:k]:
            return recues[k:]
    return list(recues)
