"""The window. It drives the daemon and shows what the daemon says.

⚠️ IT HOLDS NO STATE OF ITS OWN. Everything comes from `status` every three
seconds, so a recording started from the tray, the keyboard or a terminal
shows up here, and one stopped elsewhere stops showing. The previous
generation of this tool recomputed status in each client, and when that
computation broke every interface went blank at once while the recording was
perfectly fine — a failure in the display is the worst place to have one,
because it makes healthy work look dead.
"""
from __future__ import annotations

import threading
import time

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gio   # noqa: E402
from gi.repository import GLib  # noqa: E402
from gi.repository import Gtk   # noqa: E402

# Not imported as `etat`: apply() has a local `etat` (the reading's).
from geshtu import etat as etat_demon  # noqa: E402
from geshtu import client       # noqa: E402
from geshtu.client import hms   # noqa: E402


def call(msg: dict, timeout: float = 30) -> dict:
    """A request from a button or a menu, on the GTK thread.

    ⚠️ BOUNDED, AND NEVER RAISES. Without a timeout a stuck daemon froze the
    window for good; an unreachable one raised out of the handler. Its error
    comes back as any refusal does, and the handlers already log those.
    """
    try:
        return client.call(msg, timeout=timeout)
    except client.DemonSansReponse:
        # Not « unreachable »: the action may be running (a model loading).
        return {"ok": False, "error": "pas de réponse du démon en %d s -- l'action "
                "continue peut-être de son côté" % timeout}
    except client.DemonInjoignable as exc:
        return {"ok": False, "error": "démon injoignable -- %s" % exc}

# Streams first, because that is what one actually picks; the two fallbacks
# after, because they are what one falls back to.

class Window(Gtk.ApplicationWindow):

    def __init__(self, app):
        super().__init__(application=app, title="geshtu")
        self.set_default_size(620, 620)
        self.busy = False
        self.recording = False
        # What the daemon says the main button does (geshtu/etat.py).
        self.action = "start"
        self.traduction_active = False
        self.en_vol = False
        self.recharge = False          # charge_traducteurs() is rebuilding the menu
        self.reglage_relu = False      # montre_reglages() is setting the menus
        self.traducteurs_essai = 0.0

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, "set_margin_" + side)(14)
        self.set_child(box)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.state = Gtk.Label(label="…", xalign=0, hexpand=True)
        head.append(self.state)
        refresh = Gtk.Button(icon_name="view-refresh-symbolic")
        refresh.set_tooltip_text("Re-read what is playing")
        refresh.connect("clicked", lambda *_: self.reload(manuel=True))
        head.append(refresh)
        self.bouton_sources = refresh
        # ⚠️ AN EXPLICIT WAY OUT. mango draws no title bar, so the window had no
        # close button, and geshtu is a single-instance Gtk.Application: what
        # looked like closing it left it running, and "reopening" only raised
        # the same instance with its old state. ezvk: « on peut pas quit ».
        # Button + Ctrl+Q / Ctrl+W (see main()); the daemon is not affected.
        quitter = Gtk.Button(icon_name="application-exit-symbolic")
        quitter.set_tooltip_text("Quit the window (Ctrl+Q) -- the daemon keeps running")
        quitter.connect("clicked", lambda *_: app.quit())
        head.append(quitter)
        box.append(head)

        # ---- sources -------------------------------------------------
        #
        # ⚠️ UN SEUL CHOIX, ET LE MICRO A PART. La premiere version cochait
        # librement plusieurs lignes ; ezvk : « source selection should not be
        # a checkmark but a list with a unique selectable choice ». Il a
        # raison : on enregistre UNE source, et la question « est-ce que ma
        # voix y va aussi » n en est pas une deuxieme du meme genre. Les
        # melanger fait une liste ou deux decisions differentes se ressemblent.
        #
        # ⚠️ ET UN MENU DÉROULANT, PLUS UNE LISTE. ezvk, 2026-09-27 : « le
        # sélecteur d'audio ça doit être un menu déroulant pas une liste
        # d'entrées », « ça fait de la place pour la fenêtre de transcript ».
        # La place gagnée va aux sous-titres de la traduction en direct.
        self.rows: list[dict] = []
        src = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        src.append(Gtk.Label(label="Source", xalign=0))
        self.sources_menu = Gtk.DropDown(model=Gtk.StringList.new(["…"]), hexpand=True)
        # Le choix de l'utilisateur, gardé à part du menu : reload() reconstruit
        # le menu, il ne doit jamais le décider à sa place (voir reload()).
        self.choix: dict | None = None
        self.en_reload = False
        self.lecture_sources = False
        self.textes_menu: list[str] | None = None
        self.sources_menu.connect("notify::selected", self.on_source_choisie)
        src.append(self.sources_menu)
        box.append(src)

        # ---- qui parle -------------------------------------------------
        # ⚠️ LE NOMBRE DE LOCUTEURS, PAR RÉUNION. ezvk, 2026-10-20 : « on était
        # 3 locuteurs » sur une réunion que `speakers = 4` (fixé dans la
        # config) avait coupée en quatre ; sans nombre du tout, le seuil seul en
        # trouvait 11. 0 = celui de la config.
        qui = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        qui.append(Gtk.Label(label="Locuteurs", xalign=0))
        # One status for everything read at opening; a dead daemon gives
        # defaults here, and the first tick() says « injoignable ».
        debut = call({"cmd": "status"}, timeout=5)
        # ⚠️ ONE FAILURE AT OPENING IS ENOUGH: with a frozen daemon, each of
        # the reads below waited its own timeout on the GTK thread -- 125 s
        # before the window appeared (measured). Defaults, and tick() says it.
        self.demon_ok = debut.get("ok") is not False
        defaut = int(debut.get("locuteurs_defaut") or 0)
        self.locuteurs = Gtk.SpinButton.new_with_range(0, 12, 1)
        self.locuteurs.set_value(defaut)
        self.locuteurs.set_tooltip_text("how many people speak -- 0 = the config's value")
        qui.append(self.locuteurs)
        # Les noms : « 1=Régis, 2=Jocelyn, 3=PM ». Pendant l'enregistrement ils
        # ne nomment QUE le direct (sa numérotation n'est pas celle de la note) ;
        # après, ils réécrivent la note du dernier enregistrement, d'après elle.
        self.noms = Gtk.Entry(hexpand=True)
        self.noms.set_placeholder_text("noms : 1=Régis, 2=Jocelyn, 3=PM")
        self.noms.connect("activate", self.on_noms)
        qui.append(self.noms)
        nommer = Gtk.Button(label="Nommer")
        nommer.connect("clicked", self.on_noms)
        qui.append(nommer)
        # ezvk, 2026-12-02 : « un bouton screen capture on/off ». Off: no
        # screen kept, so the vision model (LFM) is never loaded on the GPU.
        qui.append(Gtk.Label(label="Écran", xalign=0))
        self.ecran = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.ecran.set_active(bool(debut.get("ecran")))
        self.ecran.set_tooltip_text(
            "Garder l'écran partagé à chaque changement, puis le lire avec le modèle "
            "de vision (LFM, GPU) -- pour le prochain enregistrement")
        self.ecran.connect("notify::active", self.set_ecran)
        qui.append(self.ecran)
        box.append(qui)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        # The SPOKEN language, separate from the summary's -- Whisper on OVMS
        # does not detect it per request (engines.transcribe()).
        row.append(Gtk.Label(label="Audio en", xalign=0))
        # ezvk, 2026-09-28 : « comme langue de source audio rajoute russe
        # chinois japonais ». Whisper les transcrit ; chacun dans sa langue.
        self.entrees = ["fr", "en", "ru", "zh", "ja"]
        self.entree = Gtk.DropDown(model=Gtk.StringList.new(
            ["français", "anglais", "russe", "chinois", "japonais"]))
        e = self.lis({"cmd": "get-entree"}).get("langue_entree", "fr")
        if e in self.entrees:
            self.entree.set_selected(self.entrees.index(e))
        self.entree.connect("notify::selected", self.set_entree)
        row.append(self.entree)
        row.append(Gtk.Label(label="Résumé en", xalign=0))
        self.lang = Gtk.DropDown(model=Gtk.StringList.new(["anglais", "français"]))
        # ⚠️ READ FROM THE DAEMON, WRITTEN BACK ON CHANGE: the drop-down used to
        # come up on "english" at every launch, whatever was chosen last time.
        courante = self.lis({"cmd": "get-language"}).get("language", "fr")
        self.lang.set_selected(0 if courante == "en" else 1)
        self.lang.connect("notify::selected", self.set_language)
        row.append(self.lang)
        row.append(Gtk.Label(label="Traduire vers", xalign=0))
        self.cibles = ["fr", "en", "es", "it", "pt"]
        self.cible = Gtk.DropDown(model=Gtk.StringList.new(
            ["français", "anglais", "espagnol", "italien", "portugais"]))
        c = self.lis({"cmd": "get-cible"}).get("langue_cible", "fr")
        if c in self.cibles:
            self.cible.set_selected(self.cibles.index(c))
        self.cible.connect("notify::selected", self.set_cible)
        row.append(self.cible)
        box.append(row)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.button = Gtk.Button(label="Start recording", hexpand=True)
        self.button.add_css_class("suggested-action")
        self.button.set_size_request(-1, 46)
        self.button.connect("clicked", self.toggle)
        actions.append(self.button)
        self.openfile = Gtk.Button(label="Open a recording…")
        self.openfile.set_tooltip_text(
            "Transcribe a file that already exists")
        self.openfile.connect("clicked", self.open_file)
        actions.append(self.openfile)
        # ezvk, 2026-11-05 : « ajouter un bouton résumer la session ». Le
        # résumé n'est plus une étape par défaut (config.py, [pipeline]).
        self.resumer = Gtk.Button(label="📝 Résumer la séance")
        self.resumer.set_tooltip_text(
            "Chapitres et résumé de la dernière séance transcrite, dans la langue "
            "choisie -- sans retranscrire ; la note est réécrite avec le résumé")
        self.resumer.connect("clicked", self.on_resumer)
        actions.append(self.resumer)
        # ezvk, 2026-12-02 : « need an abort button in gesh ». Active only while
        # a run is processed; the tray's middle click still waits (etat.py), so
        # an abort is never one stray click away.
        self.abandonner = Gtk.Button(label="⏹ Abandonner")
        self.abandonner.add_css_class("destructive-action")
        self.abandonner.set_tooltip_text(
            "Arrête le traitement en cours à la prochaine tranche ou au prochain "
            "écran ; rien n'est écrit, l'audio est gardé")
        self.abandonner.connect("clicked", self.on_abandonner)
        self.abandonner.set_sensitive(False)
        actions.append(self.abandonner)
        box.append(actions)

        # ---- read the latest summary aloud (geshtu/lecture.py) ----------
        lire = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lire = Gtk.Button(label="▶ Lire le dernier résumé", hexpand=True)
        self.lire.set_tooltip_text("Kokoro, sur le NPU -- lecture / pause / reprise")
        self.lire.connect("clicked", self.lire_bascule)
        lire.append(self.lire)
        # ezvk, 2026-10-17 : « lire le texte sélectionné ». Same daemon command
        # as Super+Shift+V; the daemon reads the primary selection itself.
        self.lire_sel = Gtk.Button(label="🔊 Lire la sélection")
        self.lire_sel.set_tooltip_text(
            "Le texte sélectionné dans n'importe quelle fenêtre (sinon le presse-papier) "
            "-- Super+Shift+V au clavier")
        self.lire_sel.connect("clicked", self.lire_selection)
        lire.append(self.lire_sel)
        self.lire_stop = Gtk.Button(icon_name="media-playback-stop-symbolic")
        self.lire_stop.set_tooltip_text("Arrêter la lecture")
        self.lire_stop.connect("clicked", self.lire_arret)
        lire.append(self.lire_stop)
        box.append(lire)

        # ---- live translation (geshtu/traduction.py) ------------------
        self.traduire = Gtk.Button(label="🌐 Traduire en direct")
        self.traduire.set_tooltip_text(
            "La source choisie, de « Audio en » vers « Traduire vers » : "
            "sous-titres ici, voix Kokoro dans le casque")
        self.traduire.connect("clicked", self.traduire_bascule)
        rangee = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.traduire.set_hexpand(True)
        rangee.append(self.traduire)
        rangee.append(Gtk.Label(label="Traducteur", xalign=0))
        self.traducteurs = ["—"]
        self.traducteur = Gtk.DropDown(model=Gtk.StringList.new(self.traducteurs))
        self.charge_traducteurs()
        self.traducteur.set_tooltip_text(
            "npu : Qwen3-8B sur le NPU d'utu, chargé à la demande (hors ligne aussi) ; "
            "ishtar : Gemma, plus rapide, sur le tailnet")
        self.traducteur.connect("notify::selected", self.set_traducteur)
        rangee.append(self.traducteur)
        box.append(rangee)
        self.sous_titres = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.sous_titres.set_left_margin(8)
        self.sous_titres.set_right_margin(8)
        haut = Gtk.ScrolledWindow(vexpand=True, child=self.sous_titres)
        haut.add_css_class("frame")
        box.append(haut)
        self.zone_st = haut
        # What the subtitle zone last drew: a signature, not a count (see apply()).
        self.vu: tuple | int = (0,)
        self.vu_direct: tuple | None = None

        # ---- engines -------------------------------------------------
        #
        # Folded away because it is not part of recording, but present
        # because which model is loaded changes under you.
        self.engines = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        exp = Gtk.Expander(label="Engines", child=self.engines)
        self.engines_exp = exp
        box.append(exp)
        exp.connect("notify::expanded", self.on_engines)

        self.view = Gtk.TextView(editable=False, monospace=True,
                                 wrap_mode=Gtk.WrapMode.WORD_CHAR)
        low = Gtk.ScrolledWindow(child=self.view)
        low.set_size_request(-1, 150)
        low.add_css_class("frame")
        box.append(low)
        # ⚠️ ONE NAMED MARK, MOVED. An anonymous mark per log line was never
        # freed: an hour of translation piled up thousands of them.
        buf = self.view.get_buffer()
        self.fin_log = buf.create_mark("fin", buf.get_end_iter(), False)
        self.log_demon: list[str] = []

        self.reload()
        GLib.timeout_add(1000, self.tick)
        GLib.timeout_add_seconds(5, self.auto_reload)
        self.connect("notify::is-active", self.au_premier_plan)

    # ------------------------------------------------------------- helpers
    def lis(self, msg: dict) -> dict:
        """A read at opening or on refresh: 5 s, and nothing at all once the
        daemon failed to answer `status` at opening."""
        if not getattr(self, "demon_ok", True):
            return {"ok": False}
        return call(msg, timeout=5)

    def log(self, text: str) -> None:
        buf = self.view.get_buffer()
        buf.insert(buf.get_end_iter(), text.rstrip() + "\n")
        buf.move_mark(self.fin_log, buf.get_end_iter())
        self.view.scroll_to_mark(self.fin_log, 0, False, 0, 0)

    def redessine_st(self, texte: str) -> None:
        """New subtitles. ⚠️ THE BOTTOM IS FOLLOWED ONLY IF ONE WAS THERE: going
        back up to re-read a sentence during a recording used to be undone at
        the next word. Otherwise the reading position is put back once the
        new text is laid out."""
        adj = self.zone_st.get_vadjustment()
        en_bas = adj.get_value() + adj.get_page_size() >= adj.get_upper() - 4
        garde = adj.get_value()
        self.sous_titres.get_buffer().set_text(texte)

        # ⚠️ PLACED AFTER LAYOUT, NOT RIGHT AWAY: scrolled to a mark at once,
        # the view went to a height estimated before the new lines were
        # measured (measured under broadway: 170 of 2114 px).
        def place():
            adj.set_value(adj.get_upper() - adj.get_page_size() if en_bas else garde)
            return False
        GLib.idle_add(place)

    def reload(self, manuel: bool = False) -> None:
        """Re-read what can be recorded, off the GTK thread: `targets` asks
        PipeWire (0.3 to 0.6 s on utu, 2026-12-09). `manuel` = ⟳ was
        clicked, and a failure is then said."""
        if self.lecture_sources:
            return
        self.lecture_sources = True

        def work():
            GLib.idle_add(self.menu, call({"cmd": "targets"}, timeout=10), manuel)
        threading.Thread(target=work, daemon=True).start()

    def auto_reload(self) -> bool:
        # ⚠️ AN APPLICATION STREAM EXISTS ONLY WHILE IT PLAYS: a visio started
        # after the window opened was never offered until ⟳. Re-read every
        # 5 s and when the window comes back to the front -- never during a
        # recording or a translation, whose source is locked anyway.
        if not (self.recording or self.traduction_active):
            self.reload()
        return True

    def menu(self, r, manuel: bool = False) -> bool:
        self.lecture_sources = False
        if manuel and r.get("ok") is False:
            # The automatic re-read stays quiet (tick() already says the
            # daemon is unreachable); a click gets its answer.
            self.log("sources : %s" % r.get("error", "lecture impossible"))
        self._menu(r)
        return False

    def _menu(self, r) -> None:
        # ⚠️ A FAILED `targets` IS NOT « NOTHING PLAYS »: read as an empty
        # list, it marked the chosen source absent while it played -- every
        # 5 s once the daemon froze. The menu stays as it was.
        if r.get("ok") is False:
            return
        # ⚠️ LE MICRO EST UNE LIGNE COMME LES AUTRES. Il a ete une case a
        # cocher separee ; ezvk : « checkbox also record my mic is useless as
        # your voice is reflected in main rendered/recorded stream ». Vrai
        # d un jeu ou d une capture de la sortie systeme. Dans une visio
        # navigateur en revanche le flux de l onglet porte la voix des AUTRES
        # -- la sienne part vers eux -- donc la source reste offerte, en un
        # clic, au lieu d etre une seconde question posee a part.
        #
        # ⚠️ ET LE CHOIX UNIQUE REND L ECHO IMPOSSIBLE, ce qui vaut mieux que
        # de le documenter. ezvk : « it may even make an echo ». Melanger le
        # micro a un flux qui porte deja la voix la double avec un leger
        # decalage : ce n est pas qu un desagrement a l oreille, l ASR repete
        # ou bafouille sur les passages doubles. On ne peut plus cocher les
        # deux, donc le cas ne se presente plus.
        #
        # ⚠️ ET LE MENU NE RETOMBE JAMAIS TOUT SEUL SUR LE MICRO. Il le faisait
        # deux fois : à l'ouverture (ligne 0 = « My microphone ») et à chaque
        # rafraîchissement où la source choisie avait disparu -- un flux
        # d'application n'existe que pendant qu'il joue, une pause suffisait.
        # ezvk, 2026-10-20 : micro en sourdine à cause de l'écho, « le mic est
        # sélectionné par défaut dans geshtu et je ne peux pas le retirer des
        # inputs ». Désormais : par défaut la sortie système ; une source choisie
        # qui disparaît RESTE choisie, marquée absente ; le micro seulement si on
        # le choisit.
        self.rows = list(r.get("targets", []))
        cle = self.choix["key"] if self.choix else None
        if cle and not any(t["key"] == cle for t in self.rows):
            self.rows.insert(0, dict(self.choix, absent=True))
        textes = []
        for t in self.rows:
            if t.get("absent"):
                textes.append(("⏸ %s — absent, attend qu'il rejoue" % t["label"])[:90])
            elif t["kind"] == "app":
                textes.append(("%s — %s" % (t["label"], t["detail"] or t["label"]))[:90])
            else:
                textes.append(("%s — %s" % (t["label"], t["detail"]))[:90])
        # Nothing new: the menu is left alone, open or not.
        if textes == self.textes_menu:
            return
        self.textes_menu = textes
        self.en_reload = True
        try:
            self.sources_menu.set_model(Gtk.StringList.new(
                textes or ["rien ne joue — un flux n'existe que pendant qu'il joue"]))
            voulu = cle or "default:output"
            for i, t in enumerate(self.rows):
                if t["key"] == voulu:
                    self.sources_menu.set_selected(i)
                    return
            # Ni le choix ni la sortie système (liste vide ou démon muet) :
            # la première ligne qui n'est PAS le micro, sinon rien.
            for i, t in enumerate(self.rows):
                if t["kind"] != "mic":
                    self.sources_menu.set_selected(i)
                    return
            self.sources_menu.set_selected(Gtk.INVALID_LIST_POSITION)
        finally:
            self.en_reload = False

    def on_source_choisie(self, _drop, _param) -> None:
        if self.en_reload:
            return
        i = self.sources_menu.get_selected()
        if 0 <= i < len(self.rows):
            self.choix = {k: v for k, v in self.rows[i].items() if k != "absent"}

    def on_noms(self, *_args) -> None:
        noms = {}
        for morceau in self.noms.get_text().split(","):
            if "=" not in morceau:
                continue
            num, nom = morceau.split("=", 1)
            num = num.strip().lower().removeprefix("speaker").strip()
            if num.isdigit() and nom.strip():
                noms["Speaker %d" % int(num)] = nom.strip()
        if not noms:
            self.log("noms : écrire par exemple 1=Régis, 2=Jocelyn, 3=PM")
            return
        r = call({"cmd": "noms", "noms": noms})
        self.log(r.get("error") or ("noms%s : %s" % (
            " (direct seulement -- renommer la note une fois écrite)" if r.get("direct") else "",
            ", ".join("%s = %s" % kv for kv in sorted(r.get("noms", {}).items())))))

    def selected_key(self) -> str | None:
        if not self.rows:
            return None
        i = self.sources_menu.get_selected()
        return self.rows[i]["key"] if 0 <= i < len(self.rows) else None

    # ------------------------------------------------------------- engines
    def on_engines(self, expander, _param) -> None:
        if not expander.get_expanded():
            return
        child = self.engines.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.engines.remove(child)
            child = nxt
        r = call({"cmd": "models"})
        for name, row in r.get("engines", {}).items():
            # The server, editable: Enter probes it and keeps it, an empty
            # field goes back to the config (Jan, a test box...).
            adresse = Gtk.Entry(text=row.get("endpoint", ""), hexpand=True)
            adresse.set_placeholder_text(row.get("configured", ""))
            adresse.set_tooltip_text("server for %s -- e.g. localhost:1337 "
                                     "(Jan); empty = %s"
                                     % (name, row.get("configured", "")))
            adresse.connect("activate", self.set_endpoint, name)
            self.engines.append(adresse)
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            # "declared" plutot que le seul nom : le champ peut mentir.
            tag = Gtk.Label(label="%s (%s declared)" % (name, row["device"]),
                            xalign=0)
            line.append(tag)
            if row.get("error"):
                warn = Gtk.Label(label="unreachable", xalign=0)
                warn.add_css_class("error")
                line.append(warn)
                self.engines.append(line)
                continue
            names = [m["name"] for m in row.get("available", [])]
            drop = Gtk.DropDown(model=Gtk.StringList.new(names or ["—"]),
                                hexpand=True)
            if row["current"] in names:
                drop.set_selected(names.index(row["current"]))
            drop.connect("notify::selected", self.set_model, name, names)
            line.append(drop)
            self.engines.append(line)

    def set_endpoint(self, entry, engine) -> None:
        r = call({"cmd": "set-endpoint", "engine": engine,
                  "endpoint": entry.get_text()})
        self.log(r.get("error") or ("%s -> %s (model %s)"
                                    % (engine, r["endpoint"], r["model"])))
        if r.get("ok"):
            # The model list belongs to the server: rebuild it.
            self.on_engines(self.engines_exp, None)

    def set_model(self, drop, _param, engine, names) -> None:
        i = drop.get_selected()
        if not 0 <= i < len(names):
            return
        r = call({"cmd": "set-model", "engine": engine, "model": names[i]})
        self.log(r.get("error") or ("%s -> %s" % (engine, names[i])))

    # ------------------------------------------------------------- actions
    def toggle(self, _button) -> None:
        # ⚠️ THE DAEMON DECIDES WHAT THIS BUTTON DOES (geshtu/etat.py). Worked
        # out here, it once started a meeting during a dictation, and refused
        # to stop a recording while the previous one was being processed.
        if self.action in ("stop", "discard"):
            self.stop()
        elif self.action == "start":
            self.start()

    def start(self) -> None:
        key = self.selected_key()
        if key is None:
            self.log("pick a source")
            return
        # ⚠️ NO LANGUAGE SENT: the daemon applies the remembered one, which the
        # menu writes on change. Sending the menu's value again imposed a stale
        # one after `geshtu lang en` in a terminal.
        r = call({"cmd": "start", "targets": [key],
                  "locuteurs": int(self.locuteurs.get_value()) or None})
        self.log(r.get("error") or ("recording %s" % r.get("session")))
        self.tick()

    def au_premier_plan(self, *_args) -> None:
        if self.is_active():
            self.auto_reload()
            self.relis_reglages()

    def relis_reglages(self) -> None:
        """⚠️ UNTIL `status` CARRIES THE LANGUAGES: the menus were read once at
        opening, so after `geshtu lang en` in a terminal the window still
        showed « français » while Start went out in English -- and a window
        opened while the daemon was down kept its defaults for good. Read
        again when the window comes back to the front and when the daemon
        first answers, off the GTK thread."""
        def work():
            lu = {c: self.lis({"cmd": c}) for c in ("get-language", "get-entree", "get-cible")}
            GLib.idle_add(self.montre_reglages, lu)
        threading.Thread(target=work, daemon=True).start()

    def montre_reglages(self, lu: dict) -> bool:
        self.reglage_relu = True           # shown, not chosen: nothing to save
        try:
            langue = lu["get-language"].get("language")
            if langue in ("en", "fr"):
                self.lang.set_selected(0 if langue == "en" else 1)
            e = lu["get-entree"].get("langue_entree")
            if e in self.entrees:
                self.entree.set_selected(self.entrees.index(e))
            c = lu["get-cible"].get("langue_cible")
            if c in self.cibles:
                self.cible.set_selected(self.cibles.index(c))
        finally:
            self.reglage_relu = False
        return False

    def set_language(self, _drop, _param) -> None:
        if self.reglage_relu:
            return
        r = call({"cmd": "set-language", "language": self.lang_code()})
        self.log(r.get("error") or ("summary in %s from now on" % r["language"]))

    def set_entree(self, _drop, _param) -> None:
        if self.reglage_relu:
            return
        i = self.entree.get_selected()
        if not 0 <= i < len(self.entrees):
            return
        r = call({"cmd": "set-entree", "langue_entree": self.entrees[i]})
        self.log(r.get("error") or ("audio en %s from now on" % r["langue_entree"]))

    def charge_traducteurs(self) -> None:
        # ⚠️ RE-ASKED UNTIL THE DAEMON ANSWERS. A window opened while the daemon
        # was restarting got nothing and kept a lone "—" for good -- ezvk: « y a
        # pas le toggle translate ish / local ». apply() calls this again while
        # the list is still empty.
        tr = self.lis({"cmd": "get-traducteur"})
        choix = tr.get("choix") or []
        if not choix:
            return
        self.traducteurs = choix
        self.recharge = True          # a reload is not a choice: do not save it
        self.traducteur.set_model(Gtk.StringList.new(choix))
        if tr.get("traducteur") in choix:
            self.traducteur.set_selected(choix.index(tr["traducteur"]))
        self.recharge = False

    def set_traducteur(self, _drop, _param) -> None:
        if self.recharge:
            return
        i = self.traducteur.get_selected()
        if not 0 <= i < len(self.traducteurs):
            return
        r = call({"cmd": "set-traducteur", "traducteur": self.traducteurs[i]})
        self.log(r.get("error") or ("traducteur : %s" % r["traducteur"]))

    def set_ecran(self, switch, _param) -> None:
        r = call({"cmd": "set-ecran", "actif": switch.get_active()})
        self.log(r.get("error") or ("capture d'écran %s"
                                    % ("activée" if r["ecran"] else "coupée")))

    def set_cible(self, _drop, _param) -> None:
        if self.reglage_relu:
            return
        i = self.cible.get_selected()
        if not 0 <= i < len(self.cibles):
            return
        r = call({"cmd": "set-cible", "langue_cible": self.cibles[i]})
        self.log(r.get("error") or ("traduction vers %s" % r["langue_cible"]))

    def traduire_bascule(self, _button) -> None:
        if self.traduction_active:
            call({"cmd": "traduire-stop"})
        else:
            key = self.selected_key()
            if key is None:
                self.log("choisis une source")
                return
            r = call({"cmd": "traduire", "target": key})
            if not r.get("ok"):
                self.log(r.get("error", "traduction impossible"))
            elif not r.get("voix"):
                self.log("sortie système ou micro : sous-titres seulement (la voix se "
                         "retraduirait elle-même en boucle)")
        self.tick()

    def lire_bascule(self, _button) -> None:
        r = call({"cmd": "lire"})
        if not r.get("ok"):
            self.log(r.get("error", "lecture impossible"))
        self.tick()

    def lire_selection(self, _button) -> None:
        r = call({"cmd": "lire", "selection": True})
        if not r.get("ok"):
            self.log(r.get("error", "lecture impossible"))
        self.tick()

    def lire_arret(self, _button) -> None:
        call({"cmd": "lire-stop"})
        self.tick()

    def on_abandonner(self, _button) -> None:
        r = call({"cmd": "abandon"})
        self.log(r.get("error") or "abandon de %s demandé" % r.get("session"))
        self.tick()

    def on_resumer(self, _button) -> None:
        # The remembered language, asked now: `resumer` without one keeps the
        # session's, and the menu may be stale (changed from a terminal).
        lu = call({"cmd": "get-language"}, timeout=5)
        if not lu.get("ok"):
            # Without it `resumer` would quietly keep the session's language.
            self.log(lu.get("error") or "langue du résumé illisible")
            return
        r = call({"cmd": "resumer", "language": lu.get("language")})
        self.log(r.get("error") or "résumé de %s en file" % r.get("session"))
        self.tick()

    def lang_code(self) -> str:
        return "en" if self.lang.get_selected() == 0 else "fr"

    def open_file(self, _button) -> None:
        """Run the same chain on something already recorded.

        ⚠️ IT IS A START FOLLOWED AT ONCE BY A STOP, not a separate path. A
        file has nothing to capture, so the only honest way to keep one code
        path is to let the pipeline see it as a session that is already over.
        A second path would double the number of places a recording can end
        up empty without anyone noticing.
        """
        dialog = Gtk.FileDialog(title="Open a recording")

        def chosen(dlg, res):
            try:
                gfile = dlg.open_finish(res)
            except Exception:                            # noqa: BLE001
                return                                   # cancelled
            path = gfile.get_path()
            if not path:
                return
            r = call({"cmd": "start", "targets": ["file:" + path],
                      "locuteurs": int(self.locuteurs.get_value()) or None})
            if not r.get("ok"):
                self.log(r.get("error", "could not open it"))
                return
            self.log("reading %s" % path)
            self.log(call({"cmd": "stop"}).get("error") or "queued for the accelerator")
            self.tick()

        dialog.open(self, None, chosen)

    def stop(self) -> None:
        """⚠️ The daemon queues the processing and answers at once, so there is
        nothing to wait for here. That is the whole reason it exists: the
        window can be closed while an hour of audio is being transcribed."""
        r = call({"cmd": "stop"})
        if r.get("discarded"):
            self.log("%s arrêtée, rien transcrit" % r.get("session"))
        else:
            self.log(r.get("error") or ("stopped %s" % r.get("session")))
        self.tick()

    # ---------------------------------------------------------------- state
    def style(self, classe: str | None) -> None:
        for c in ("suggested-action", "destructive-action"):
            self.button.remove_css_class(c)
        if classe:
            self.button.add_css_class(classe)

    def tick(self) -> bool:
        # One status in flight at a time: a slow daemon used to pile up one
        # thread per second.
        if self.en_vol:
            return True
        self.en_vol = True

        def work():
            try:
                r = client.call({"cmd": "status"}, timeout=5)
            except client.DemonInjoignable as exc:
                r = {"injoignable": str(exc)}
            GLib.idle_add(self.apply, r)
        threading.Thread(target=work, daemon=True).start()
        return True

    def apply(self, r) -> bool:
        self.en_vol = False
        if "injoignable" in r:
            # ⚠️ SAID, NOT GUESSED: no answer is not « idle ».
            self.state.set_text("démon injoignable -- %s" % r["injoignable"])
            for w in (self.button, self.openfile, self.resumer, self.abandonner,
                      self.traduire, self.lire, self.lire_sel, self.lire_stop):
                w.set_sensitive(False)
            return False
        if not self.demon_ok:
            # Opened without a daemon: its menus hold defaults, not its choices.
            self.demon_ok = True
            self.relis_reglages()
        mode, self.action = etat_demon.depuis(r)
        self.recording = mode == "recording"
        self.busy = bool(r.get("processing"))
        if mode == "recording":
            self.state.set_text("recording %s   %s%s"
                                % (r["recording"], hms(r.get("duration", 0)),
                                   # The watcher lost the stream: what is
                                   # recorded now is silence (perdu.log).
                                   "   ⚠ flux perdu : silence enregistré"
                                   if r.get("source_perdue") else ""))
            self.button.set_label("Stop and transcribe")
            self.style("destructive-action")
        elif mode in ("dictating", "commanding"):
            self.state.set_text("dictée en cours" if mode == "dictating" else "commande en cours")
            self.button.set_label("Arrêter sans transcrire")
            self.style("destructive-action")
        elif mode == "processing":
            self.state.set_text("processing %s on the accelerator" % r["processing"])
            self.button.set_label("working…")
            # Was left red from the recording just stopped.
            self.style(None)
        else:
            self.state.set_text("idle")
            self.button.set_label("Start recording")
            self.style("suggested-action")
        self.button.set_sensitive(self.action != "wait")
        self.openfile.set_sensitive(not self.busy and not self.recording)
        self.resumer.set_sensitive(not self.busy and not self.recording)
        self.abandonner.set_sensitive(self.busy)
        # Read at start(): switching mid-recording would change nothing, so
        # the switch says so by being locked until the recording ends.
        self.ecran.set_sensitive(not self.recording)
        tr = r.get("traduction") or {}
        self.traduction_active = tr.get("etat") == "running"
        # Asked again while the daemon offers none -- every 30 s, not on the
        # GTK thread every second.
        if self.traducteurs == ["—"] and time.monotonic() - self.traducteurs_essai > 30:
            self.traducteurs_essai = time.monotonic()
            self.charge_traducteurs()
        self.sources_menu.set_sensitive(not self.recording and not self.traduction_active)
        self.traduire.set_label("⏹ Arrêter la traduction" if self.traduction_active
                                else "🌐 Traduire en direct")
        # A running translation can always be stopped, whatever else happens
        # (a summary queued from the CLI used to grey this button out).
        self.traduire.set_sensitive(self.traduction_active
                                    or not (self.recording or self.busy))
        # ⚠️ LA TRANSCRIPTION EN DIRECT D'UN ENREGISTREMENT, en blocs par
        # locuteur (direct.py). ezvk : « je souhaite voir la transcription en
        # temps réel dans la fenêtre », « on tranche par locuteur ». Elle prend
        # la zone des sous-titres pendant l'enregistrement et y reste ensuite,
        # jusqu'à une traduction ou un nouvel enregistrement.
        blocs = (r.get("direct") or {}).get("blocs") or []
        if blocs and not self.traduction_active:
            # The speakers too: « Nommer » during a recording renames blocks
            # that are already there (direct._blocs applies the names).
            signe = (len(blocs), blocs[-1]["debut"], len(blocs[-1]["texte"]),
                     tuple(b["qui"] for b in blocs))
            if signe != self.vu_direct:
                self.redessine_st("\n\n".join(
                    "%s — %s\n%s" % (b["qui"], b["debut"], b["texte"]) for b in blocs))
                self.vu_direct = signe
                self.vu = -1          # la traduction redessinera quand elle reprendra la zone
        lignes = tr.get("lignes") or []
        # ⚠️ A SIGNATURE, NOT THE COUNT: the daemon sends its last 40 lines
        # only (traduction.py), so from the 40th sentence on the count no
        # longer changed and the subtitles stopped.
        signe_tr = ((len(lignes), lignes[-1]["quand"], lignes[-1]["traduction"])
                    if lignes else (0,))
        if not (blocs and not self.traduction_active) and signe_tr != self.vu:
            # ⚠️ LA TRADUCTION SEULE. ezvk : « il met les deux langues dans le
            # transcript ». L'original ne revient que si la traduction a échoué,
            # pour ne pas perdre la phrase.
            self.redessine_st("\n".join(
                "%s  %s" % (l["quand"], l["traduction"] or "(%s)" % l["original"])
                for l in lignes))
            self.vu = signe_tr
        lec = r.get("lecture") or {}
        etat = lec.get("etat", "idle")
        self.lire.set_label({
            "preparing": "… préparation de la lecture",
            "playing": "⏸ Pause",
            "paused": "▶ Reprendre",
        }.get(etat, "▶ Lire le dernier résumé"))
        self.lire.set_sensitive(etat != "preparing")
        self.lire_sel.set_sensitive(etat != "preparing")
        if etat in ("playing", "paused") and lec.get("session") == "texte":
            self.lire.set_label(("⏸ Pause" if etat == "playing" else "▶ Reprendre")
                                + " — " + (lec.get("titre") or "")[:40])
        self.lire_stop.set_sensitive(etat in ("playing", "paused", "preparing"))
        # The daemon sends its last lines: show what follows the overlap with
        # the previous answer (client.nouvelles_lignes).
        recues = list(r.get("log", []))
        for line in client.nouvelles_lignes(self.log_demon, recues):
            self.log(line)
        self.log_demon = recues
        return False


def main() -> int:
    # ⚠️ FORCED, NOT JUST PREFERRED. `gtk-application-prefer-dark-theme` asks
    # the active theme for its dark variant -- it does not depend on a
    # desktop-wide dark-mode setting existing at all, so this is the one
    # switch that reliably gives geshtu a dark window regardless of what
    # utu's GTK theme is otherwise set to.
    settings = Gtk.Settings.get_default()
    if settings is not None:
        settings.set_property("gtk-application-prefer-dark-theme", True)
    app = Gtk.Application(application_id="org.geshtu.Window")
    quit_action = Gio.SimpleAction.new("quit", None)
    quit_action.connect("activate", lambda *_: app.quit())
    app.add_action(quit_action)
    app.set_accels_for_action("app.quit", ["<Control>q", "<Control>w"])
    # ⚠️ ONE WINDOW. Each click on the icon starts geshtu-gui, which activates
    # this instance: a new Window per activation stacked windows, each with its
    # own 1 Hz poll.
    app.connect("activate", lambda a: (a.get_active_window() or Window(a)).present())
    return app.run(None)


if __name__ == "__main__":
    raise SystemExit(main())
