"""tray.Item: a click always gets its D-Bus answer; signals only on change."""
import pytest

tray = pytest.importorskip("geshtu.tray")


class Invocation:
    def __init__(self):
        self.repondu = False

    def return_value(self, _v):
        self.repondu = True


def item():
    it = tray.Item.__new__(tray.Item)
    it.listening, it.status, it.summary, it.action = False, "Active", "idle", "start"
    it.en_vol = False
    it.signaux = []
    it.emit = lambda signal, args=None: it.signaux.append(signal)
    return it


def test_a_failing_click_is_still_answered(monkeypatch):
    it = item()

    def casse():
        raise OSError("no daemon")
    it.toggle = casse
    inv = Invocation()
    it.on_call(None, None, None, None, "SecondaryActivate", None, inv)
    assert inv.repondu


def test_a_missing_window_command_is_still_answered(monkeypatch):
    def absent(*a, **k):
        raise FileNotFoundError("geshtu-gui")
    monkeypatch.setattr(tray.subprocess, "Popen", absent)
    inv = Invocation()
    item().on_call(None, None, None, None, "Activate", None, inv)
    assert inv.repondu


def test_tooltip_only_when_it_changes():
    it = item()
    it.apply({"mode": "idle"})
    it.apply({"mode": "idle"})
    assert it.signaux.count("NewToolTip") == 0
    it.apply({"mode": "processing", "processing": "s1"})
    assert it.signaux.count("NewToolTip") == 1


def test_unreachable_daemon_is_said():
    it = item()
    it.apply({"injoignable": "x"})
    assert it.summary == "démon injoignable" and it.action == "wait"
