"""The command line client. It talks to the daemon and formats the answer."""
from __future__ import annotations

import os
import sys

from geshtu.client import DemonInjoignable
from geshtu.client import call
from geshtu.client import hms

USAGE = """geshtu — self-hosted meeting intelligence

  geshtu targets                   what can be recorded right now
  geshtu start <key> [<key>...]    start recording the given targets
  geshtu start file:<path>         run the same chain on an existing media file
  geshtu stop                      stop, then transcribe
  geshtu status                    what is recording or processing
  geshtu sessions                  past sessions
  geshtu reprocess <id>            run the pipeline again on a session
  geshtu resumer [<id>]            chapter + summarise a session already transcribed
                                   (the latest one by default)
  geshtu models                    engines, their device, and what they serve
  geshtu model <engine> <name>     point an engine at another model
  geshtu endpoint <engine> [addr]  point an engine at another server
                                   (localhost:1337 = Jan; empty = the config's)
  geshtu models add <dir|hf:id>    serve a model dropped in the repository
  geshtu models remove <name>      stop serving it
  geshtu serveurs                  geshtu's own model servers, and what they hold
  geshtu serveurs arret            stop them now (they restart at the next request)
  geshtu dictee                     press once to start, again to type
  geshtu commande                   press once to start, again to execute
  geshtu lire                      read the selected text aloud (Kokoro);
                                   again = pause / resume, a new selection replaces
  geshtu lire --resume             read the latest summary aloud
  geshtu lire <text>               read this text
  geshtu lire-stop                 stop reading
  geshtu bilan                      score history for the command table
  geshtu daemon                    run the daemon in the foreground

Options:
  --lang <fr|en>                   summary language for THIS session only
  geshtu lang [fr|en]              show or set the remembered summary language
  --entree <xx>                    spoken language for THIS session only
  geshtu entree [fr|en|…|auto]     show or set the remembered SPOKEN language
                                   (sent to Whisper: sessions, dictation, commands)

`dictee`, `commande` and `lire` are toggles, meant for a keyboard shortcut: the
first invocation starts (listening, or reading), the second stops (or pauses).
Whisper is told the spoken language (`geshtu entree`, `--entree`), or detects
it on each slice with `auto` (OVMS 2026.5, see geshtu/engines.py).

An application target only exists while it is playing. Start the playback
first, then list the targets.
"""


def _bascule(nom: str, cmd: str) -> int:
    """Shared body of `geshtu dictee`/`geshtu commande`: guard against a
    mango key-repeat storm BEFORE the daemon is even contacted, then a single
    synchronous request that the daemon itself resolves start-vs-stop on."""
    from geshtu import keyguard
    if keyguard.repete(nom):
        return 0
    r = call({"cmd": cmd})
    if not r.get("ok"):
        print(r.get("error", "failed"))
        return 1
    if r.get("started"):
        print("%s : j'écoute -- rappuie pour terminer" % nom)
        return 0
    if not r.get("text"):
        print("rien entendu")
        return 0
    print(r["text"])
    if "typed" in r:
        print("tapé" if r["typed"] else "échec de frappe -- texte au presse-papier")
    elif "matched" in r:
        print(("▶ %s" % r["id"]) if r.get("matched") else "pas compris")
    return 0


def _models_add(args: list[str]) -> int:
    """geshtu models add <dir|hf:org/model> [--name N] [--task T] [-- ...]

    Anything after a bare `--` is handed to the model server untouched, which
    is how task-specific options such as --max_prompt_len travel without this
    command having to know what they mean.
    """
    from geshtu import config as _c
    from geshtu import repository
    if not args:
        print(_models_add.__doc__)
        return 1
    source, args = args[0], args[1:]
    extra: list[str] = []
    if "--" in args:
        i = args.index("--")
        extra, args = args[i + 1:], args[:i]
    opts = dict(zip(args[::2], args[1::2]))
    name = opts.get("--name") or source.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    task = opts.get("--task", "text_generation")
    cfg = _c.load()
    if source.startswith("hf:"):
        path = repository.pull(cfg, source[3:], name, task, extra)
        print("pulled into %s" % path)
        source = path
    print(repository.add(cfg, source, name, task, extra))
    print("the server picks it up on its next poll "
          "(--file_system_poll_wait_seconds)")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except DemonInjoignable as exc:
        # On stderr, like the SystemExit it replaces. Only the daemon's own
        # failures: a ValueError of ours is a bug and shows as one.
        print("daemon: %s -- start it with `geshtu daemon` if it is not running"
              % exc, file=sys.stderr)
        return 2


def _main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    # None = let the daemon use the remembered choice (see State.language()).
    language = None
    entree = None
    for option in ("--lang", "--entree"):
        if option in args:
            i = args.index(option)
            # Without its value the option used to vanish without a word.
            if len(args) <= i + 1:
                print("%s needs a value, e.g. %s en" % (option, option), file=sys.stderr)
                return 1
            if option == "--lang":
                language = args[i + 1]
            else:
                entree = args[i + 1]
            del args[i:i + 2]
    if args[:1] == ["entree"]:
        if len(args) > 1:
            r = call({"cmd": "set-entree", "langue_entree": args[1]})
        else:
            r = call({"cmd": "get-entree"})
        print(r.get("error") or r["langue_entree"])
        return 0 if r.get("ok") else 1
    if args[:1] == ["lang"]:
        if len(args) > 1:
            r = call({"cmd": "set-language", "language": args[1]})
        else:
            r = call({"cmd": "get-language"})
        print(r.get("error") or r["language"])
        return 0 if r.get("ok") else 1
    if not args:
        print(USAGE)
        return 1
    cmd, rest = args[0], args[1:]

    if cmd == "daemon":
        from geshtu import daemon
        return daemon.main()

    if cmd == "targets":
        r = call({"cmd": "targets"})
        for t in r.get("targets", []):
            print("  %-28s %-7s %s" % (t["key"], t["kind"],
                                       t["detail"] or t["label"]))
        if not r.get("targets"):
            print("  nothing to record (an app target only exists while it plays)")
        return 0

    if cmd == "start":
        if not rest:
            print("usage: geshtu start <key> [<key>...]   (see `geshtu targets`)")
            return 1
        # A file is read by the daemon, whose working directory is not ours
        # (its home, under systemd): a relative path is made absolute here.
        cibles = ["file:" + os.path.abspath(os.path.expanduser(t[5:]))
                  if t.startswith("file:") else t for t in rest]
        r = call({"cmd": "start", "targets": cibles, "language": language,
                  "entree": entree})
        print(r.get("error") or ("recording %s" % r.get("session")))
        return 0 if r.get("ok") else 1

    if cmd == "stop":
        # ⚠️ SAID, NOT SWALLOWED: the languages of a session are fixed at
        # `start`, and `stop` sends none -- `stop --lang en` did nothing.
        if language or entree:
            print("--lang/--entree go with `start` (or `geshtu resumer --lang en` "
                  "to summarise again in another language)")
            return 1
        r = call({"cmd": "stop"})
        if r.get("discarded"):
            print("%s arrêtée, rien transcrit" % r.get("session"))
        else:
            print(r.get("error") or ("stopped %s, processing queued" % r.get("session")))
        return 0 if r.get("ok") else 1

    if cmd == "status":
        r = call({"cmd": "status"})
        # The daemon's own mode (geshtu/etat.py): this used to say « idle »
        # during a dictation, while the microphone was being captured.
        from geshtu import etat
        mode, _ = etat.depuis(r)
        if mode == "recording":
            print("recording %s  %s" % (r["recording"], hms(r["duration"])))
            for t in r["tracks"]:
                print("  track %-7s %s" % (t["kind"], t["source"]))
        elif mode in ("dictating", "commanding"):
            print(mode)
        elif mode == "processing":
            print("processing %s" % r["processing"])
        else:
            print("idle")
        # A capture may run while an earlier recording is processed: say both.
        if mode in etat.CAPTURE and r.get("processing"):
            print("  processing %s" % r["processing"])
        for line in r.get("log", []):
            print("  %s" % line)
        return 0

    if cmd == "sessions":
        for s in call({"cmd": "sessions"}).get("sessions", []):
            print("  %-20s %-3d chapters  %s"
                  % (s["id"], s["chapters"], s["title"]))
        return 0

    if cmd == "models" and rest[:1] == ["add"]:
        return _models_add(rest[1:])

    if cmd == "models" and rest[:1] == ["remove"]:
        if len(rest) < 2:
            print("usage: geshtu models remove <name>")
            return 1
        from geshtu import config as _c
        from geshtu import repository
        print(repository.remove(_c.load(), rest[1]))
        return 0

    if cmd == "models":
        r = call({"cmd": "models"})
        # ⚠️ « declared » N EST PAS UN ORNEMENT. `device` est ce que la
        # configuration AFFIRME, pas ce que le serveur fait : rien ici ne peut
        # l interroger, et un champ laisse derriere apres un changement de
        # cote serveur ment sans que rien ne le signale. Le dire dans
        # l en-tete coute une ligne et evite de croire une etiquette.
        print("  engine  declared  endpoint")
        for name, row in r.get("engines", {}).items():
            print("  %-7s %-9s %s" % (name, row["device"], row["endpoint"]))
            if row.get("error"):
                print("      unreachable: %s" % row["error"])
                continue
            for m in row.get("available", []):
                mark = " <-" if m["name"] == row["current"] else ""
                note = "" if m["state"] == "AVAILABLE" else "  (%s)" % m["state"]
                print("      %-32s%s%s" % (m["name"], note, mark))
        return 0

    if cmd == "serveurs":
        if rest[:1] == ["arret"]:
            r = call({"cmd": "serveurs", "action": "arret", "pourquoi": " ".join(rest[1:])})
            print("stopped: %s" % (", ".join(r.get("arretes") or []) or "none was running"))
            return 0 if r.get("ok") else 1
        r = call({"cmd": "serveurs"})
        for s in r.get("serveurs", []):
            marche = "running" if s["actif"] else "stopped"
            print("  %-8s :%-5d %s  %s" % (s["serveur"], s["port"], marche, s["ovms"]))
            for nom in s["declares"]:
                print("      %-24s %s" % (nom, s["modeles"].get(nom, "")))
        return 0 if r.get("ok") else 1

    if cmd == "model":
        if len(rest) < 2:
            print("usage: geshtu model <engine> <name>   (see `geshtu models`)")
            return 1
        r = call({"cmd": "set-model", "engine": rest[0], "model": rest[1]})
        print(r.get("error") or ("%s -> %s" % (r["engine"], r["model"])))
        return 0 if r.get("ok") else 1

    if cmd == "endpoint":
        if not rest:
            print("usage: geshtu endpoint <engine> [address]   (empty = back to the config)")
            return 1
        r = call({"cmd": "set-endpoint", "engine": rest[0],
                  "endpoint": rest[1] if len(rest) > 1 else ""})
        print(r.get("error") or ("%s -> %s  (model %s)"
                                 % (r["engine"], r["endpoint"], r["model"])))
        return 0 if r.get("ok") else 1

    if cmd == "dictee":
        return _bascule("dictee", "dictee")

    if cmd == "commande":
        return _bascule("commande", "commande")

    if cmd == "bilan":
        from geshtu import commandes
        commandes.bilan()
        return 0

    if cmd == "lire":
        # Same key-repeat guard as dictee: holding Super+Shift+V would otherwise
        # pause/resume at the keyboard's repeat rate.
        from geshtu import keyguard
        if keyguard.repete("lire"):
            return 0
        if rest[:1] == ["--resume"]:
            r = call({"cmd": "lire"})
        elif rest:
            r = call({"cmd": "lire", "texte": " ".join(rest)})
        else:
            r = call({"cmd": "lire", "selection": True})
        if not r.get("ok"):
            print(r.get("error", "failed"))
            return 1
        print("lecture : %s%s" % (r.get("etat"), (" -- " + r["titre"]) if r.get("titre") else ""))
        return 0

    if cmd == "lire-stop":
        r = call({"cmd": "lire-stop"})
        print(r.get("error") or "lecture arrêtée")
        return 0 if r.get("ok") else 1

    if cmd == "resumer":
        r = call({"cmd": "resumer", "session": rest[0] if rest else None,
                  "language": language})
        print(r.get("error") or "queued %s" % r["session"])
        return 0 if r.get("ok") else 1
    if cmd == "reprocess":
        if not rest:
            print("usage: geshtu reprocess <id>")
            return 1
        r = call({"cmd": "reprocess", "session": rest[0]})
        print(r.get("error") or "queued")
        return 0 if r.get("ok") else 1

    print(USAGE)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
