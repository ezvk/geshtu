"""The window, without a display: demande() keeps the daemon off the GTK
thread, the « Séances » rows, and the main button's role taken from the daemon."""
import socket
import threading
import time

import pytest

gui = pytest.importorskip("geshtu.gui")

from gi.repository import GLib  # noqa: E402

from geshtu import client, etat  # noqa: E402


@pytest.fixture
def demon(tmp_path, monkeypatch):
    """A fake daemon on the real socket path, answering after `delai` s."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    def lance(reponse: bytes, delai: float = 0.0):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(str(client.socket_path()))
        s.listen(1)

        def boucle():
            conn, _ = s.accept()
            with conn:
                conn.makefile("rb").readline()
                time.sleep(delai)
                try:
                    conn.sendall(reponse)
                except OSError:
                    pass                   # the client gave up (its timeout)
            s.close()
        threading.Thread(target=boucle, daemon=True).start()
    return lance


def attend(suite_recue: list, limite: float = 3.0) -> None:
    """Run the GLib main loop -- the GTK thread's -- until an answer comes."""
    boucle = GLib.MainLoop()
    GLib.timeout_add(int(limite * 1000), boucle.quit)

    def regarde():
        if suite_recue:
            boucle.quit()
            return False
        return True
    GLib.timeout_add(10, regarde)
    boucle.run()


def test_demande_returns_at_once_and_answers_on_the_main_loop(demon):
    demon(b'{"ok": true, "mode": "idle"}\n', delai=0.5)
    recu = []
    t = time.monotonic()
    gui.demande({"cmd": "status"},
                lambda r: recu.append((r, threading.current_thread() is threading.main_thread())))
    assert time.monotonic() - t < 0.2          # the slow daemon did not hold us
    assert recu == []                          # nothing yet: it comes through the loop
    attend(recu)
    assert recu == [({"ok": True, "mode": "idle"}, True)]


def test_demande_to_no_daemon_answers_a_refusal_with_injoignable(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    recu = []
    gui.demande({"cmd": "status"}, recu.append, timeout=1)
    attend(recu)
    assert recu[0]["ok"] is False and "injoignable" in recu[0]


def test_demande_to_a_stuck_daemon_is_bounded(demon):
    demon(b'{"ok": true}\n', delai=2)
    recu = []
    gui.demande({"cmd": "start"}, recu.append, timeout=0.3)
    attend(recu, limite=1.5)
    assert recu and recu[0]["ok"] is False and "pas de réponse" in recu[0]["error"]


@pytest.mark.parametrize("mode", etat.MODES)
def test_the_button_does_what_the_daemon_says(mode):
    action = etat.ACTIONS[mode]
    m, a, libelle, _icone, _classe = gui.bouton({"mode": mode, "action": action})
    assert (m, a, libelle) == (mode, action, etat.BOUTONS[action])


def test_the_button_never_recomputes_a_mode_the_daemon_named():
    # A recording while the previous one is processed: the daemon says
    # `recording`, and the button must stop it -- not wait.
    _, action, libelle, _, classe = gui.bouton(
        {"mode": "recording", "recording": "s2", "processing": "s1"})
    assert action == "stop" and libelle == "Arrêter et transcrire"
    assert classe == "destructive-action"
    # An older daemon without `mode`: the same function as etat.depuis().
    assert gui.bouton({"dictating": True})[:2] == etat.depuis({"dictating": True})


def test_session_rows():
    titre, sous = gui.ligne_seance({"id": "2026-12-04_14-30", "title": "Conf. IA",
                                    "segments": 812, "chapters": 7,
                                    "notes": ["/n/a-resume.md"], "incomplet": False})
    assert titre == "Conf. IA" and sous == "04/12/2026 14:30 · 7 chapitres"
    titre, sous = gui.ligne_seance({"id": "2026-12-09_16-15_2", "title": "", "segments": 55,
                                    "chapters": 0, "notes": [], "incomplet": True})
    assert titre == "Séance du 09/12/2026 16:15"
    assert sous == ("09/12/2026 16:15 · transcrite, sans résumé · dernier passage "
                    "incomplet · pas de note")
    # An older daemon: no notes, no incomplet.
    assert gui.ligne_seance({"id": "x", "segments": 0, "chapters": 0}) == (
        "x", "x · pas de transcription · pas de note")


def test_sessions_newest_first():
    ids = ["2026-12-08_10-00", "2026-12-09_09-00", "2026-12-08_10-00_2"]
    assert [s["id"] for s in gui.seances_recentes([{"id": i} for i in ids])] == [
        "2026-12-09_09-00", "2026-12-08_10-00_2", "2026-12-08_10-00"]


def test_the_note_opened_is_the_summary_if_it_is_on_disk(tmp_path):
    resume, transcription = tmp_path / "a-resume.md", tmp_path / "a-transcription.md"
    transcription.write_text("t")
    notes = [str(transcription), str(resume)]
    assert gui.note_a_ouvrir(notes) == str(transcription)     # summary not written
    resume.write_text("r")
    assert gui.note_a_ouvrir(notes) == str(resume)
    assert gui.note_a_ouvrir([str(tmp_path / "effacee-resume.md")]) is None


def test_names_and_sources_as_shown():
    assert gui.noms_depuis("1=Régis, speaker 2 = Jocelyn, x, 3=") == {
        "Speaker 1": "Régis", "Speaker 2": "Jocelyn"}
    assert gui.textes_sources([
        {"key": "app:t", "label": "Teams", "kind": "app", "detail": "", "absent": True},
        {"key": "app:f", "label": "Firefox", "kind": "app", "detail": ""},
    ]) == ["Teams — absente, attend qu'elle rejoue", "Firefox — Firefox"]


def test_one_table_of_languages():
    for codes in (gui.ENTREES, gui.CIBLES, gui.RESUMES):
        assert all(c in gui.LANGUES for c in codes)
