"""cli: what is sent is what was meant."""
from geshtu import cli


def envoie(monkeypatch, argv):
    envoyes = []

    def faux(msg, *a, **k):
        envoyes.append(msg)
        return {"ok": True, "session": "s"}
    monkeypatch.setattr(cli, "call", faux)
    code = cli.main(argv)
    return code, envoyes


def test_relative_file_is_resolved_here(monkeypatch, tmp_path):
    # The daemon runs in another directory (its home, under systemd).
    monkeypatch.chdir(tmp_path)
    _, envoyes = envoie(monkeypatch, ["start", "file:talk.mp4"])
    assert envoyes[0]["targets"] == ["file:%s" % (tmp_path / "talk.mp4")]


def test_other_targets_untouched(monkeypatch):
    _, envoyes = envoie(monkeypatch, ["start", "default:output", "node:42"])
    assert envoyes[0]["targets"] == ["default:output", "node:42"]


def test_stop_does_not_swallow_lang(monkeypatch, capsys):
    # `stop` sends no language: --lang there used to be dropped without a word.
    code, envoyes = envoie(monkeypatch, ["stop", "--lang", "en"])
    assert code != 0 and envoyes == []
    assert "--lang" in capsys.readouterr().out


def test_usage_matches_the_commands():
    assert "there is no override" not in cli.USAGE
    assert "geshtu endpoint" in cli.USAGE


def test_home_in_a_file_path(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    _, envoyes = envoie(monkeypatch, ["start", "file:~/talk.mp4"])
    assert envoyes[0]["targets"] == ["file:%s" % (tmp_path / "talk.mp4")]


def test_an_option_without_its_value_is_refused(monkeypatch, capsys):
    for argv in (["stop", "--lang"], ["start", "default:output", "--entree"]):
        code, envoyes = envoie(monkeypatch, argv)
        assert code != 0 and envoyes == []
