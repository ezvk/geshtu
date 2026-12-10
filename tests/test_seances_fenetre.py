"""What the window's « Séances » tab needs from the daemon: the notes of each
session, whether its last run finished, and names given to ANY session."""
import json

from test_abandon_en_vol import SID, ecris_seance, etat

from geshtu import models

AUTRE = "2026-12-01_09-00"


def test_sessions_carry_their_notes_and_say_an_unfinished_run(tmp_path):
    st = etat(tmp_path)
    (tmp_path / SID).mkdir()
    (tmp_path / SID / "session.json").write_text(json.dumps(
        {"id": SID, "title": "Budget", "notes": ["/n/2026-12-08-budget-resume.md"]}))
    ecris_seance(tmp_path, AUTRE, "x")
    st.incomplets.add(AUTRE)
    par_id = {s["id"]: s for s in st.sessions()}
    assert par_id[SID]["notes"] == ["/n/2026-12-08-budget-resume.md"]
    assert par_id[SID]["incomplet"] is False
    assert par_id[AUTRE]["notes"] == [] and par_id[AUTRE]["incomplet"] is True


def test_names_given_to_an_older_session_land_on_it(tmp_path):
    st = etat(tmp_path)
    st.busy = st.travail = ""
    ecris_seance(tmp_path, AUTRE, "ancienne")
    st.derniere = ecris_seance(tmp_path, SID, "dernière")
    r = st.noms({"Speaker 1": "Régis"}, AUTRE)
    assert r["ok"] is True and r["session"] == AUTRE
    seance, etapes = st.jobs.get_nowait()
    assert (seance.id, etapes) == (AUTRE, [])
    assert models.Session.load(tmp_path / AUTRE).noms == {"Speaker 1": "Régis"}
    assert models.Session.load(tmp_path / SID).noms == {}


def test_names_for_an_unknown_session_are_refused(tmp_path):
    st = etat(tmp_path)
    st.busy = st.travail = ""
    assert st.noms({"Speaker 1": "Régis"}, "2026-01-01_00-00")["ok"] is False
    assert st.jobs.empty()


def test_names_for_an_older_session_wait_for_its_run(tmp_path):
    st = etat(tmp_path)
    st.busy = st.travail = AUTRE              # being reprocessed
    ecris_seance(tmp_path, AUTRE, "x")
    assert st.noms({"Speaker 1": "Régis"}, AUTRE)["ok"] is False


def test_names_for_the_recording_in_progress_stay_live(tmp_path):
    st = etat(tmp_path)
    nommes = []
    st.session = models.Session(id=SID, root=tmp_path / SID, language="fr", started=0.0)
    st.direct = type("D", (), {"nommer": lambda self, n: nommes.append(n)})()
    r = st.noms({"Speaker 1": "Régis"}, SID)
    assert r["direct"] is True and nommes == [{"Speaker 1": "Régis"}]
