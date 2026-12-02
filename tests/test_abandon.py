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
