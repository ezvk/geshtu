"""Small failures found by the 2026-12-08 review: each one a crash or a lie."""
import io
import json
import pathlib
import subprocess
import threading
import tomllib
import types

import pytest

from geshtu import commandes, config, daemon, engines, plugins


def repond(monkeypatch, contenu):
    rep = {"choices": [{"message": {"content": contenu}, "finish_reason": "stop"}]}
    monkeypatch.setattr(engines.urllib.request, "urlopen",
                        lambda *a, **k: io.BytesIO(json.dumps(rep).encode()))
    return config.Engine(name="llm", endpoint="http://h:1/v1/chat/completions", model="m")


def test_chat_null_content_is_a_named_error(monkeypatch):
    with pytest.raises(RuntimeError, match="no text in the answer"):
        engines.chat(repond(monkeypatch, None), "q")


def test_chat_empty_content_is_still_empty_text(monkeypatch):
    assert engines.chat(repond(monkeypatch, "  "), "q") == ""


def test_nombre_takes_the_longest_word():
    table = {"chiffres": {"vingt": 20, "dix": 10, "vingt-deux": 22, "dix-sept": 17}}
    assert commandes.nombre("bureau vingt-deux", table) == "22"
    assert commandes.nombre("bureau dix-sept", table) == "17"
    assert commandes.nombre("bureau dix", table) == "10"


def test_correspond_on_an_empty_table(tmp_path, monkeypatch):
    # A real table file and a working embedder: only the empty table can fail.
    table = {"commandes": []}
    chemin = tmp_path / "commandes.json"
    chemin.write_text(json.dumps(table))
    monkeypatch.setattr(commandes, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(commandes, "ETAT_DUR", tmp_path / "etat")
    monkeypatch.setattr(commandes.engines, "embed", lambda e, phrases: [[1.0] for _ in phrases])
    eng = config.Engine(name="embed", endpoint="http://h:1/v3/embeddings", model="m")
    r = commandes.correspond("plein écran", table, chemin, eng)
    assert r["retenu"] is False


def test_execute_timeout_is_a_failure_not_an_exception(monkeypatch):
    def lent(*a, **k):
        raise subprocess.TimeoutExpired("sh", 20)
    monkeypatch.setattr(commandes.subprocess, "run", lent)
    ok, detail = commandes.execute("sleep 99")
    assert ok is False and "20 s" in detail


def test_charge_table_follows_xdg_config_home(tmp_path, monkeypatch):
    (tmp_path / "geshtu").mkdir()
    (tmp_path / "geshtu" / "commandes.json").write_text('{"commandes": []}')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    table, chemin = commandes.charge_table()
    assert chemin == tmp_path / "geshtu" / "commandes.json"


def test_builtins_match_the_entry_points():
    projet = tomllib.loads((pathlib.Path(__file__).parent.parent / "pyproject.toml").read_text())
    for groupe, points in projet["project"]["entry-points"].items():
        if groupe in plugins.BUILTIN:
            attendus = {nom: tuple(v.split(":")) for nom, v in points.items()}
            assert plugins.BUILTIN[groupe] == attendus, groupe


def test_a_truncated_session_does_not_hide_the_others(tmp_path):
    for nom, contenu in (("2026-12-01_10-00", '{"id": "2026-12-01_10-00", "segments": [1]}'),
                         ("2026-12-02_10-00", '{"id": "2026-'),
                         ("2026-12-03_10-00", '["not", "an", "object"]')):
        (tmp_path / nom).mkdir()
        (tmp_path / nom / "session.json").write_text(contenu)
    st = daemon.State.__new__(daemon.State)
    st.cfg = types.SimpleNamespace(sessions=tmp_path)
    st.lock, st.incomplets = threading.RLock(), set()
    assert [s["id"] for s in st.sessions()] == ["2026-12-01_10-00"]
    assert st._derniere_transcrite() == tmp_path / "2026-12-01_10-00"


def test_dictation_starting_with_a_dash_and_missing_wtype(tmp_path, monkeypatch):
    st = daemon.State.__new__(daemon.State)
    st.lock = threading.RLock()
    st.dictee_session = types.SimpleNamespace(tracks=[])
    st.source_for = lambda s: types.SimpleNamespace(stop=lambda s: None)
    st._transcris_court = lambda s: "-- tiret en tête"
    st.report = lambda line: None
    monkeypatch.setattr(commandes, "presse_papier", lambda t: None)
    monkeypatch.setattr(commandes, "dire", lambda *a: None)
    vus = []

    def run(argv, **k):
        vus.append(argv)
        raise FileNotFoundError("wtype")
    monkeypatch.setattr(daemon.subprocess, "run", run)
    r = st.dictee()
    assert r["typed"] is False
    assert vus == [["wtype", "--", "-- tiret en tête"]]
