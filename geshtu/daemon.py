"""The daemon: it holds the session, the recorders and the work queue.

⚠️ WHY A DAEMON AT ALL. The previous generation of this tool was a plain CLI
invoked by a keyboard shortcut, and it had two structural problems that no
amount of care fixes:

  - nothing could watch a run. Status was recomputed by every client from
    files on disk, so a bug in that computation blanked every UI at once while
    the recording itself was fine;
  - a long stage had no owner. Whoever pressed stop had to stay alive for the
    ten minutes of transcription and summarisation.

A daemon holds the state once, and clients are thin.

The protocol is newline-delimited JSON over a unix socket. No HTTP, no
dependency, and anything that can write a line can drive it:

    printf '{"cmd":"status"}\n' | nc -U $XDG_RUNTIME_DIR/geshtu.sock
"""
from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import queue
import re
import socketserver
import subprocess
import threading
import time
import traceback

from geshtu import commandes
from geshtu import config
from geshtu import engines
from geshtu import etat
from geshtu import lecture
from geshtu import traduction
from geshtu import direct
from geshtu import models
from geshtu import pipeline
from geshtu import plugins
from geshtu import serveur
from geshtu.client import socket_path


class State:
    """Everything mutable, behind one lock. Small enough to stay obvious."""

    def __init__(self, cfg: config.Config):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.session: models.Session | None = None
        # ⚠️ SEPARATE SLOTS FROM `self.session`, ON PURPOSE. A meeting
        # recording and a quick dictation both want the microphone, and
        # PipeWire allows several simultaneous captures of the same node --
        # there is nothing to arbitrate. MacParakeet's own architecture
        # description names this directly: "a reserved dictation slot and a
        # shared meeting/file slot". Dictating over a meeting must not be
        # refused, and must not disturb it.
        self.dictee_session: models.Session | None = None
        self.commande_session: models.Session | None = None
        self.source_name = "pipewire"
        self.busy = ""                       # non-empty while a stage runs
        # ⚠️ WHAT THE WORKER IS REALLY DOING, which `busy` stops saying once an
        # abandon frees the window: the run goes on until its next progress
        # line. `noms` and `resumer` ask this one -- the window asks `busy`.
        self.travail = ""
        # Sessions whose last run did not finish (abandoned, or a stage
        # failed): their segments may be PARTIAL -- asr.py appends slice by
        # slice and both paths save what is there. See noms().
        self.incomplets: set[str] = set()
        # Raised by `abandon` (pipeline.Abandon): the run in progress stops at
        # its next progress line. Cleared when the next run starts.
        self.annule = threading.Event()
        self.log: list[str] = []
        self.jobs: queue.Queue = queue.Queue()
        self.sources = {n: c() for n, c in plugins.sources().items()}
        self.models = self._load_models()
        self.endpoints = self._load_endpoints()
        self.prefs = self._load_prefs()
        self.lecteur = lecture.Lecteur(self)
        self.traducteur = traduction.Traducteur(self)
        self.direct = direct.Direct(self)
        # geshtu's own model servers, started when a request needs one (serveur.py).
        serveur.GESTION = serveur.Serveurs(cfg, report=self.report)
        self.capture_ecran = None          # ecran.Capture while recording, if [ecran] actif
        self.derniere = None          # the last recording stopped, for `noms`
        threading.Thread(target=self._worker, daemon=True).start()

    # -- model choice ---------------------------------------------------
    #
    # Kept beside the sessions rather than in the config file: the config is
    # what the machine is set up to have, this is what is loaded right now.

    def _models_path(self) -> pathlib.Path:
        return self.cfg.sessions / "engines.json"

    def _load_models(self) -> dict:
        return _lis(self._models_path())

    # ⚠️ AND WHICH SERVER, chosen the same way. ezvk, 2026-10-04 : « il faut
    # que je puisse saisir l'adresse du llm, comme ça je peux utiliser le
    # llama de Jan quand il tourne ». An empty address puts the configured
    # one back.
    def _endpoints_path(self) -> pathlib.Path:
        return self.cfg.sessions / "endpoints.json"

    def _load_endpoints(self) -> dict:
        return _lis(self._endpoints_path())

    def set_endpoint(self, engine: str, saisie: str) -> dict:
        if engine not in self.cfg.engines:
            return {"ok": False, "error": "no engine named %r" % engine}
        configured = self.cfg.engines[engine].endpoint
        url = engines.endpoint_for(saisie, configured)
        # ⚠️ BACK TO THE CONFIG = BACK TO THE CONFIGURED ENGINE, managed one
        # included. Probed as a plain HTTP endpoint, a managed engine's OVMS --
        # stopped until a request needs it, its normal state -- answered
        # « unreachable » and the way back was refused.
        trial = (self.cfg.engines[engine] if url == configured else
                 dataclasses.replace(self.active().engines[engine], endpoint=url, serveur=""))
        # ⚠️ PROBED BEFORE IT IS KEPT. A typo would otherwise sit there until
        # the next meeting's summary fails, an hour later, with the room gone.
        try:
            dispo = engines.available(trial)
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        offered = [m["name"] for m in dispo]
        # ⚠️ A BARE HOST GETS THE CONFIGURED VERSION, which is /v3 for an OVMS
        # engine. Only OVMS answers /v1/config (state != "listed"); any other
        # server listed on /v1/models does not serve /v3 -- say so now rather
        # than let every request 404.
        if "/v3/" in url and dispo and all(m["state"] == "listed" for m in dispo):
            return {"ok": False, "error": "%s is not OVMS and has no /v3 routes -- "
                    "type its address with /v1, e.g. %s/v1"
                    % (saisie.strip(), saisie.strip().rstrip("/"))}
        note = ""
        with self.lock:                     # see _retiens()
            adresses = {k: v for k, v in self.endpoints.items() if k != engine}
            if url != configured:
                adresses[engine] = url
            # The model chosen for the old server rarely exists on the new one
            # (« general » is a LiteLLM role, Jan names its GGUF). Take the first
            # it serves rather than keep a name that will 404.
            modeles = dict(self.models)
            current = self.cfg.with_models(modeles, adresses).engines[engine].model
            if offered and current not in offered:
                modeles[engine] = offered[0]
                _ecris(self._models_path(), modeles)
                self.models = modeles
                note = " (model -> %s)" % offered[0]
            _ecris(self._endpoints_path(), adresses)
            self.endpoints = adresses
        self.report("engine %s at %s%s" % (engine, url, note))
        return {"ok": True, "engine": engine, "endpoint": url,
                "model": self.active().engines[engine].model}

    # -- summary language -------------------------------------------------
    #
    # ⚠️ ONE PLACE DECIDES, AND IT PERSISTS. The language used to come from four
    # places that never agreed -- the window's drop-down (reset to english at
    # every launch), the CLI (en), the tray icon (fr, hard-coded) and the daemon
    # (en) -- so what a session got depended on which button started it. ezvk,
    # 2026-09-27: « fr default mais surtout que le défaut sticke ».
    # Precedence: an explicit per-session language, else the remembered choice,
    # else [summary] language from the config.

    def _prefs_path(self) -> pathlib.Path:
        return self.cfg.sessions / "preferences.json"

    def _load_prefs(self) -> dict:
        return _lis(self._prefs_path())

    def _retiens(self, cle: str, valeur) -> None:
        self._retiens_tout(**{cle: valeur})

    def _retiens_tout(self, **valeurs) -> None:
        """⚠️ UNDER THE LOCK: the worker (_verifier_modeles) and the socket
        threads change these maps at the same time; two writers interleaving
        could write back a choice the other had just replaced."""
        # ⚠️ WRITTEN FIRST, KEPT AFTER: a write that fails (full disk) must
        # not leave the daemon applying a choice the file does not hold.
        with self.lock:
            prefs = dict(self.prefs, **valeurs)
            _ecris(self._prefs_path(), prefs)
            self.prefs = prefs

    def language(self) -> str:
        return (self.prefs.get("language")
                or self.cfg.raw.get("summary", {}).get("language") or "fr")

    def set_language(self, language: str) -> dict:
        from geshtu.builtin.summary import PROMPTS
        if language not in PROMPTS:
            return {"ok": False, "error": "no summary prompts for %r (have: %s)"
                    % (language, ", ".join(sorted(PROMPTS)))}
        self._retiens("language", language)
        self.report("summary language -> %s" % language)
        return {"ok": True, "language": language}

    # -- spoken (input) language, separate from the summary's ---------------
    def langue_entree(self) -> str:
        """The language sent to Whisper: engines.AUTO when it detects it."""
        return engines.AUTO if self.prefs.get("entree_auto") else self.langue_entree_fixe()

    def langue_entree_fixe(self) -> str:
        """⚠️ KEPT WHILE AUTO IS ON: turning auto off gives back the language
        chosen before, not the config's default."""
        return (self.prefs.get("langue_entree")
                or self.cfg.raw.get("transcription", {}).get("language") or "fr")

    def get_langue_entree(self) -> dict:
        return {"ok": True, "langue_entree": self.langue_entree(),
                "fixe": self.langue_entree_fixe(), "auto": bool(self.prefs.get("entree_auto"))}

    def set_langue_entree(self, langue: str) -> dict:
        if langue == engines.AUTO:
            self._retiens("entree_auto", True)
            self.report("spoken language -> auto (Whisper detects it)")
            return {"ok": True, "langue_entree": engines.AUTO}
        # Whisper takes ISO 639-1 codes; anything else fails at the first slice.
        if not re.fullmatch(r"[a-z]{2}", langue or ""):
            return {"ok": False, "error": "a two-letter language code (e.g. fr or en) or auto"}
        self._retiens_tout(langue_entree=langue, entree_auto=False)
        self.report("spoken language -> %s" % langue)
        return {"ok": True, "langue_entree": langue}

    # -- which translator (named in [traduction.moteurs]) -----------------
    def traducteurs(self) -> list[str]:
        return sorted(self.cfg.raw.get("traduction", {}).get("moteurs", {}))

    # ⚠️ NOT `traducteur()`: `self.traducteur` is the live Traducteur object,
    # and an instance attribute hides a method of the same name.
    def traducteur_choisi(self) -> str:
        noms = self.traducteurs()
        choix = self.prefs.get("traducteur")
        return choix if choix in noms else (noms[0] if noms else "")

    def set_traducteur(self, nom: str) -> dict:
        if nom not in self.traducteurs():
            return {"ok": False, "error": "no translator %r (have: %s)"
                    % (nom, ", ".join(self.traducteurs()))}
        self._retiens("traducteur", nom)
        self.report("translator -> %s" % nom)
        return {"ok": True, "traducteur": nom}

    # -- shared-screen capture on/off ---------------------------------------
    # ezvk, 2026-12-02 : « un bouton screen capture on/off dans geshtu pour pas
    # load lfm ». Kept with the other window choices; the config's
    # [ecran] actif is only the default. Off: nothing is captured, so the
    # `ecrans` stage finds no picture and never starts the vision server.
    def ecran_actif(self) -> bool:
        choix = self.prefs.get("ecran")
        if isinstance(choix, bool):
            return choix
        return bool((self.cfg.raw.get("ecran") or {}).get("actif"))

    def set_ecran(self, actif) -> dict:
        if not isinstance(actif, bool):
            return {"ok": False, "error": "actif must be true or false"}
        self._retiens("ecran", actif)
        self.report("screen capture -> %s (next recording)" % ("on" if actif else "off"))
        return {"ok": True, "ecran": actif}

    # -- live translation target language ----------------------------------
    def langue_cible(self) -> str:
        return self.prefs.get("langue_cible") or "fr"

    def set_langue_cible(self, langue: str) -> dict:
        if langue not in traduction.KOKORO:
            return {"ok": False, "error": "no Kokoro voice for %r (have: %s)"
                    % (langue, ", ".join(traduction.KOKORO))}
        self._retiens("langue_cible", langue)
        self.report("translate into -> %s" % langue)
        return {"ok": True, "langue_cible": langue}

    def active(self) -> config.Config:
        """The config as it stands, with any chosen models applied."""
        # Both maps read together: never a new address with the old model.
        with self.lock:
            models, endpoints = self.models, self.endpoints
        return self.cfg.with_models(models, endpoints)

    def set_model(self, engine: str, model: str) -> dict:
        if engine not in self.cfg.engines:
            return {"ok": False, "error": "no engine named %r" % engine}
        try:
            offered = [m["name"] for m in engines.available(self.active().engine(engine))]
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        if model not in offered:
            return {"ok": False,
                    "error": "%r does not serve %r (it has: %s)"
                             % (engine, model, ", ".join(offered) or "nothing")}
        with self.lock:                     # see _retiens()
            modeles = dict(self.models, **{engine: model})
            _ecris(self._models_path(), modeles)
            self.models = modeles
        self.report("engine %s -> %s" % (engine, model))
        return {"ok": True, "engine": engine, "model": model}

    def _verifier_modeles(self) -> None:
        """Drop a chosen model that its server no longer serves.

        ⚠️ A CHOICE OUTLIVES THE SERVER'S MENU. On 2026-10-04 every summary
        failed with « 400 Invalid model name passed in model=general-muse »:
        the LiteLLM role had been removed two days earlier, and the choice
        kept in engines.json -- which wins over the config -- went on asking
        for it, with nothing visible but a missing summary. Checked before
        each session: a model the server does not list is forgotten, the
        configured one takes over, and the log says so. An unreachable server
        proves nothing about the name, so the choice is then left alone.
        """
        with self.lock:
            choisis = list(self.models.items())
        for name, chosen in choisis:
            if name not in self.cfg.engines:
                continue
            try:
                offered = [m["name"] for m in
                           engines.available(self.active().engines[name])]
            except RuntimeError:
                continue
            if offered and chosen not in offered:
                # Probed outside the lock (it may wait 10 s); dropped only if
                # nobody chose another model meanwhile.
                with self.lock:
                    if self.models.get(name) != chosen:
                        continue
                    modeles = {k: v for k, v in self.models.items() if k != name}
                    _ecris(self._models_path(), modeles)
                    self.models = modeles
                self.report("engine %s: %r is no longer served -> back to %r"
                            % (name, chosen, self.cfg.engines[name].model))

    def list_models(self) -> dict:
        out = {}
        for name, eng in sorted(self.active().engines.items()):
            row = {"device": eng.device, "endpoint": eng.endpoint,
                   "configured": self.cfg.engines[name].endpoint,
                   "current": eng.model}
            try:
                row["available"] = engines.available(eng)
            except RuntimeError as exc:
                row["error"] = str(exc)
            out[name] = row
        return {"ok": True, "engines": out}

    # -- reporting ------------------------------------------------------
    def report(self, line: str) -> None:
        stamped = "%s  %s" % (time.strftime("%H:%M:%S"), line)
        with self.lock:
            self.log.append(stamped)
            del self.log[:-200]
        print(stamped, flush=True)

    # -- the queue ------------------------------------------------------
    def _worker(self) -> None:
        while True:
            session, etapes = self.jobs.get()
            with self.lock:
                # ⚠️ CLEARED BEFORE THE RUN IS VISIBLE. Cleared after, an
                # `abandon` landing in between was wiped and the run went on
                # while the window said idle.
                self.annule.clear()
                self.busy = self.travail = session.id
            fini = False
            try:
                self._verifier_modeles()
                fini = pipeline.process(session, self.active(), self.report, etapes,
                                        annule=self.annule)
            # ⚠️ BaseException: Config.engine() raises SystemExit for an
            # undeclared engine, which went through `except Exception`, killed
            # this thread and left a daemon that answered every command and
            # processed nothing until restarted.
            except BaseException:                        # noqa: BLE001
                self.report(traceback.format_exc())
            finally:
                # ⚠️ ONLY A RUN THAT TRANSCRIBES DECIDES. Partial segments come
                # from the transcribe stage alone; a later run of other stages
                # (resumer, the sinks of `noms`) that finishes must not clear
                # a partial transcript, nor one that fails mark a whole one.
                # In memory only: after a restart the mark is gone, and
                # `resumer` / `noms` no longer know (`reprocess` still does).
                transcrit = "transcribe" in (self.cfg.stages if etapes is None else etapes)
                with self.lock:
                    self.busy = self.travail = ""
                    if transcrit:
                        (self.incomplets.discard if fini else self.incomplets.add)(session.id)

    # -- commands -------------------------------------------------------
    def source(self):
        src = self.sources.get(self.source_name)
        if src is None:
            raise RuntimeError("source %r is not installed" % self.source_name)
        return src

    # -- dictation and voice command -------------------------------------
    #
    # ⚠️ NEITHER A Stage NOR A Sink. See geshtu/plugins.py and
    # geshtu/commandes.py's own docstring: a Stage only runs inside the full
    # `cfg.stages` list, a Sink only after it. A 3-8 second clip needs exactly
    # one thing done to it -- transcribe, then act -- and running
    # diarise/chapter/summarise on it would be wasted GPU calls for output
    # nobody asked for. These two methods sit beside `pipeline.process`,
    # never inside it.
    #
    # ⚠️ THE TOGGLE IS RESOLVED HERE, SERVER-SIDE, per geshtu's own rule that
    # the daemon holds the state and clients stay thin. `voix.py`'s toggle
    # lived in a client-side pidfile because voix HAD no daemon; geshtu does,
    # and the CLI talks to it synchronously on every invocation (`cli.call()`
    # is one request, one response, never cached) -- so a daemon-side toggle
    # is never stale, unlike `tray.py`'s own 3-second status poll, which is
    # far too slow for a press-speak-press cycle of a few seconds.

    def _capture_courte(self, nom: str) -> "models.Session":
        base = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp")
        root = base / ("geshtu-%s" % nom)
        root.mkdir(parents=True, exist_ok=True)
        session = models.Session(id=nom, root=root)
        target = plugins.Target("default:mic", "microphone", "mic")
        session.tracks.append(self.source().start(session, target, 0))
        return session

    def _transcris_court(self, session: "models.Session") -> str:
        """A single Whisper call, no slicing -- `Transcribe`'s silence-based
        slicing exists for long recordings; a dictation clip fits in one
        request. `pipeline.process`/`Transcribe().run()` are both skipped."""
        from geshtu import audio
        wav = session.tracks[0].segments[-1] if session.tracks[0].segments else None
        if wav is None or not wav.exists():
            return ""
        # ⚠️ 350, NOT audio.py's DEFAULT OF 120. Both are the same raw
        # signed-16-bit RMS measure with the same `data`-chunk fix; only the
        # calibration differs. 350 is `voix.py`'s own figure, measured
        # against a real Whisper hallucination on true silence ("Thank you.")
        # -- exactly the failure mode a short clip is prone to, and the
        # calibration this threshold exists to guard against.
        if audio.is_silent(wav, rms_threshold=350.0):
            return ""
        return engines.transcribe(self.active().engine("asr"), wav, self.langue_entree())

    def _abandonne_courte(self) -> dict | None:
        """End a running dictation or voice command WITHOUT transcribing it.
        Caller holds `self.lock`.

        ⚠️ MEASURED, NOT THEORETICAL. ezvk, 2026-10-08: « il se coince tout
        le temps », « je peux pas le couper ». A dictation started at 08:32
        (Super+Shift+F23, the Copilot key -- easy to hit by accident) ran
        until 12:21: 416 MB of WAV in tmpfs. The tray showed the red dot,
        but the only way out was the dictation key itself, and `stop` --
        the window's button, `geshtu stop`, Super+Shift+Ctrl+M -- answered
        "not recording". Worse, the tray's middle click STARTED two meetings
        (09:16, 09:17) instead of ending the dictation.

        ⚠️ DISCARD, DO NOT TRANSCRIBE. Stopping through the dictation key
        types the result into the focused window; a capture someone is
        trying to get rid of must never do that -- after hours, it would be
        hours of text. The WAV is deleted: it lives in XDG_RUNTIME_DIR, RAM.
        """
        for nom, attr, libelle in (("dictee", "dictee_session", "dictée"),
                                   ("commande", "commande_session", "commande")):
            session = getattr(self, attr)
            if session is None:
                continue
            setattr(self, attr, None)
            self.source_for(session).stop(session)
            for track in session.tracks:
                for segment in track.segments:
                    try:
                        segment.unlink()
                    except OSError:
                        pass
            self.report("%s : arrêtée sans transcription" % libelle)
            # ⚠️ NOT WAITED FOR: the caller holds our lock, and the
            # notification is a subprocess of up to 5 s -- during which
            # every status() of the window and the tray would hang.
            threading.Thread(target=commandes.dire, args=("%s annulée" % libelle.capitalize(),),
                             daemon=True).start()
            return {"ok": True, "session": nom, "discarded": True}
        return None

    def dictee(self) -> dict:
        with self.lock:
            if self.dictee_session is None:
                self.dictee_session = self._capture_courte("dictee")
                self.report("dictée : j'écoute")
                return {"ok": True, "started": True}
            session, self.dictee_session = self.dictee_session, None
        self.source_for(session).stop(session)
        texte = self._transcris_court(session)
        if not texte:
            self.report("dictée : rien entendu")
            commandes.dire("Rien entendu")
            return {"ok": True, "started": False, "text": ""}
        commandes.presse_papier(texte)
        # « -- »: a dictation that starts with « - » is text, not an option
        # (wtype(1): `wtype [OPTION_OR_TEXT]... -- [TEXT]...`).
        try:
            ok = subprocess.run(["wtype", "--", texte], timeout=30).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        if ok:
            commandes.dire("Dicté", texte[:70])
            self.report("dictée : tapé (%d mots)" % len(texte.split()))
        else:
            commandes.dire("Frappe échouée", "texte au presse-papier")
            self.report("dictée : échec de frappe (wtype), texte au presse-papier")
        return {"ok": True, "started": False, "text": texte, "typed": ok}

    def commande(self) -> dict:
        with self.lock:
            if self.commande_session is None:
                self.commande_session = self._capture_courte("commande")
                self.report("commande : j'écoute")
                return {"ok": True, "started": True}
            session, self.commande_session = self.commande_session, None
        self.source_for(session).stop(session)
        texte = self._transcris_court(session)
        if not texte:
            self.report("commande : rien entendu")
            commandes.dire("Rien entendu")
            return {"ok": True, "started": False, "text": ""}
        commandes.presse_papier(texte)

        table, chemin = commandes.charge_table()
        if table is None:
            self.report("commande : aucune table de commandes "
                        "(ni ~/.config/geshtu/commandes.json ni /etc/geshtu/commandes.json)")
            commandes.dire("Pas de table de commandes")
            return {"ok": True, "started": False, "text": texte, "matched": False}

        seuil = self.cfg.raw.get("dictation", {}).get("threshold")
        r = commandes.correspond(texte, table, chemin, self.active().engine("embed"), seuil)
        if not r["retenu"]:
            self.report("commande : REJET %.3f « %s » (plus proche : %s)"
                        % (r["score"], texte[:60], r["id"]))
            commandes.dire("Pas compris", texte[:70])
            return {"ok": True, "started": False, "text": texte, "matched": False}

        entree = next(c for c in table["commandes"] if c["id"] == r["id"])
        action = entree["action"]
        if "{n}" in action:
            n = commandes.nombre(texte, table)
            if n is None:
                self.report("commande : numéro manquant pour %s" % r["id"])
                commandes.dire("Numéro manquant")
                return {"ok": True, "started": False, "text": texte, "matched": False}
            action = action.replace("{n}", n)

        commandes.dire("▶ %s" % r["id"], "%s (%.2f)" % (texte[:45], r["score"]))
        ok, detail = commandes.execute(action)
        if ok:
            self.report("commande : ▶ %s" % r["id"])
        else:
            self.report("commande : « %s » a échoué : %s" % (action, detail))
            commandes.dire("Action en échec", detail or "voir le journal")
        return {"ok": True, "started": False, "text": texte, "matched": True,
                "id": r["id"], "executed": ok}

    def source_for(self, session):
        """A session records from one source; a file session has nothing to
        stop, and calling PipeWire's stop() on it would hunt for pid files
        that never existed."""
        for track in session.tracks:
            if track.kind in self.sources:
                return self.sources[track.kind]
        return self.source()

    def targets(self) -> list[dict]:
        out = []
        for name, src in self.sources.items():
            for t in src.targets():
                out.append({"source": name, "key": t.key, "label": t.label,
                            "kind": t.kind, "detail": t.detail})
        return out

    def start(self, keys: list[str], language: str, entree: str | None = None,
              locuteurs: int | None = None) -> dict:
        # Nothing to record: refused, rather than a session with no track
        # that says « recording » and queues an empty run at stop.
        if not keys:
            return {"ok": False, "error": "no target -- see `geshtu targets`"}
        # One capture at a time: both use the same capture sink. Asked BEFORE our
        # lock (see status()).
        if self.traducteur.status()["etat"] != "idle":
            return {"ok": False, "error": "a live translation is running -- stop it first"}
        with self.lock:
            if self.session is not None:
                return {"ok": False, "error": "already recording",
                        "session": self.session.id}
            # ⚠️ ONE FOLDER PER RECORDING, never shared. Stamped to the
            # minute, a wrong source stopped and restarted within it reused
            # the folder and its session.json. The suffix keeps the order of
            # the names the order of the recordings (13-47 < 13-47_2 < 13-48),
            # which _derniere_transcrite relies on.
            base = self.cfg.sessions / time.strftime("%Y-%m-%d_%H-%M")
            root, n = base, 1
            while root.exists():
                n += 1
                root = base.with_name("%s_%d" % (base.name, n))
            root.mkdir(parents=True)
            session = models.Session(id=root.name, root=root, language=language,
                                     langue_entree=entree or self.langue_entree(),
                                     locuteurs=locuteurs or None)
            # ⚠️ A KEY MAY NAME ITS OWN SOURCE, and this is the extension
            # point rather than a special case for files.
            #
            # Some sources have nothing to enumerate because they do not tap
            # what is already there -- they MAKE it. A file is named, not
            # discovered. A meeting joiner is handed a URL, opens the call and
            # produces the audio that did not exist a second earlier. Both are
            # addressed as "<source>:<whatever that source understands>".
            #
            # ⚠️ The prefix is matched against INSTALLED SOURCE NAMES ONLY.
            # PipeWire's own targets look like "node:163", and "node" is not a
            # source, so they fall through to the default source instead of
            # being mistaken for one.
            prefix = keys[0].split(":", 1)[0] if len(keys) == 1 else ""
            if prefix and prefix in self.sources and prefix != self.source_name:
                src = self.sources[prefix]
                rest = keys[0].split(":", 1)[1]
                known = {keys[0]: plugins.Target(rest, rest, prefix)}
            else:
                src = self.source()
                known = {t.key: t for t in src.targets()}
            # ⚠️ ANYTHING THAT FAILS AFTER THE FIRST RECORDER IS LAUNCHED
            # MUST STOP IT. A half-started session leaves a live recorder, a
            # capture sink in the user's audio chooser, and a daemon that
            # believes nothing is running -- so stop() refuses to help. Seen
            # for real: a serialisation error three lines below this loop.
            try:
                for i, key in enumerate(keys):
                    target = known.get(key)
                    if target is None:
                        raise RuntimeError("unknown target %r" % key)
                    session.tracks.append(src.start(session, target, i))
                session.save()
            except Exception as exc:                     # noqa: BLE001
                try:
                    src.stop(session)
                except Exception:                        # noqa: BLE001
                    pass
                self.report("start failed, recorders stopped: %s" % exc)
                return {"ok": False, "error": str(exc)}
            self.session = session
            self.report("recording %s: %s" % (session.id, ", ".join(keys)))
            # Live transcript, in blocks per speaker (direct.py), on the first
            # track -- the one the window picked. A preview: the final pass
            # still diarises and transcribes the whole recording.
            if session.tracks and session.tracks[0].segments:
                self.direct.start(session, session.tracks[0].segments[0])
            # The shared screen, kept at each change (ecran.py). Opt-in: it sees
            # the whole screen, notifications included.
            reglage = dict(self.cfg.raw.get("ecran") or {})
            # ⚠️ THE SCREEN FOLLOWS THE SOUND. Recording one application (or
            # one browser tab) means watching ITS window, found again on its
            # own -- hidden workspace and sleeping screen included. That wins
            # over the config; the config's `fenetre` then covers the sources
            # that name no window (the whole output, the microphone), and only
            # without it is the whole screen taken. Measured 2026-11-20: with
            # the config's `fenetre` removed, « everything I hear » -- the
            # window's default source -- went back to the whole screen.
            for key in keys:
                t = known.get(key)
                if key.startswith("appli:"):
                    reglage["fenetre"] = key.split(":", 1)[1]
                elif t is not None and t.kind == "app":
                    reglage["fenetre"] = t.label
            if self.ecran_actif():
                from geshtu import ecran
                self.capture_ecran = ecran.Capture(session, reglage, self.report)
                self.capture_ecran.start()
            return {"ok": True, "session": session.id}

    def stop(self) -> dict:
        with self.lock:
            session = self.session
            if session is None:
                courte = self._abandonne_courte()
                return courte or {"ok": False, "error": "not recording"}
            self.source_for(session).stop(session)
            session.ended = time.time()
            self.session = None
            self.derniere = session
        self.direct.stop()
        if self.capture_ecran is not None:
            self.capture_ecran.stop()
            self.capture_ecran = None

        pertes = _suivi(session.root)["pertes"]
        if pertes:
            self.report("⚠️  the stream followed was lost %d time(s) during the recording "
                        "-- silence was recorded meanwhile (perdu.log)" % pertes)
        from geshtu import audio
        for track in session.tracks:
            if track.segments:
                track.level_db = audio.level_db(track.segments[-1])
                if track.silent:
                    # The only moment a wrong source choice can still be
                    # understood. Say it loudly and early.
                    self.report("track %s (%s) is SILENT at %.1f dB"
                                % (track.kind, track.source, track.level_db))
                else:
                    self.report("track %s (%s): %.1f dB"
                                % (track.kind, track.source, track.level_db))
        session.save()
        self.jobs.put((session, None))
        return {"ok": True, "session": session.id, "queued": True}

    def noms(self, noms: dict, sid: str | None = None) -> dict:
        """Names for the speaker labels, e.g. {"Speaker 1": "Régis"}.

        ⚠️ DURING A RECORDING THEY ONLY NAME THE LIVE VIEW. The live numbering
        is recomputed every minute on the audio so far; the final note clusters
        the whole recording, and its « Speaker 2 » need not be the live one.
        Names typed from the live view would land on the wrong lines of the
        note. ezvk, 2026-10-20: « oui que pour le direct ». So: live view only
        while recording; after it, they rename the note of the last recording
        (the labels are kept, so this can be run again).

        `sid` names a session on disk -- the window's « Séances » tab renames
        any of them, not only the last one. The recording in progress is still
        the live view only.
        """
        propres = {str(k): str(v).strip() for k, v in noms.items() if str(v).strip()}
        with self.lock:
            en_cours = self.session is not None and sid in (None, self.session.id)
            if sid and not en_cours:
                if not (self.cfg.sessions / sid / "session.json").is_file():
                    return {"ok": False, "error": "no such session"}
                # Only its id and root count here: it is read again below.
                session = models.Session(id=sid, root=self.cfg.sessions / sid)
            else:
                session = self.session or self.derniere
            # ⚠️ ANY QUEUED JOB TOO, as for resumer: a `reprocess` loads a NEW
            # object from disk, and the sinks queued here with the old one
            # would then rewrite the note over the reprocessed one.
            occupe = session is not None and (self.travail == session.id
                                              or not self.jobs.empty())
            incomplet = session is not None and session.id in self.incomplets
        if en_cours:
            self.direct.nommer(propres)
            return {"ok": True, "session": session.id, "noms": propres, "direct": True}
        if session is None:
            return {"ok": False, "error": "no recording to name the speakers of"}
        if occupe:
            return {"ok": False, "error": "the note is still being written -- name it when it is done"}
        # ⚠️ FROM DISK, NOT `self.derniere`. That object is the one recorded
        # and first processed; a `reprocess` since then worked on a NEW one,
        # and saving the old one would write its (partial) transcript back
        # over the reprocessed session, then the sinks over the note.
        try:
            session = models.Session.load(session.root)
        except (OSError, ValueError, KeyError) as exc:
            return {"ok": False, "error": "cannot read %s: %s" % (session.id, exc)}
        session.noms = propres
        session.save()
        if incomplet:
            # ⚠️ NO SINKS ON A PARTIAL TRANSCRIPT: `mp3` would delete the WAVs
            # that the abandon (or the failure) promised to keep. The names
            # are saved; reprocess writes the note with them.
            self.report("names kept for %s; its last run did not finish -- "
                        "`geshtu reprocess %s` writes the note" % (session.id, session.id))
            return {"ok": True, "session": session.id, "noms": propres, "queued": False}
        if session.segments:
            # ⚠️ THROUGH THE QUEUE, never from this socket thread: the worker
            # may still hold this very session (an abandoned run not yet
            # stopped), and `mp3` would then delete the WAVs under it. An
            # empty stage list = the sinks alone, after whatever runs now.
            self.jobs.put((session, []))
            self.report("names applied, note queued for rewriting: %s" % ", ".join(
                "%s = %s" % kv for kv in sorted(propres.items())))
        return {"ok": True, "session": session.id, "noms": propres,
                "queued": bool(session.segments)}

    def arrete_en_cours(self) -> None:
        """The daemon is stopping (systemd SIGTERM: every deploy, every
        restart): end what is recording rather than let it die unrecorded.

        ⚠️ NEVER RAISES -- this runs in main()'s finally, before the model
        servers are stopped. A meeting cut this way is saved with its end and
        NOT processed (the queue dies with us): the log names the command
        that takes it up again."""
        with self.lock:
            session, self.session = self.session, None
            courtes = [s for s in (self.dictee_session, self.commande_session) if s]
            self.dictee_session = self.commande_session = None
            capture, self.capture_ecran = self.capture_ecran, None
        for s in ([session] if session else []) + courtes:
            try:
                self.source_for(s).stop(s)
            except Exception:                            # noqa: BLE001
                pass
        if session is not None:
            try:
                session.ended = time.time()
                session.save()
                self.report("daemon stopping during %s: audio kept, `geshtu reprocess %s`"
                            % (session.id, session.id))
            except Exception:                            # noqa: BLE001
                pass
        # The reading aloud too: its pw-play would outlive us otherwise.
        for nom in ("direct", "lecteur", "capture"):
            try:
                objet = capture if nom == "capture" else getattr(self, nom)
                if objet is not None:
                    objet.stop()
            except Exception:                            # noqa: BLE001
                pass

    def status(self) -> dict:
        # ⚠️ READ THE HELPERS' STATE BEFORE TAKING OUR LOCK. They report() (our
        # lock) while holding theirs; asking them while holding ours deadlocked
        # the daemon on 2026-09-28. Never take another lock while holding one.
        lecture, traduction_ = self.lecteur.status(), self.traducteur.status()
        direct_ = self.direct.status()
        # The followed stream's state too: a file read (and an import) under
        # our lock, every second, for each client polling.
        suivie = self.session
        perdue = bool(suivie) and _suivi(suivie.root)["perdu"]
        with self.lock:
            s = self.session
            # ⚠️ THE MODE IS NAMED HERE, NOT IN THE CLIENTS (geshtu/etat.py):
            # three clients deriving it three ways is how a dictation once
            # started meetings and a recording could not be stopped.
            mode = etat.mode(s is not None, self.dictee_session is not None,
                             self.commande_session is not None, bool(self.busy))
            return {
                "ok": True,
                "mode": mode,
                "action": etat.ACTIONS[mode],
                "recording": s.id if s else None,
                "duration": s.duration if s else 0.0,
                "tracks": [{"kind": t.kind, "source": t.source,
                            "level_db": t.level_db} for t in (s.tracks if s else [])],
                "processing": self.busy,
                # Abandoned but not stopped yet: the window is free, the
                # worker is not -- named, so no client shows a false idle.
                "abandon": self.travail if (self.travail and not self.busy) else "",
                # ⚠️ MINIMAL GUI PIECES, NOT A REDESIGN. tray.py's existing
                # poll picks these up for free; no new window, no new icon.
                "dictating": self.dictee_session is not None,
                "commanding": self.commande_session is not None,
                "log": self.log[-12:],
                "lecture": lecture,
                "traduction": traduction_,
                "direct": direct_,
                "locuteurs_defaut": self.cfg.raw.get("diarisation", {}).get("speakers"),
                "ecran": self.ecran_actif(),
                # The stream followed died and nothing could replace it: the
                # recording is taking silence (builtin/pipewire.py, suivi).
                "source_perdue": perdue if s is suivie else False,
            }

    def sessions(self) -> list[dict]:
        if not self.cfg.sessions.is_dir():
            return []
        with self.lock:
            incomplets = set(self.incomplets)
        out = []
        for d in sorted(self.cfg.sessions.iterdir()):
            if (d / "session.json").is_file():
                # One unreadable session (cut mid-write) must not hide the others.
                try:
                    raw = json.loads((d / "session.json").read_text())
                    raw["id"]
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                out.append({"id": raw["id"], "title": raw.get("title", ""),
                            "segments": len(raw.get("segments", [])),
                            "chapters": len(raw.get("chapters", [])),
                            # The window opens them (« Séances » tab); a session
                            # whose last run did not finish is said, since
                            # resumer refuses it until it is reprocessed.
                            "notes": [str(n) for n in raw.get("notes", [])],
                            "incomplet": raw["id"] in incomplets})
        return out

    def abandon(self) -> dict:
        """Drop the run in progress. ezvk, 2026-12-02 : « need an abort button
        in gesh » -- a 9-screen `ecrans` pass was freezing YouTube on the GPU.
        Only the CURRENT run: queued ones still follow.

        ⚠️ THE WINDOW IS FREED AT ONCE, the worker later. Measured 2026-12-02
        20:23: the abort was pressed twice while the first slice waited on
        Whisper waking up (minutes), and nothing happened -- the run only
        checks the flag between calls, and a call cannot be taken back. So
        `busy` is cleared here: the window goes idle now; the worker drops the
        run at its next progress line, writes nothing, and only then takes the
        next queued job (it clears the flag when it does)."""
        with self.lock:
            sid = self.busy
            if sid:
                self.annule.set()
                self.busy = ""
        if not sid:
            return {"ok": False, "error": "nothing is being processed"}
        self.report("abandon asked for %s" % sid)
        return {"ok": True, "session": sid}

    def reprocess(self, sid: str) -> dict:
        root = self.cfg.sessions / sid
        if not (root / "session.json").is_file():
            return {"ok": False, "error": "no such session"}
        s = models.Session.load(root)
        # A session recorded before the spoken language existed gets today's.
        if not s.langue_entree:
            s.langue_entree = self.langue_entree()
        self.jobs.put((s, None))
        return {"ok": True, "queued": True}

    # ⚠️ LE RÉSUMÉ À LA DEMANDE, PAS À CHAQUE RÉUNION. Il est retiré des étapes
    # par défaut depuis le 2026-10-20 (config.py, [pipeline]) ; ezvk, 2026-11-05 :
    # « ajouter un bouton résumer la session ». Seuls chapitrage et résumé
    # tournent, sur la transcription déjà faite -- pas de nouvelle
    # transcription -- puis les sorties, qui réécrivent la note avec le résumé.
    RESUME = ["chapter", "summarise"]

    def resumer(self, sid: str | None = None, language: str | None = None) -> dict:
        # ⚠️ REFUSÉ PENDANT UN TRAITEMENT. La séance qui se transcrit n'a pas
        # encore de tranches : « la dernière transcrite » serait alors la
        # PRÉCÉDENTE, et on résumerait la mauvaise réunion sans le dire.
        with self.lock:
            occupe = self.travail or not self.jobs.empty()
            incomplets = set(self.incomplets)
        if occupe:
            return {"ok": False, "error": "un traitement est en cours -- résumer après"}
        if sid:
            root = self.cfg.sessions / sid
            if not (root / "session.json").is_file():
                return {"ok": False, "error": "no such session"}
        else:
            root = self._derniere_transcrite()
            if root is None:
                return {"ok": False, "error": "aucune séance transcrite à résumer"}
        s = models.Session.load(root)
        if not s.segments:
            return {"ok": False, "error": "%s n'a pas de transcription" % s.id}
        # ⚠️ A PARTIAL TRANSCRIPT IS NOT SUMMARISED: the sinks that follow
        # would write a truncated note and `mp3` delete the WAVs (see noms).
        if s.id in incomplets:
            return {"ok": False, "error": "la transcription de %s est incomplète (abandon ou "
                    "échec) -- `geshtu reprocess %s` d'abord" % (s.id, s.id)}
        if language:
            s.language = language
        self.jobs.put((s, self.RESUME))
        return {"ok": True, "session": s.id, "queued": True}

    def _derniere_transcrite(self) -> "pathlib.Path | None":
        """The newest session that has a transcript. The ids are dated
        (2026-11-05_13-47), so their order is the order of the recordings; a
        recording that came out silent has no segments and is passed over."""
        if not self.cfg.sessions.is_dir():
            return None
        for d in sorted(self.cfg.sessions.iterdir(), reverse=True):
            f = d / "session.json"
            try:
                if f.is_file() and json.loads(f.read_text()).get("segments"):
                    return d
            except (OSError, ValueError, AttributeError):
                continue
        return None


def _lis(chemin: pathlib.Path) -> dict:
    try:
        return json.loads(chemin.read_text())
    except (OSError, ValueError):
        return {}


def _ecris(chemin: pathlib.Path, donnees: dict) -> None:
    """⚠️ ATOMIC. A choice file cut mid-write (a crash, a full disk) reads back
    as {} -- every remembered choice gone, without a word. Written aside,
    then renamed over: the old file or the new one, never half of one."""
    chemin.parent.mkdir(parents=True, exist_ok=True)
    tmp = chemin.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(donnees, indent=2, ensure_ascii=False))
        tmp.replace(chemin)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class Handler(socketserver.StreamRequestHandler):
    state: State

    def handle(self) -> None:
        for raw in self.rfile:
            try:
                msg = json.loads(raw)
            except ValueError:
                self._send({"ok": False, "error": "bad json"})
                continue
            try:
                self._send(self._dispatch(msg))
            # SystemExit too (Config.engine()): uncaught, it ended this
            # connection with no answer at all.
            except (Exception, SystemExit) as exc:       # noqa: BLE001
                self._send({"ok": False, "error": str(exc)})

    def _send(self, obj) -> None:
        self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
        self.wfile.flush()

    def _dispatch(self, msg: dict) -> dict:
        cmd = msg.get("cmd")
        st = self.state
        if cmd == "status":
            return st.status()
        if cmd == "targets":
            return {"ok": True, "targets": st.targets()}
        if cmd == "start":
            return st.start(msg.get("targets") or [],
                            msg.get("language") or st.language(),
                            msg.get("entree"), msg.get("locuteurs"))
        if cmd == "noms":
            return st.noms(msg.get("noms") or {}, msg.get("session"))
        if cmd == "get-entree":
            return st.get_langue_entree()
        if cmd == "set-entree":
            return st.set_langue_entree(msg.get("langue_entree", ""))
        if cmd == "traduire":
            return st.traducteur.start(msg.get("target", ""),
                                       msg.get("entree") or st.langue_entree(),
                                       msg.get("cible") or st.langue_cible())
        if cmd == "traduire-stop":
            return st.traducteur.stop()
        if cmd == "get-traducteur":
            return {"ok": True, "traducteur": st.traducteur_choisi(), "choix": st.traducteurs()}
        if cmd == "set-traducteur":
            return st.set_traducteur(msg.get("traducteur", ""))
        if cmd == "set-ecran":
            return st.set_ecran(msg.get("actif"))
        if cmd == "get-cible":
            return {"ok": True, "langue_cible": st.langue_cible()}
        if cmd == "set-cible":
            return st.set_langue_cible(msg.get("langue_cible", ""))
        if cmd == "lire":
            # No text: the latest summary. `selection`: the daemon reads the
            # primary selection itself (it has the display, see lecture.py).
            return st.lecteur.bascule(msg.get("texte"), bool(msg.get("selection")))
        if cmd == "lire-stop":
            return st.lecteur.stop()
        if cmd == "get-language":
            return {"ok": True, "language": st.language()}
        if cmd == "set-language":
            return st.set_language(msg.get("language", ""))
        if cmd == "stop":
            return st.stop()
        if cmd == "dictee":
            return st.dictee()
        if cmd == "commande":
            return st.commande()
        if cmd == "sessions":
            return {"ok": True, "sessions": st.sessions()}
        if cmd == "abandon":
            return st.abandon()
        if cmd == "reprocess":
            return st.reprocess(msg["session"])
        if cmd == "resumer":
            return st.resumer(msg.get("session"), msg.get("language"))
        if cmd == "models":
            return st.list_models()
        if cmd == "set-model":
            return st.set_model(msg["engine"], msg["model"])
        if cmd == "set-endpoint":
            return st.set_endpoint(msg["engine"], msg.get("endpoint", ""))
        if cmd == "serveurs":
            if msg.get("action") == "arret":
                arretes = serveur.GESTION.arrete_tout(msg.get("pourquoi") or "asked")
                return {"ok": True, "arretes": arretes}
            return {"ok": True, "serveurs": serveur.GESTION.etat()}
        if cmd == "ping":
            return {"ok": True}
        return {"ok": False, "error": "unknown command %r" % cmd}


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def _suivi(root) -> dict:
    from geshtu.builtin import pipewire
    return pipewire.suivi(root)


def main() -> int:
    cfg = config.load()
    cfg.sessions.mkdir(parents=True, exist_ok=True)
    path = socket_path()
    # ⚠️ A stale socket after a crash makes bind() fail with EADDRINUSE and the
    # daemon looks broken when nothing is wrong. Probe it, then clear it.
    if path.exists():
        import socket as _s
        probe = _s.socket(_s.AF_UNIX, _s.SOCK_STREAM)
        try:
            probe.connect(str(path))
            probe.close()
            print("geshtu: a daemon is already listening on %s" % path)
            return 1
        except OSError:
            path.unlink()
    Handler.state = State(cfg)
    with Server(str(path), Handler) as server:
        os.chmod(path, 0o600)
        print("geshtu daemon on %s" % path, flush=True)
        # ⚠️ SIGTERM IS HOW SYSTEMD STOPS US (every deploy, every restart), and
        # without a handler Python dies on the spot: a live translation kept its
        # source lowered and its pw-record running. shutdown() must come from
        # another thread than serve_forever's.
        import signal as _signal
        _signal.signal(_signal.SIGTERM, lambda *_: threading.Thread(
            target=server.shutdown, daemon=True).start())
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            Handler.state.arrete_en_cours()
            Handler.state.traducteur.stop()
            serveur.GESTION.arrete_tout("daemon stopping")
    path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
