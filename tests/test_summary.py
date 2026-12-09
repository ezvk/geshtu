"""summary: the names given to the speakers, every screen in some chapter,
a title not repeated in the body."""
import pathlib
import types

from geshtu import models
from geshtu.builtin import summary


def seance():
    s = models.Session(id="s", root=pathlib.Path("/nonexistent"), language="fr")
    mots = " ".join(["parole"] * 45)
    s.segments = [models.Segment(start=10.0, end=50.0, text=mots, speaker="Speaker 1"),
                  models.Segment(start=60.0, end=100.0, text=mots, speaker="Speaker 2"),
                  models.Segment(start=120.0, end=160.0, text=mots, speaker="Speaker 1")]
    s.chapters = [models.Chapter(10.0, 100.0, ""), models.Chapter(120.0, 160.0, "")]
    s.noms = {"Speaker 1": "Régis", "Speaker 2": "Jocelyn"}
    img = pathlib.Path("/nonexistent/e.jpg")
    s.ecrans = [models.Ecran(2.0, img, "AVANT LA PREMIERE PAROLE"),
                models.Ecran(55.0, img, "PENDANT LE CHAPITRE 1"),
                models.Ecran(110.0, img, "ENTRE LES DEUX CHAPITRES"),
                models.Ecran(300.0, img, "APRES LA DERNIERE PAROLE")]
    return s


def lance(monkeypatch, s):
    invites = []

    def demande(engine, prompt, system, budget=1400):
        invites.append(prompt)
        return "TITRE : Chapitre %d\n\nCorps." % len(invites), False
    monkeypatch.setattr(summary, "_demande", demande)
    summary.Summarise().run(s, types.SimpleNamespace(engine=lambda n: n), lambda *a: None)
    return invites


def test_the_names_go_in_the_prompt(monkeypatch):
    invites = lance(monkeypatch, seance())
    assert "Régis: parole" in invites[0] and "Jocelyn: parole" in invites[0]
    assert "Speaker 1:" not in invites[0]


def test_every_screen_reaches_a_chapter(monkeypatch):
    invites = lance(monkeypatch, seance())
    premier, second = invites[0], invites[1]
    assert "AVANT LA PREMIERE PAROLE" in premier and "PENDANT LE CHAPITRE 1" in premier
    assert "ENTRE LES DEUX CHAPITRES" in premier       # the chapter begun when it was shown
    assert "APRES LA DERNIERE PAROLE" in second
    assert premier.index("AVANT") < premier.index("Régis")      # still in time order


def test_title_not_repeated_in_the_body():
    assert summary._title_and_body("\n\nRéunion budget\nOn a parlé du budget.") == (
        "Réunion budget", "On a parlé du budget.")
    assert summary._title_and_body("TITRE : Budget\nCorps") == ("Budget", "Corps")
    assert summary._title_and_body("") == ("", "")
