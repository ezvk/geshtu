"""daemon `abandon`: the run stops at its next progress line, sinks do not run."""
import threading

from geshtu import pipeline


class Seance:
    def __init__(self):
        self.sauvegardes = 0

    def save(self):
        self.sauvegardes += 1


def montage(monkeypatch, annule, journal):
    class Tranches:
        def run(self, session, cfg, report):
            for i in range(5):
                report("slice %d" % i)
                if i == 1:
                    annule.set()          # the button, pressed mid-stage

    class Avale:
        """A stage that guards its own model call with `except Exception`."""
        def run(self, session, cfg, report):
            try:
                report("avant")
            except Exception:            # noqa: BLE001
                journal.append("avalé")

    class Sortie:
        def deliver(self, session, cfg, report):
            journal.append("sortie")

    monkeypatch.setattr(pipeline.plugins, "stages",
                        lambda: {"tranches": Tranches, "avale": Avale})
    monkeypatch.setattr(pipeline.plugins, "sinks", lambda: {"note": Sortie})

    class Cfg:
        stages = ["tranches", "avale"]
        sinks = ["note"]
    return Cfg()


def test_abandon_stops_at_next_line_and_skips_sinks(monkeypatch):
    annule, journal = threading.Event(), []
    cfg = montage(monkeypatch, annule, journal)
    s = Seance()
    assert pipeline.process(s, cfg, journal.append, annule=annule) is False
    assert "slice 2" not in journal and "slice 1" in journal
    assert "sortie" not in journal and "avalé" not in journal
    assert journal[-1].startswith("abandoned")
    assert s.sauvegardes >= 1


def test_without_abort_everything_runs(monkeypatch):
    annule, journal = threading.Event(), []
    cfg = montage(monkeypatch, annule, journal)
    # no flag passed: the old call shape, identical behaviour
    assert pipeline.process(Seance(), cfg, journal.append) is True
    assert "slice 4" in journal and "sortie" in journal


def test_abort_caught_by_a_stage_is_not_swallowed(monkeypatch):
    annule, journal = threading.Event(), []
    cfg = montage(monkeypatch, annule, journal)
    cfg.stages = ["avale"]
    annule.set()
    assert pipeline.process(Seance(), cfg, journal.append, annule=annule) is False
    assert "avalé" not in journal


def test_abort_during_the_last_call_still_skips_sinks(monkeypatch):
    """The sinks report nothing before writing: the flag is checked before them."""
    annule, journal = threading.Event(), []
    cfg = montage(monkeypatch, annule, journal)

    class Dernier:
        def run(self, session, cfg, report):
            report("slice 1/1")
            annule.set()                   # pressed while that call ran

    monkeypatch.setattr(pipeline.plugins, "stages", lambda: {"dernier": Dernier})
    cfg.stages = ["dernier"]
    assert pipeline.process(Seance(), cfg, journal.append, annule=annule) is False
    assert "sortie" not in journal


def test_daemon_frees_the_window_at_once():
    from geshtu import daemon
    st = daemon.State.__new__(daemon.State)
    st.lock, st.annule, st.busy = threading.Lock(), threading.Event(), "2026-12-02_20-23"
    st.report = lambda line: None
    assert st.abandon() == {"ok": True, "session": "2026-12-02_20-23"}
    assert st.busy == "" and st.annule.is_set()
    assert st.abandon()["ok"] is False
