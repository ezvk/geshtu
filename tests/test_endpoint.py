"""Pointing an engine at another server (window « adresse », daemon set-endpoint)."""
import pathlib
import threading

from geshtu import config, daemon, engines

OVMS_LLM = "http://127.0.0.1:18194/v3/chat/completions"


def test_typed_v1_is_kept():
    assert engines.endpoint_for("http://utu:8080/v1", OVMS_LLM) == \
        "http://utu:8080/v1/chat/completions"
    assert engines.endpoint_for("utu:8080/v1/", OVMS_LLM) == \
        "http://utu:8080/v1/chat/completions"


def test_bare_host_gets_configured_route():
    assert engines.endpoint_for("localhost:1337", "http://h:1/v1/embeddings") == \
        "http://localhost:1337/v1/embeddings"
    assert engines.endpoint_for("localhost:1337", OVMS_LLM) == \
        "http://localhost:1337/v3/chat/completions"


def test_full_route_and_empty_unchanged():
    assert engines.endpoint_for("http://h:2/v1/chat/completions", OVMS_LLM) == \
        "http://h:2/v1/chat/completions"
    assert engines.endpoint_for("  ", OVMS_LLM) == OVMS_LLM


def gere(sessions="/nonexistent"):
    eng = config.Engine(name="llm", endpoint=OVMS_LLM, model="gemma4", serveur="stable",
                        modele="/m/gemma")
    return config.Config(sessions=pathlib.Path(sessions), rate=16000, channels=1,
                         engines={"llm": eng}, stages=[], sinks=[], raw={})


def test_managed_engine_sent_elsewhere_takes_the_chosen_model():
    cfg = gere().with_models({"llm": "jan-gguf"}, {"llm": "http://h:1/v1/chat/completions"})
    eng = cfg.engines["llm"]
    assert (eng.model, eng.serveur, eng.endpoint) == \
        ("jan-gguf", "", "http://h:1/v1/chat/completions")


def test_managed_engine_in_place_keeps_its_name():
    assert gere().with_models({"llm": "autre"}).engines["llm"].model == "gemma4"


def etat(tmp_path):
    st = daemon.State.__new__(daemon.State)
    st.cfg = gere(tmp_path)
    st.models, st.endpoints, st.prefs = {}, {}, {}
    st.report = lambda line: None
    st.lock = threading.RLock()
    return st


def test_bare_host_of_a_non_ovms_server_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "available",
                        lambda e: [{"name": "jan-gguf", "state": "listed"}])
    r = etat(tmp_path).set_endpoint("llm", "localhost:1337")
    assert r["ok"] is False and "/v1" in r["error"]


def test_v1_server_is_kept_with_its_model(tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "available",
                        lambda e: [{"name": "jan-gguf", "state": "listed"}])
    st = etat(tmp_path)
    r = st.set_endpoint("llm", "localhost:1337/v1")
    assert r == {"ok": True, "engine": "llm",
                 "endpoint": "http://localhost:1337/v1/chat/completions", "model": "jan-gguf"}
    assert st.active().engines["llm"].model == "jan-gguf"



def test_back_to_a_sleeping_managed_engine(tmp_path, monkeypatch):
    def available(e):
        if not e.serveur:                       # probed over HTTP: OVMS is stopped
            raise RuntimeError("http://127.0.0.1:18194 unreachable")
        return [{"name": e.model, "state": "on demand (geshtu, %s)" % e.serveur}]
    monkeypatch.setattr(engines, "available", available)
    st = etat(tmp_path)
    st.endpoints["llm"] = "http://localhost:1337/v1/chat/completions"
    r = st.set_endpoint("llm", "")
    assert r["ok"] is True and r["endpoint"] == OVMS_LLM
    assert st.endpoints == {} and st.active().engines["llm"].serveur == "stable"
