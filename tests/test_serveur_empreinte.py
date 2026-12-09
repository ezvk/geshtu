"""A managed model's directory is rebuilt when what it is built from changes."""
import dataclasses
import os

import pytest

from geshtu import config, serveur
import test_serveur

monde = test_serveur.monde          # the fixture: a fake OVMS and its store


def test_changed_template_content_rebuilds(monde, tmp_path):
    cfg, _ = monde
    gabarit = tmp_path / "gabarit.jinja"
    gabarit.write_text("version 1")
    eng = dataclasses.replace(cfg.engine("llm"), fichiers={"chat_template.jinja": str(gabarit)})
    s = serveur.GESTION.tous["essai"]
    copie = s.servable(eng) / "chat_template.jinja"
    assert copie.read_text() == "version 1"
    gabarit.write_text("version 2")
    assert (s.servable(eng) / "chat_template.jinja").read_text() == "version 2"


def test_new_ovms_behind_the_same_path_rebuilds(monde, tmp_path):
    cfg, _ = monde
    s = serveur.GESTION.tous["essai"]
    lien = tmp_path / "current-system-ovms"
    os.symlink(s.ovms, lien)
    s.ovms = str(lien)
    marque = s.servable(cfg.engine("llm")) / ".geshtu"
    avant = marque.read_text()
    autre = tmp_path / "ovms-neuf"
    autre.write_text(open(os.readlink(lien)).read())
    autre.chmod(0o755)
    os.unlink(lien)
    os.symlink(autre, lien)                       # nixos-rebuild: same path, new binary
    assert (s.servable(cfg.engine("llm")) / ".geshtu").read_text() != avant


def test_same_model_two_settings_is_refused(tmp_path):
    toml = tmp_path / "geshtu.toml"
    toml.write_text("""
[paths]
sessions = "%(t)s/sessions"
[serveurs.stable]
ovms = "/bin/true"
port = 18194
[engines.llm]
serveur = "stable"
modele = "/m/gemma4"
model = "gemma4"
[traduction.moteurs.gemma4]
serveur = "stable"
modele = "/m/gemma4"
model = "gemma4"
fichiers = { "chat_template.jinja" = "geshtu:gemma4.jinja" }
""" % {"t": tmp_path})
    with pytest.raises(SystemExit, match="llm and traduction.gemma4"):
        serveur.Serveurs(config.load(toml), report=lambda _l: None)


def test_same_model_same_settings_is_fine(tmp_path):
    toml = tmp_path / "geshtu.toml"
    toml.write_text("""
[paths]
sessions = "%(t)s/sessions"
[serveurs.stable]
ovms = "/bin/true"
port = 18194
[engines.llm]
serveur = "stable"
modele = "/m/gemma4"
model = "gemma4"
[traduction.moteurs.gemma4]
serveur = "stable"
modele = "/m/gemma4"
model = "gemma4"
""" % {"t": tmp_path})
    assert serveur.Serveurs(config.load(toml), report=lambda _l: None).tous["stable"]


def test_never_rebuilt_under_a_live_server(monde, tmp_path):
    cfg, _ = monde
    gabarit = tmp_path / "gabarit.jinja"
    gabarit.write_text("version 1")
    eng = dataclasses.replace(cfg.engine("llm"), fichiers={"chat_template.jinja": str(gabarit)})
    s = serveur.GESTION.tous["essai"]
    s.moteurs = [eng]
    s.assure(eng)                                  # the fake OVMS now serves it
    copie = s.dossier / "modeles" / eng.model / "chat_template.jinja"
    gabarit.write_text("version 2")                # edited while it runs
    s.assure(eng)
    assert copie.read_text() == "version 1"        # untouched under the live process
    s.arrete("test")
    s.assure(eng)                                  # the next start rebuilds it
    assert copie.read_text() == "version 2"
