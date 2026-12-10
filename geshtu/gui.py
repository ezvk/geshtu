"""The window. It drives the daemon and shows what the daemon says.

⚠️ IT HOLDS NO STATE OF ITS OWN. Everything comes from `status` every second,
so a recording started from the tray, the keyboard or a terminal shows up
here, and one stopped elsewhere stops showing. The previous generation of
this tool recomputed status in each client, and when that computation broke
every interface went blank at once while the recording was perfectly fine --
a failure in the display is the worst place to have one, because it makes
healthy work look dead.

⚠️ AND NO CALL TO THE DAEMON ON THE GTK THREAD. Every request goes through
`demande()`: the call runs in a thread, its answer comes back through
GLib.idle_add. A daemon loading a model (minutes) or frozen used to freeze
the window with it -- 125 s before it even appeared, measured.

GTK 4 + libadwaita (revue 2026-12-08, §3): three tabs -- Réunion,
Traduction, Séances --, toasts for what an action did, the daemon's log in
a dialog. libadwaita is a dependency of this window only: the daemon, the
CLI and the tray stay on the standard library and GLib.
"""
from __future__ import annotations

import contextlib
import pathlib
import re
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw   # noqa: E402
from gi.repository import Gdk   # noqa: E402
from gi.repository import Gio   # noqa: E402
from gi.repository import GLib  # noqa: E402
from gi.repository import Gtk   # noqa: E402
from gi.repository import Pango  # noqa: E402

from geshtu import __version__  # noqa: E402
from geshtu import client       # noqa: E402
from geshtu import etat         # noqa: E402
from geshtu.client import hms   # noqa: E402


# ---------------------------------------------------------------- the daemon
def call(msg: dict, timeout: float = 30) -> dict:
    """One request, bounded, and it never raises: its error comes back as
    any refusal does. An unreachable daemon also says so in `injoignable`,
    which `status` turns into the banner. Never call this on the GTK
    thread -- `demande()` does it off it."""
    try:
        return client.call(msg, timeout=timeout)
    except client.DemonSansReponse as exc:
        # Not « unreachable »: the action may be running (a model loading).
        return {"ok": False, "injoignable": str(exc),
                "error": "pas de réponse du démon en %d s -- l'action continue "
                "peut-être de son côté" % timeout}
    except client.DemonInjoignable as exc:
        return {"ok": False, "injoignable": str(exc),
                "error": "démon injoignable -- %s" % exc}


def demande(msg: dict, suite=None, timeout: float = 30) -> threading.Thread:
    """Ask the daemon off the GTK thread; `suite(answer)` runs on it.

    ⚠️ THE ONE WAY THIS WINDOW TALKS TO THE DAEMON (revue 2026-12-08, §3:
    « la fenêtre ne semble jamais morte »). The answer is always a dict, a
    refusal or an unreachable daemon included (`call()`)."""
    def work():
        r = call(msg, timeout)
        if suite is not None:
            GLib.idle_add(_rend, suite, r)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t


def demandes(msgs: dict, suite, timeout: float = 10) -> threading.Thread:
    """Several requests in one thread, answered together: {name: answer}."""
    def work():
        lu = {nom: call(msg, timeout) for nom, msg in msgs.items()}
        GLib.idle_add(_rend, suite, lu)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t


def _rend(suite, r) -> bool:
    suite(r)
    return False                       # once: GLib.idle_add repeats on True


# ---------------------------------------------------- what is shown, as data
#
# Kept out of the widgets, so the tests read them without a display.

# ONE table of languages (revue 2026-12-08, §2), and the menus are lists of codes.
LANGUES = {"fr": "français", "en": "anglais", "ru": "russe", "zh": "chinois",
           "ja": "japonais", "es": "espagnol", "it": "italien", "pt": "portugais"}
# The SPOKEN language, separate from the summary's -- Whisper on OVMS does not
# detect it per request (engines.transcribe()). ezvk, 2026-09-28 : « comme
# langue de source audio rajoute russe chinois japonais ».
ENTREES = ("fr", "en", "ru", "zh", "ja")
CIBLES = ("fr", "en", "es", "it", "pt")      # Kokoro has a voice for these
RESUMES = ("fr", "en")

# The button's look, by the action the daemon gave it; its words are etat.py's.
ASPECT = {
    "start": ("media-record-symbolic", "suggested-action"),
    "stop": ("media-playback-stop-symbolic", "destructive-action"),
    "discard": ("process-stop-symbolic", "destructive-action"),
    "wait": ("content-loading-symbolic", None),
}


def menu(codes) -> list[str]:
    return [LANGUES.get(c, c) for c in codes]


def bouton(status: dict) -> tuple[str, str, str, str, str | None]:
    """(mode, action, label, icon, css class) of the main button.

    ⚠️ THE DAEMON DECIDES WHAT THIS BUTTON DOES (geshtu/etat.py). Worked out
    here, it once started a meeting during a dictation, and refused to stop a
    recording while the previous one was being processed."""
    mode, action = etat.depuis(status)
    icone, classe = ASPECT[action]
    return mode, action, etat.BOUTONS[action], icone, classe


def textes_sources(rows: list[dict]) -> list[str]:
    out = []
    for t in rows:
        if t.get("absent"):
            out.append("%s — absente, attend qu'elle rejoue" % t["label"])
        elif t["kind"] == "app":
            out.append("%s — %s" % (t["label"], t["detail"] or t["label"]))
        else:
            out.append("%s — %s" % (t["label"], t["detail"]))
    return [t[:90] for t in out]


def noms_depuis(texte: str) -> dict:
    """« 1=Régis, 2=Jocelyn » -> {"Speaker 1": "Régis", "Speaker 2": "Jocelyn"}."""
    noms = {}
    for morceau in texte.split(","):
        if "=" not in morceau:
            continue
        num, nom = morceau.split("=", 1)
        num = num.strip().lower().removeprefix("speaker").strip()
        if num.isdigit() and nom.strip():
            noms["Speaker %d" % int(num)] = nom.strip()
    return noms


_ID = re.compile(r"(\d{4})-(\d\d)-(\d\d)_(\d\d)-(\d\d)")


def ligne_seance(s: dict) -> tuple[str, str]:
    """(title, subtitle) of a session's row in the « Séances » tab."""
    m = _ID.match(s["id"])
    quand = ("%s/%s/%s %s:%s" % (m[3], m[2], m[1], m[4], m[5])) if m else s["id"]
    titre = s.get("title") or ("Séance du %s" % quand if m else s["id"])
    infos = [quand]
    if not s.get("segments"):
        infos.append("pas de transcription")
    elif s.get("chapters"):
        infos.append("%d chapitre%s" % (s["chapters"], "s" if s["chapters"] > 1 else ""))
    else:
        infos.append("transcrite, sans résumé")
    if s.get("incomplet"):
        infos.append("dernier passage incomplet")
    if not s.get("notes"):
        infos.append("pas de note")
    return titre, " · ".join(infos)


def note_a_ouvrir(notes: list[str]) -> str | None:
    """The summary note if it is on disk, else the transcript, else None."""
    existe = [n for n in notes if pathlib.Path(n).is_file()]
    for n in existe:
        if n.endswith("-resume.md"):
            return n
    return existe[0] if existe else None


def seances_recentes(seances: list[dict]) -> list[dict]:
    # The ids are dated: their order is the recordings' order.
    return sorted(seances, key=lambda s: s["id"], reverse=True)


CSS = """
.sous-titres { font-size: 1.45em; }
.transcription { font-size: 1.05em; }
.bouton-principal { min-height: 46px; }
.mode-enregistrement { color: @error_color; }
"""


def nomme(widget, texte: str) -> None:
    """An icon-only button gets a tooltip AND an accessible name: Orca read
    nothing on the old window's icons and menus."""
    widget.set_tooltip_text(texte)
    widget.update_property([Gtk.AccessibleProperty.LABEL], [texte])


def zone_texte(classe: str) -> Gtk.Label:
    """⚠️ A LABEL, NOT A TEXTVIEW: a TextView outside a scrolled window of
    its own kept the height it measured before its lines were laid out, and
    cut the subtitles in half (seen on the captures, 2026-12-10). The text is
    bounded anyway: the daemon sends its last blocks and 40 lines."""
    vue = Gtk.Label(xalign=0, yalign=0, wrap=True, selectable=True,
                    wrap_mode=Pango.WrapMode.WORD_CHAR)
    for cote in ("start", "end", "top", "bottom"):
        getattr(vue, "set_margin_%s" % cote)(12)
    vue.add_css_class(classe)
    cadre = Gtk.Frame(child=vue)
    cadre.add_css_class("view")
    cadre.texte = vue
    return cadre


def page(*enfants, bas=None) -> tuple[Gtk.Widget, Gtk.ScrolledWindow]:
    """A tab: what scrolls, then what stays at the bottom (the main button).

    ⚠️ ONE SCROLL PER TAB. The transcript is part of the page, not a second
    scrolled area inside it: the form scrolls away while the transcript grows
    and the button stays where the hand is."""
    corps = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    for side in ("top", "bottom", "start", "end"):
        getattr(corps, "set_margin_" + side)(12)
    for e in enfants:
        corps.append(e)
    defile = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                child=Adw.Clamp(maximum_size=820, child=corps))
    boite = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    boite.append(defile)
    if bas is not None:
        pied = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for side in ("bottom", "start", "end"):
            getattr(pied, "set_margin_" + side)(12)
        pied.set_margin_top(6)
        for e in bas:
            pied.append(e)
        boite.append(Adw.Clamp(maximum_size=820, child=pied))
    return boite, defile


def combo(titre: str, textes: list[str], **k) -> Adw.ComboRow:
    return Adw.ComboRow(title=titre, model=Gtk.StringList.new(textes), **k)


# -------------------------------------------------------------------- window
class Window(Adw.ApplicationWindow):

    def __init__(self, app):
        super().__init__(application=app, title="geshtu")
        self.set_default_size(760, 820)
        self.set_size_request(360, 400)
        # ⚠️ ONE FLAG, « I AM SHOWING, SEND NOTHING » (revue 2026-12-08, §2),
        # instead of three: rebuilding a menu or showing what the daemon
        # remembers is not a choice, and must not be written back.
        self.affichage = 0
        self.action = "wait"               # what the daemon says the button does
        self.recording = False
        self.busy = ""
        self.traduction_active = False
        self.demon_ok: bool | None = None  # None: no answer yet
        self.en_vol = False
        self.lecture_sources = False
        self.rows: list[dict] = []
        self.choix: dict | None = None     # the user's source, kept apart from the menu
        self.textes_menu: list[str] | None = None
        self.traducteurs: list[str] = []
        self.traducteurs_essai = 0.0
        self.locuteurs_lus = False
        self.vu_direct: tuple | None = None
        self.vu_tr: tuple | None = None
        self.log_demon: list[str] = []
        self.traitement: tuple[str, float] | None = None   # (session, seen since)
        self.abandon_demande = ""
        self.seances: list[dict] = []
        self.en_attente = False

        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        vue = Adw.ToolbarView(top_bar_style=Adw.ToolbarStyle.RAISED)
        self.toasts.set_child(vue)

        # ---- header ----------------------------------------------------
        self.pile = Adw.ViewStack()
        entete = Adw.HeaderBar()
        self.entete = entete
        self.switcher = Adw.ViewSwitcher(stack=self.pile, policy=Adw.ViewSwitcherPolicy.WIDE)
        entete.set_title_widget(self.switcher)
        # Narrow: the switcher goes to the bottom, the mode label stays alone.
        self.titre_etroit = Adw.WindowTitle(title="")
        mode = Gtk.Box(spacing=6)
        self.mode_icone = Gtk.Image(icon_name="media-record-symbolic", visible=False)
        self.mode_icone.add_css_class("mode-enregistrement")
        self.mode_texte = Gtk.Label(label="…")
        self.mode_texte.add_css_class("heading")
        mode.append(self.mode_icone)
        mode.append(self.mode_texte)
        entete.pack_start(mode)

        menu_principal = Gio.Menu()
        section = Gio.Menu()
        section.append("Ouvrir un enregistrement…", "win.ouvrir")
        section.append("Préférences", "win.preferences")
        section.append("Journal du démon", "win.journal")
        menu_principal.append_section(None, section)
        section = Gio.Menu()
        section.append("Arrêter les serveurs de modèles", "win.serveurs-arret")
        menu_principal.append_section(None, section)
        section = Gio.Menu()
        section.append("À propos de geshtu", "win.a-propos")
        section.append("Quitter", "app.quit")
        menu_principal.append_section(None, section)
        plus = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu_principal,
                              primary=True)
        nomme(plus, "Menu principal")
        entete.pack_end(plus)

        # ---- read aloud (geshtu/lecture.py) ----------------------------
        menu_lire = Gio.Menu()
        menu_lire.append("Lire la sélection (Super+Maj+V)", "win.lire-selection")
        menu_lire.append("Arrêter la lecture", "win.lire-arret")
        self.lire = Adw.SplitButton(menu_model=menu_lire)
        self.lire_contenu = Adw.ButtonContent(icon_name="media-playback-start-symbolic",
                                              label="Lire")
        self.lire.set_child(self.lire_contenu)
        self.lire.set_tooltip_text("Lire le dernier résumé (Kokoro, sur le NPU) -- "
                                   "lecture, pause, reprise")
        self.lire.set_dropdown_tooltip("Autres lectures")
        self.lire.connect("clicked", lambda *_: self.lire_bascule())
        entete.pack_end(self.lire)
        vue.add_top_bar(entete)

        # ⚠️ SAID, NOT GUESSED: no answer is not « idle ».
        self.banniere = Adw.Banner(title="Démon injoignable", button_label="Réessayer")
        self.banniere.connect("button-clicked", lambda *_: self.reessaie())
        vue.add_top_bar(self.banniere)

        # ---- tabs --------------------------------------------------------
        self.pile.add_titled_with_icon(self.page_reunion(), "reunion", "Réunion",
                                       "audio-input-microphone-symbolic")
        self.pile.add_titled_with_icon(self.page_traduction(), "traduction", "Traduction",
                                       "preferences-desktop-locale-symbolic")
        self.pile.add_titled_with_icon(self.page_seances(), "seances", "Séances",
                                       "folder-documents-symbolic")
        self.pile.connect("notify::visible-child-name", self.on_onglet)
        vue.set_content(self.pile)

        # ---- bottom: the reading, then the tabs on a narrow tile --------
        self.barre_lecture = Gtk.ActionBar(revealed=False)
        self.lecture_titre = Gtk.Label(label="", ellipsize=Pango.EllipsizeMode.END, xalign=0)
        self.barre_lecture.pack_start(Gtk.Image(icon_name="audio-speakers-symbolic"))
        self.barre_lecture.pack_start(self.lecture_titre)
        self.lecture_stop = Gtk.Button(icon_name="media-playback-stop-symbolic")
        nomme(self.lecture_stop, "Arrêter la lecture")
        self.lecture_stop.connect("clicked", lambda *_: self.lire_arret())
        self.barre_lecture.pack_end(self.lecture_stop)
        self.lecture_pause = Gtk.Button(icon_name="media-playback-pause-symbolic")
        nomme(self.lecture_pause, "Pause")
        self.lecture_pause.connect("clicked", lambda *_: self.lire_bascule())
        self.barre_lecture.pack_end(self.lecture_pause)
        vue.add_bottom_bar(self.barre_lecture)
        self.barre_onglets = Adw.ViewSwitcherBar(stack=self.pile)
        vue.add_bottom_bar(self.barre_onglets)

        # ⚠️ A TILE OF ~620 PX UNDER MANGO: the switcher goes to the bottom.
        etroit = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 700sp"))
        etroit.add_setter(self.barre_onglets, "reveal", True)
        etroit.add_setter(entete, "title-widget", self.titre_etroit)
        self.add_breakpoint(etroit)

        self.actions()
        self.reessaie()
        GLib.timeout_add(1000, self.tick)
        GLib.timeout_add_seconds(5, self.auto_reload)
        self.connect("notify::is-active", self.au_premier_plan)

    # ------------------------------------------------------------- the tabs
    def page_reunion(self) -> Gtk.Widget:
        g = Adw.PreferencesGroup(title="Cette réunion")
        self.groupe_reunion = g
        # ⚠️ UN SEUL CHOIX, ET LE MICRO EST UNE LIGNE COMME LES AUTRES -- jamais
        # choisi par défaut ; une source disparue reste choisie, « absente »
        # (voir _menu()). Le même choix sert à l'onglet Traduction.
        self.source = combo("Source", ["…"])
        self.source.connect("notify::selected", self.on_source_choisie)
        relire = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER)
        relire.add_css_class("flat")
        nomme(relire, "Relire ce qui joue (Ctrl+R)")
        relire.connect("clicked", lambda *_: self.reload(manuel=True))
        self.source.add_suffix(relire)
        g.add(self.source)
        # ⚠️ AUTO EST UN INTERRUPTEUR, PAS UNE LIGNE DU MENU : la langue choisie
        # reste retenue pendant l'auto et revient quand on l'éteint. ezvk,
        # 2026-12-10 : « faudrait un toggle langue parlée auto ».
        self.auto = Adw.SwitchRow(title="Langue détectée automatiquement",
                                  subtitle="Whisper reconnaît la langue de chaque passage")
        self.auto.connect("notify::active", self.set_auto)
        g.add(self.auto)
        self.entree = combo("Langue parlée", menu(ENTREES))
        self.entree.connect("notify::selected", self.set_entree)
        g.add(self.entree)
        # ⚠️ LE NOMBRE DE LOCUTEURS, PAR RÉUNION. ezvk, 2026-10-20 : « on était
        # 3 locuteurs » sur une réunion que `speakers = 4` avait coupée en
        # quatre. 0 = celui de la config.
        self.locuteurs = Adw.SpinRow.new_with_range(0, 12, 1)
        self.locuteurs.set_title("Locuteurs")
        self.locuteurs.set_subtitle("0 = la valeur de la configuration")
        g.add(self.locuteurs)
        # ezvk, 2026-12-02 : « un bouton screen capture on/off ». Off: no
        # screen kept, so the vision model (LFM) is never loaded on the GPU.
        self.ecran = Adw.SwitchRow(title="Écran partagé")
        self.ecran.connect("notify::active", self.set_ecran)
        g.add(self.ecran)

        # ---- the live transcript ----------------------------------------
        # ⚠️ LA TRANSCRIPTION EN DIRECT D'UN ENREGISTREMENT, en blocs par
        # locuteur (direct.py). Elle a désormais sa zone à elle : la même zone
        # servait aux sous-titres de la traduction, sans titre pour le dire.
        direct = Adw.PreferencesGroup(
            title="Transcription en direct",
            description="Pendant l'enregistrement, les noms ne valent que pour le direct ; "
                        "ensuite, ils réécrivent la note de la dernière séance.")
        self.noms = Adw.EntryRow(title="Noms des locuteurs (1=Régis, 2=Jocelyn)",
                                 show_apply_button=True)
        self.noms.connect("apply", self.on_noms)
        self.noms.connect("entry-activated", self.on_noms)
        direct.add(self.noms)
        self.transcription = zone_texte("transcription")
        self.zone_direct = Gtk.Stack(vhomogeneous=False)
        self.zone_direct.add_named(Adw.StatusPage(
            icon_name="audio-input-microphone-symbolic", title="Rien en cours",
            description="La transcription s'affiche ici pendant un enregistrement."),
            "vide")
        self.zone_direct.add_named(self.transcription, "texte")
        self.zone_direct.get_first_child().add_css_class("compact")
        self.zone_direct.set_margin_top(12)
        direct.add(self.zone_direct)

        self.bouton = Gtk.Button()
        self.bouton.add_css_class("pill")
        self.bouton.add_css_class("bouton-principal")
        self.bouton_contenu = Adw.ButtonContent(icon_name="content-loading-symbolic",
                                                label="…")
        self.bouton.set_child(self.bouton_contenu)
        self.bouton.connect("clicked", self.toggle)
        boite, self.defile_direct = page(g, direct, bas=[self.carte_traitement(), self.bouton])
        return boite

    def carte_traitement(self) -> Gtk.Widget:
        """The long run: spinner, what it does, how long, and Abandonner --
        the ONLY place that button appears (the tray's middle click waits)."""
        carte = Gtk.Box(spacing=12, visible=False)
        carte.add_css_class("card")
        for side in ("top", "bottom", "start", "end"):
            getattr(carte, "set_margin_" + side)(0)
        interieur = Gtk.Box(spacing=12)
        for side in ("top", "bottom", "start", "end"):
            getattr(interieur, "set_margin_" + side)(12)
        interieur.set_hexpand(True)
        self.spinner = Adw.Spinner(width_request=24, height_request=24, valign=Gtk.Align.CENTER)
        interieur.append(self.spinner)
        textes = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        self.traitement_titre = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.traitement_titre.add_css_class("heading")
        self.traitement_etape = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.traitement_etape.add_css_class("dim-label")
        self.traitement_etape.add_css_class("caption")
        aide = Gtk.Label(xalign=0, label="Vous pouvez fermer la fenêtre, le démon continue.",
                         wrap=True)
        aide.add_css_class("dim-label")
        aide.add_css_class("caption")
        for w in (self.traitement_titre, self.traitement_etape, aide):
            textes.append(w)
        interieur.append(textes)
        self.abandonner = Gtk.Button(label="Abandonner", valign=Gtk.Align.CENTER)
        self.abandonner.add_css_class("destructive-action")
        self.abandonner.set_tooltip_text(
            "Arrête le traitement à la prochaine tranche ou au prochain écran ; rien "
            "n'est écrit, l'audio est gardé")
        self.abandonner.connect("clicked", self.on_abandonner)
        interieur.append(self.abandonner)
        carte.append(interieur)
        self.carte = carte
        return carte

    def page_traduction(self) -> Gtk.Widget:
        g = Adw.PreferencesGroup(
            title="Traduction en direct",
            description="Sous-titres ici, voix Kokoro dans le casque.")
        self.groupe_tr = g
        self.source_tr = combo("Source", ["…"])
        self.source_tr.connect("notify::selected", self.on_source_choisie)
        g.add(self.source_tr)
        self.auto_tr = Adw.SwitchRow(title="Langue d'origine détectée automatiquement")
        self.auto_tr.connect("notify::active", self.set_auto)
        g.add(self.auto_tr)
        self.entree_tr = combo("Langue d'origine", menu(ENTREES))
        self.entree_tr.connect("notify::selected", self.set_entree)
        g.add(self.entree_tr)
        self.cible = combo("Traduire vers", menu(CIBLES))
        self.cible.connect("notify::selected", self.set_cible)
        g.add(self.cible)
        self.traducteur = combo("Traducteur", ["—"])
        self.traducteur.set_subtitle("npu : Qwen3-8B sur le NPU d'utu, hors ligne aussi ; "
                                     "ishtar : Gemma, plus rapide, sur le tailnet")
        self.traducteur.connect("notify::selected", self.set_traducteur)
        g.add(self.traducteur)

        st = Adw.PreferencesGroup(title="Sous-titres")
        self.sous_titres = zone_texte("sous-titres")
        self.zone_tr = Gtk.Stack(vhomogeneous=False)
        self.zone_tr.add_named(Adw.StatusPage(
            icon_name="preferences-desktop-locale-symbolic", title="Aucune traduction",
            description="Les phrases traduites s'affichent ici."), "vide")
        self.zone_tr.get_first_child().add_css_class("compact")
        self.zone_tr.add_named(self.sous_titres, "texte")
        st.add(self.zone_tr)

        self.traduire = Gtk.Button()
        self.traduire.add_css_class("pill")
        self.traduire.add_css_class("bouton-principal")
        self.traduire_contenu = Adw.ButtonContent(icon_name="media-playback-start-symbolic",
                                                  label="Démarrer la traduction")
        self.traduire.set_child(self.traduire_contenu)
        self.traduire.connect("clicked", self.traduire_bascule)
        boite, self.defile_tr = page(g, st, bas=[self.traduire])
        return boite

    def page_seances(self) -> Gtk.Widget:
        self.groupe_seances = Adw.PreferencesGroup(title="Séances")
        relire = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER)
        relire.add_css_class("flat")
        nomme(relire, "Relire la liste des séances")
        relire.connect("clicked", lambda *_: self.charge_seances())
        self.groupe_seances.set_header_suffix(relire)
        self.lignes_seances: list[Gtk.Widget] = []
        self.seances_vide = Adw.StatusPage(icon_name="folder-documents-symbolic",
                                           title="Aucune séance",
                                           description="Les réunions enregistrées apparaîtront ici.")
        self.seances_vide.add_css_class("compact")
        boite, _ = page(self.groupe_seances, self.seances_vide)
        return boite

    # ------------------------------------------------------------- actions
    def actions(self) -> None:
        def ajoute(nom, fonction, param=None):
            a = Gio.SimpleAction.new(nom, GLib.VariantType.new(param) if param else None)
            a.connect("activate", lambda _a, v: fonction(v.unpack() if v is not None else None))
            self.add_action(a)
        ajoute("ouvrir", lambda _: self.open_file())
        ajoute("sources", lambda _: self.reload(manuel=True))
        ajoute("preferences", lambda _: self.preferences())
        ajoute("journal", lambda _: self.journal())
        ajoute("serveurs-arret", lambda _: self.serveurs_arret())
        ajoute("a-propos", lambda _: self.a_propos())
        ajoute("onglet", lambda nom: self.pile.set_visible_child_name(nom), "s")
        ajoute("lire-selection", lambda _: self.lire_bascule(selection=True))
        ajoute("lire-arret", lambda _: self.lire_arret())
        ajoute("seance-resumer", self.seance_resumer, "(ss)")
        ajoute("seance-retraiter", self.seance_retraiter, "s")
        ajoute("seance-renommer", self.seance_renommer, "s")
        self.journal_buf = Gtk.TextBuffer()
        # ⚠️ ONE NAMED MARK, MOVED. An anonymous mark per log line was never
        # freed: an hour of translation piled up thousands of them.
        self.fin_log = self.journal_buf.create_mark(
            "fin", self.journal_buf.get_end_iter(), False)

    @contextlib.contextmanager
    def montre(self):
        self.affichage += 1
        try:
            yield
        finally:
            self.affichage -= 1

    def toast(self, texte: str, bouton: str | None = None, action=None) -> None:
        t = Adw.Toast.new(texte)
        if bouton and action:
            t.set_button_label(bouton)
            t.connect("button-clicked", lambda *_: action())
        self.toasts.add_toast(t)

    def annonce(self, texte: str) -> None:
        self.announce(texte, Gtk.AccessibleAnnouncementPriority.MEDIUM)

    def retour(self, r: dict, ok: str | None = None) -> bool:
        """A toast for what an action did: its error, or `ok`."""
        if not r.get("ok"):
            self.toast(r.get("error") or "refusé par le démon")
            return False
        if ok:
            self.toast(ok)
        return True

    def log(self, text: str) -> None:
        buf = self.journal_buf
        buf.insert(buf.get_end_iter(), text.rstrip() + "\n")
        buf.move_mark(self.fin_log, buf.get_end_iter())

    # ------------------------------------------------------------- sources
    def reload(self, manuel: bool = False) -> None:
        """Re-read what can be recorded: `targets` asks PipeWire (0.3 to
        0.6 s on utu, 2026-12-09). `manuel` = ⟳ or Ctrl+R, and a failure is
        then said."""
        if self.lecture_sources:
            return
        self.lecture_sources = True
        demande({"cmd": "targets"}, lambda r: self.menu_sources(r, manuel), timeout=10)

    def auto_reload(self) -> bool:
        # ⚠️ AN APPLICATION STREAM EXISTS ONLY WHILE IT PLAYS: a visio started
        # after the window opened was never offered until ⟳. Re-read every
        # 5 s and when the window comes back to the front -- never during a
        # recording or a translation, whose source is locked anyway.
        if not (self.recording or self.traduction_active):
            self.reload()
        return True

    def menu_sources(self, r: dict, manuel: bool = False) -> None:
        self.lecture_sources = False
        if manuel and r.get("ok") is False:
            # The automatic re-read stays quiet (the banner already says the
            # daemon is unreachable); a click gets its answer.
            self.toast("sources : %s" % r.get("error", "lecture impossible"))
        self._menu(r)

    def _menu(self, r: dict) -> None:
        # ⚠️ A FAILED `targets` IS NOT « NOTHING PLAYS »: read as an empty
        # list, it marked the chosen source absent while it played. The menu
        # stays as it was.
        if r.get("ok") is False:
            return
        # ⚠️ ET LE MENU NE RETOMBE JAMAIS TOUT SEUL SUR LE MICRO. ezvk,
        # 2026-10-20 : « le mic est sélectionné par défaut dans geshtu et je ne
        # peux pas le retirer des inputs ». Par défaut la sortie système ; une
        # source choisie qui disparaît RESTE choisie, marquée absente ; le
        # micro seulement si on le choisit. Un seul choix rend l'écho
        # impossible (micro + flux qui porte déjà la voix).
        self.rows = list(r.get("targets", []))
        cle = self.choix["key"] if self.choix else None
        if cle and not any(t["key"] == cle for t in self.rows):
            self.rows.insert(0, dict(self.choix, absent=True))
        textes = textes_sources(self.rows)
        if textes == self.textes_menu:
            return                       # nothing new: the menu is left alone
        self.textes_menu = textes
        modele = Gtk.StringList.new(
            textes or ["rien ne joue — un flux n'existe que pendant qu'il joue"])
        voulu = cle or "default:output"
        choisi = next((i for i, t in enumerate(self.rows) if t["key"] == voulu), None)
        if choisi is None:
            # Ni le choix ni la sortie système : la première ligne qui n'est
            # PAS le micro, sinon rien.
            choisi = next((i for i, t in enumerate(self.rows) if t["kind"] != "mic"),
                          Gtk.INVALID_LIST_POSITION)
        with self.montre():
            for row in (self.source, self.source_tr):
                row.set_model(modele)
                row.set_selected(choisi)

    def on_source_choisie(self, row, _param) -> None:
        if self.affichage:
            return
        i = row.get_selected()
        if 0 <= i < len(self.rows):
            self.choix = {k: v for k, v in self.rows[i].items() if k != "absent"}
            with self.montre():
                for autre in (self.source, self.source_tr):
                    if autre is not row:
                        autre.set_selected(i)

    def selected_key(self) -> str | None:
        i = self.source.get_selected()
        return self.rows[i]["key"] if 0 <= i < len(self.rows) else None

    # ------------------------------------------------------------- settings
    def au_premier_plan(self, *_args) -> None:
        if self.is_active():
            self.auto_reload()
            self.relis_reglages()

    def reessaie(self) -> None:
        self.tick()
        self.reload()
        self.relis_reglages()

    def relis_reglages(self) -> None:
        """⚠️ READ AGAIN AT EACH RETURN TO THE FRONT AND WHEN THE DAEMON FIRST
        ANSWERS: after `geshtu lang en` in a terminal the window still showed
        « français », and one opened while the daemon was down kept its
        defaults for good."""
        demandes({c: {"cmd": c} for c in ("get-entree", "get-cible", "get-traducteur")},
                 self.montre_reglages, timeout=5)

    def montre_reglages(self, lu: dict) -> None:
        with self.montre():                       # shown, not chosen: nothing to save
            le = lu["get-entree"]
            # `fixe` : la langue retenue même pendant l'auto (démon d'avant : absente).
            e = le.get("fixe") or le.get("langue_entree")
            if e in ENTREES:
                self.entree.set_selected(ENTREES.index(e))
                self.entree_tr.set_selected(ENTREES.index(e))
            self.montre_auto(bool(le.get("auto")))
            c = lu["get-cible"].get("langue_cible")
            if c in CIBLES:
                self.cible.set_selected(CIBLES.index(c))
            tr = lu["get-traducteur"]
            choix = tr.get("choix") or []
            if choix:
                if choix != self.traducteurs:
                    self.traducteurs = list(choix)
                    self.traducteur.set_model(Gtk.StringList.new(choix))
                if tr.get("traducteur") in choix:
                    self.traducteur.set_selected(choix.index(tr["traducteur"]))

    def montre_auto(self, auto: bool) -> None:
        for interrupteur in (self.auto, self.auto_tr):
            interrupteur.set_active(auto)
        for menu_ in (self.entree, self.entree_tr):
            menu_.set_sensitive(not auto)

    def set_auto(self, row, _param) -> None:
        if self.affichage:
            return
        auto = row.get_active()
        with self.montre():
            self.montre_auto(auto)
        if auto:
            demande({"cmd": "set-entree", "langue_entree": "auto"},
                    lambda r: self.retour(r, "Langue parlée : détection automatique"))
            return
        i = self.entree.get_selected()
        code = ENTREES[i] if 0 <= i < len(ENTREES) else "fr"
        demande({"cmd": "set-entree", "langue_entree": code},
                lambda r: self.retour(r, "Langue parlée : %s" % LANGUES[code]))

    def set_entree(self, row, _param) -> None:
        if self.affichage:
            return
        i = row.get_selected()
        if not 0 <= i < len(ENTREES):
            return
        with self.montre():
            for autre in (self.entree, self.entree_tr):
                autre.set_selected(i)
        demande({"cmd": "set-entree", "langue_entree": ENTREES[i]},
                lambda r: self.retour(r, "Langue parlée : %s" % LANGUES[ENTREES[i]]))

    def set_cible(self, row, _param) -> None:
        if self.affichage:
            return
        i = row.get_selected()
        if 0 <= i < len(CIBLES):
            demande({"cmd": "set-cible", "langue_cible": CIBLES[i]},
                    lambda r: self.retour(r, "Traduction vers le %s" % LANGUES[CIBLES[i]]))

    def set_traducteur(self, row, _param) -> None:
        if self.affichage:
            return
        i = row.get_selected()
        if 0 <= i < len(self.traducteurs):
            demande({"cmd": "set-traducteur", "traducteur": self.traducteurs[i]},
                    lambda r: self.retour(r, "Traducteur : %s" % r.get("traducteur")))

    def set_ecran(self, row, _param) -> None:
        if self.affichage:
            return
        demande({"cmd": "set-ecran", "actif": row.get_active()},
                lambda r: self.retour(r, "Capture d'écran %s" % (
                    "activée" if r.get("ecran") else "coupée")))

    def on_noms(self, *_args) -> None:
        noms = noms_depuis(self.noms.get_text())
        if not noms:
            self.toast("Noms : écrire par exemple 1=Régis, 2=Jocelyn, 3=PM")
            return
        demande({"cmd": "noms", "noms": noms}, self.noms_faits)

    def noms_faits(self, r: dict) -> None:
        if self.retour(r):
            self.toast("Noms%s : %s" % (
                " (direct seulement)" if r.get("direct") else "",
                ", ".join("%s = %s" % kv for kv in sorted(r.get("noms", {}).items()))))

    # ------------------------------------------------------------- the button
    def attente(self, oui: bool) -> None:
        """The button answers at once: greyed, « Un instant… », until the
        daemon's answer and the next status."""
        self.en_attente = oui
        if oui:
            self.bouton.set_sensitive(False)
            self.bouton_contenu.set_label("Un instant…")

    def toggle(self, _button) -> None:
        if self.action in ("stop", "discard"):
            self.attente(True)
            demande({"cmd": "stop"}, self.arrete)
        elif self.action == "start":
            key = self.selected_key()
            if key is None:
                self.toast("Choisissez une source")
                return
            self.attente(True)
            # ⚠️ NO LANGUAGE SENT: the daemon applies the remembered one.
            demande({"cmd": "start", "targets": [key],
                     "locuteurs": int(self.locuteurs.get_value()) or None}, self.demarre)

    def demarre(self, r: dict) -> None:
        self.attente(False)
        if self.retour(r):
            self.annonce("Enregistrement démarré")
        self.tick()

    def arrete(self, r: dict) -> None:
        """⚠️ The daemon queues the processing and answers at once, so there
        is nothing to wait for here: the window can be closed while an hour
        of audio is being transcribed."""
        self.attente(False)
        if r.get("discarded"):
            self.toast("%s arrêtée, rien transcrit" % r.get("session"))
        else:
            self.retour(r)
        self.tick()

    def on_abandonner(self, _button) -> None:
        self.abandonner.set_sensitive(False)
        demande({"cmd": "abandon"}, self.abandon_fait)

    def abandon_fait(self, r: dict) -> None:
        if self.retour(r, "Abandon de %s demandé" % r.get("session")):
            self.abandon_demande = r.get("session") or ""
        self.tick()

    def open_file(self) -> None:
        """Run the same chain on something already recorded.

        ⚠️ IT IS A START FOLLOWED AT ONCE BY A STOP, not a separate path: a
        second path would double the places a recording can end up empty
        without anyone noticing."""
        dialog = Gtk.FileDialog(title="Ouvrir un enregistrement")

        def chosen(dlg, res):
            try:
                gfile = dlg.open_finish(res)
            except GLib.Error:
                return                                   # cancelled
            path = gfile.get_path()
            if not path:
                return

            def lance(r):
                if self.retour(r):
                    demande({"cmd": "stop"}, lambda r2: self.retour(
                        r2, "%s : en file pour l'accélérateur" % pathlib.Path(path).name))
            demande({"cmd": "start", "targets": ["file:" + path],
                     "locuteurs": int(self.locuteurs.get_value()) or None}, lance)

        dialog.open(self, None, chosen)

    # ------------------------------------------------------------- translation
    def traduire_bascule(self, _button) -> None:
        self.traduire.set_sensitive(False)
        if self.traduction_active:
            demande({"cmd": "traduire-stop"}, lambda r: (self.retour(r), self.tick()))
            return
        key = self.selected_key()
        if key is None:
            self.toast("Choisissez une source")
            self.traduire.set_sensitive(True)
            return

        def fait(r):
            if self.retour(r) and not r.get("voix"):
                self.toast("Sortie système ou micro : sous-titres seulement")
            self.tick()
        demande({"cmd": "traduire", "target": key}, fait)

    # ------------------------------------------------------------- reading
    def lire_bascule(self, selection: bool = False) -> None:
        msg = {"cmd": "lire", "selection": True} if selection else {"cmd": "lire"}
        demande(msg, lambda r: (self.retour(r), self.tick()))

    def lire_arret(self) -> None:
        demande({"cmd": "lire-stop"}, lambda r: self.tick())

    # ------------------------------------------------------------- sessions
    def on_onglet(self, *_args) -> None:
        if self.pile.get_visible_child_name() == "seances":
            self.charge_seances()

    def charge_seances(self) -> None:
        demande({"cmd": "sessions"}, self.montre_seances, timeout=10)

    def montre_seances(self, r: dict) -> None:
        if not r.get("ok"):
            self.toast("Séances : %s" % r.get("error", "lecture impossible"))
            return
        self.seances = seances_recentes(r.get("sessions") or [])
        for ligne in self.lignes_seances:
            self.groupe_seances.remove(ligne)
        self.lignes_seances = [self.ligne(s) for s in self.seances]
        for ligne in self.lignes_seances:
            self.groupe_seances.add(ligne)
        self.seances_vide.set_visible(not self.seances)

    def ligne(self, s: dict) -> Adw.ActionRow:
        titre, sous_titre = ligne_seance(s)
        row = Adw.ActionRow(title=titre, subtitle=sous_titre, use_markup=False)
        sid = GLib.Variant.new_string(s["id"])
        # A signal, not an action: an action's state would override the
        # insensitivity of a session without a note.
        ouvrir = Gtk.Button(icon_name="document-open-symbolic", valign=Gtk.Align.CENTER)
        ouvrir.connect("clicked", lambda *_: self.seance_ouvrir(s["id"]))
        ouvrir.add_css_class("flat")
        nomme(ouvrir, "Ouvrir la note")
        ouvrir.set_sensitive(bool(s.get("notes")))
        row.add_suffix(ouvrir)
        m = Gio.Menu()
        resume = Gio.Menu()
        for code in RESUMES:
            item = Gio.MenuItem.new("Résumer en %s" % LANGUES[code], None)
            item.set_action_and_target_value(
                "win.seance-resumer", GLib.Variant("(ss)", (s["id"], code)))
            resume.append_item(item)
        m.append_section(None, resume)
        autres = Gio.Menu()
        for libelle, action in (("Renommer les locuteurs…", "win.seance-renommer"),
                                ("Retraiter…", "win.seance-retraiter")):
            item = Gio.MenuItem.new(libelle, None)
            item.set_action_and_target_value(action, sid)
            autres.append_item(item)
        m.append_section(None, autres)
        plus = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=m,
                              valign=Gtk.Align.CENTER)
        plus.add_css_class("flat")
        nomme(plus, "Actions sur la séance")
        row.add_suffix(plus)
        return row

    def seance(self, sid: str) -> dict:
        return next((s for s in self.seances if s["id"] == sid), {"id": sid})

    def seance_ouvrir(self, sid: str) -> None:
        note = note_a_ouvrir(self.seance(sid).get("notes") or [])
        if note is None:
            self.toast("Pas de note sur le disque pour cette séance")
            return
        lanceur = Gtk.FileLauncher.new(Gio.File.new_for_path(note))

        def fini(l, res):
            try:
                l.launch_finish(res)
            except GLib.Error as exc:
                self.toast("Impossible d'ouvrir la note : %s" % exc.message)
        lanceur.launch(self, None, fini)

    def seance_resumer(self, cible) -> None:
        sid, langue = cible
        demande({"cmd": "resumer", "session": sid, "language": langue},
                lambda r: (self.retour(r, "Résumé de %s en file" % sid), self.tick()))

    def seance_retraiter(self, sid: str) -> None:
        titre, _ = ligne_seance(self.seance(sid))
        d = Adw.AlertDialog(heading="Retraiter « %s » ?" % titre,
                            body="Toute la chaîne repart sur l'audio gardé : transcription, "
                                 "puis les notes sont réécrites.")
        d.add_response("annuler", "Annuler")
        d.add_response("retraiter", "Retraiter")
        d.set_response_appearance("retraiter", Adw.ResponseAppearance.SUGGESTED)
        d.set_default_response("retraiter")
        d.set_close_response("annuler")

        def reponse(_d, choix):
            if choix == "retraiter":
                demande({"cmd": "reprocess", "session": sid},
                        lambda r: (self.retour(r, "%s : retraitement en file" % sid),
                                   self.tick()))
        d.connect("response", reponse)
        d.present(self)

    def seance_renommer(self, sid: str) -> None:
        titre, _ = ligne_seance(self.seance(sid))
        d = Adw.AlertDialog(heading="Renommer les locuteurs",
                            body="« %s » : la note est réécrite avec ces noms." % titre)
        champ = Gtk.Entry(placeholder_text="1=Régis, 2=Jocelyn, 3=PM", activates_default=True)
        champ.update_property([Gtk.AccessibleProperty.LABEL], ["Noms des locuteurs"])
        d.set_extra_child(champ)
        d.add_response("annuler", "Annuler")
        d.add_response("appliquer", "Appliquer")
        d.set_response_appearance("appliquer", Adw.ResponseAppearance.SUGGESTED)
        d.set_default_response("appliquer")
        d.set_close_response("annuler")

        def reponse(_d, choix):
            if choix != "appliquer":
                return
            noms = noms_depuis(champ.get_text())
            if not noms:
                self.toast("Noms : écrire par exemple 1=Régis, 2=Jocelyn, 3=PM")
                return
            demande({"cmd": "noms", "noms": noms, "session": sid}, self.noms_faits)
        d.connect("response", reponse)
        d.present(self)

    # ------------------------------------------------------------- dialogs
    def journal(self) -> None:
        """The daemon's log, folded away: the old window gave it 150 px for
        good. A new view of the same buffer each time it is opened."""
        d = Adw.Dialog(title="Journal du démon", content_width=720, content_height=480)
        vue = Gtk.TextView(buffer=self.journal_buf, editable=False, monospace=True,
                           wrap_mode=Gtk.WrapMode.WORD_CHAR)
        for cote in ("left", "right", "top", "bottom"):
            getattr(vue, "set_%s_margin" % cote)(12)
        tv = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=vue, vexpand=True))
        tv.add_top_bar(Adw.HeaderBar())
        d.set_child(tv)
        d.present(self)
        GLib.idle_add(lambda: (vue.scroll_to_mark(self.fin_log, 0, False, 0, 0), False)[1])

    def serveurs_arret(self) -> None:
        d = Adw.AlertDialog(heading="Arrêter les serveurs de modèles ?",
                            body="La mémoire est rendue ; le démon relance un serveur quand "
                                 "un moteur en a de nouveau besoin.")
        d.add_response("annuler", "Annuler")
        d.add_response("arreter", "Arrêter")
        d.set_response_appearance("arreter", Adw.ResponseAppearance.DESTRUCTIVE)
        d.set_close_response("annuler")

        def reponse(_d, choix):
            if choix == "arreter":
                demande({"cmd": "serveurs", "action": "arret", "pourquoi": "fenêtre"},
                        lambda r: self.retour(r, "Serveurs arrêtés : %s" % (
                            ", ".join(r.get("arretes") or []) or "aucun ne tournait")),
                        timeout=120)
        d.connect("response", reponse)
        d.present(self)

    def a_propos(self) -> None:
        Adw.AboutDialog(application_name="geshtu", version=__version__,
                        application_icon="audio-input-microphone-symbolic",
                        developer_name="ezvk",
                        comments="Assistant de réunion local : enregistrement, "
                                 "transcription et résumé sur les accélérateurs de la machine.",
                        license_type=Gtk.License.MIT_X11).present(self)

    def preferences(self) -> None:
        """Permanent settings: the summary language, the engines, the model
        servers. Read when the dialog opens, off the GTK thread."""
        # Sized now: presented before the daemon's answer, it kept the size
        # of its placeholder (seen on the captures).
        d = Adw.PreferencesDialog(title="Préférences", content_width=640, content_height=720)
        p = Adw.PreferencesPage(title="Général", icon_name="preferences-system-symbolic")
        d.add(p)
        attente = Adw.PreferencesGroup(title="Lecture des réglages du démon…")
        p.add(attente)
        d.present(self)
        demandes({"langue": {"cmd": "get-language"}, "moteurs": {"cmd": "models"},
                  "serveurs": {"cmd": "serveurs"}},
                 lambda lu: self.remplit_preferences(p, attente, lu), timeout=30)

    def remplit_preferences(self, p, attente, lu: dict) -> None:
        p.remove(attente)
        g = Adw.PreferencesGroup(title="Résumés",
                                 description="La langue des chapitres et du résumé, pour "
                                             "les prochaines séances.")
        langue = combo("Langue des résumés", menu(RESUMES))
        code = lu["langue"].get("language")
        if code in RESUMES:
            langue.set_selected(RESUMES.index(code))
        langue.set_sensitive(bool(lu["langue"].get("ok")))

        def change(row, _param):
            i = row.get_selected()
            if 0 <= i < len(RESUMES):
                demande({"cmd": "set-language", "language": RESUMES[i]},
                        lambda r: self.retour(r, "Résumés en %s désormais" % LANGUES[RESUMES[i]]))
        langue.connect("notify::selected", change)
        g.add(langue)
        p.add(g)

        # ---- engines: the server, editable, then the model -------------
        g = Adw.PreferencesGroup(
            title="Moteurs",
            description="Un serveur vide revient à celui de la configuration.")
        moteurs = lu["moteurs"]
        # ⚠️ LE MENU DE MODÈLES SUIT L'ADRESSE. ezvk, 2026-12-10 : « quand je
        # change l'adresse du llm il garde gemma4 » -- le menu restait celui de
        # l'ancien serveur, et rien d'autre ne pouvait y être choisi.
        self.menus_modeles = {}
        if not moteurs.get("ok"):
            g.add(Adw.ActionRow(title="Moteurs illisibles", subtitle=moteurs.get("error", ""),
                                use_markup=False))
        for name, row in (moteurs.get("engines") or {}).items():
            # "declared" plutot que le seul nom : le champ peut mentir.
            adresse = Adw.EntryRow(title="%s — serveur (%s declared)" % (name, row["device"]),
                                   text=row.get("endpoint", ""), show_apply_button=True)
            adresse.connect("apply", self.set_endpoint, name)
            g.add(adresse)
            if row.get("error"):
                g.add(Adw.ActionRow(title="%s — injoignable" % name, subtitle=row["error"],
                                    use_markup=False))
                continue
            modele = combo("%s — modèle" % name, ["—"])
            self.menus_modeles[name] = (modele, [])
            self.montre_modeles(name, row)
            modele.connect("notify::selected", self.set_model, name)
            g.add(modele)
        p.add(g)

        # ---- model servers (geshtu/serveur.py) ---------------------------
        g = Adw.PreferencesGroup(title="Serveurs de modèles")
        serveurs = lu["serveurs"].get("serveurs") or []
        for s in serveurs:
            modeles = ", ".join("%s (%s)" % kv for kv in sorted((s.get("modeles") or {}).items()))
            g.add(Adw.ActionRow(
                title=s["serveur"], use_markup=False,
                subtitle="port %s · %s%s" % (s["port"], "actif" if s["actif"] else "arrêté",
                                             " · " + modeles if modeles else "")))
        if not serveurs:
            g.add(Adw.ActionRow(title="Aucun serveur géré par le démon"))
        arret = Adw.ButtonRow(title="Arrêter les serveurs de modèles")
        arret.add_css_class("destructive-action")
        arret.connect("activated", lambda *_: self.serveurs_arret())
        g.add(arret)
        p.add(g)

    def montre_modeles(self, engine: str, row: dict) -> None:
        """Le menu de modèles d'un moteur : ce que SON serveur sert, et l'actuel."""
        menu_, names = self.menus_modeles.get(engine, (None, None))
        if menu_ is None:
            return
        names[:] = [m["name"] for m in row.get("available", [])]
        with self.montre():                   # montré, pas choisi : rien à envoyer
            menu_.set_model(Gtk.StringList.new(names or ["—"]))
            if row.get("current") in names:
                menu_.set_selected(names.index(row["current"]))
            menu_.set_sensitive(bool(names) and not row.get("error"))

    def set_endpoint(self, entry, engine) -> None:
        def fait(r):
            if self.retour(r, "%s -> %s (modèle %s)" % (engine, r.get("endpoint"), r.get("model"))):
                demande({"cmd": "models"}, lambda lu: self.montre_modeles(
                    engine, (lu.get("engines") or {}).get(engine) or {}), timeout=30)
        demande({"cmd": "set-endpoint", "engine": engine, "endpoint": entry.get_text()}, fait)

    def set_model(self, row, _param, engine) -> None:
        if self.affichage:
            return
        names = self.menus_modeles.get(engine, (None, []))[1]
        i = row.get_selected()
        if 0 <= i < len(names):
            demande({"cmd": "set-model", "engine": engine, "model": names[i]},
                    lambda r: self.retour(r, "%s -> %s" % (engine, names[i])))

    # ---------------------------------------------------------------- state
    def tick(self) -> bool:
        # One status in flight at a time: a slow daemon used to pile up one
        # thread per second.
        if not self.en_vol:
            self.en_vol = True
            demande({"cmd": "status"}, self.apply, timeout=5)
        return True

    def redessine(self, zone, defile: Gtk.ScrolledWindow, texte: str) -> None:
        """⚠️ THE BOTTOM IS FOLLOWED ONLY IF ONE WAS THERE: going back up to
        re-read a sentence during a recording used to be undone at the next
        word. Placed after layout: scrolled at once, the view went to a
        height estimated before the new lines were measured."""
        adj = defile.get_vadjustment()
        en_bas = adj.get_value() + adj.get_page_size() >= adj.get_upper() - 4
        garde = adj.get_value()
        zone.texte.set_text(texte)

        def place():
            adj.set_value(adj.get_upper() - adj.get_page_size() if en_bas else garde)
            return False
        GLib.idle_add(place)

    def apply(self, r: dict) -> None:
        self.en_vol = False
        if "injoignable" in r:
            self.banniere.set_title("Démon injoignable -- %s" % r["injoignable"])
            self.banniere.set_revealed(True)
            self.mode_texte.set_text("Démon injoignable")
            self.mode_icone.set_visible(False)
            for w in (self.bouton, self.traduire, self.lire, self.abandonner):
                w.set_sensitive(False)
            if not self.en_attente:
                self.bouton_contenu.set_label("En attente du démon")
                self.bouton_contenu.set_icon_name("network-offline-symbolic")
            self.barre_lecture.set_revealed(False)
            # Its rows hold defaults, not the daemon's choices: not offered.
            for g in (self.groupe_reunion, self.groupe_tr, self.noms):
                g.set_sensitive(False)
            self.demon_ok = False
            return
        self.banniere.set_revealed(False)
        for g in (self.groupe_reunion, self.groupe_tr, self.noms):
            g.set_sensitive(True)
        if self.demon_ok is False:
            # Opened, or left, without a daemon: its menus hold defaults.
            self.relis_reglages()
            self.reload()
        self.demon_ok = True
        mode, self.action, libelle, icone, classe = bouton(r)
        self.recording = mode == "recording"
        self.busy = r.get("processing") or ""

        # ---- header: the mode, in the daemon's words (etat.py) ----------
        texte = etat.LIBELLES[mode]
        if mode == "recording":
            texte += " %s" % hms(r.get("duration", 0))
            # The watcher lost the stream: what is recorded now is silence.
            if r.get("source_perdue"):
                texte += " — flux perdu : silence enregistré"
        self.mode_texte.set_text(texte)
        self.mode_icone.set_visible(mode in etat.CAPTURE)

        # ---- the main button: its role is the daemon's -----------------
        if not self.en_attente:
            self.bouton_contenu.set_label(libelle)
            self.bouton_contenu.set_icon_name(icone)
            for c in ("suggested-action", "destructive-action"):
                self.bouton.remove_css_class(c)
            if classe:
                self.bouton.add_css_class(classe)
            self.bouton.set_sensitive(self.action != "wait")

        # ---- the form: locked while it would change nothing --------------
        if not self.locuteurs_lus:
            # Once: after that the number is the user's.
            self.locuteurs_lus = True
            with self.montre():
                self.locuteurs.set_value(int(r.get("locuteurs_defaut") or 0))
        with self.montre():
            self.ecran.set_active(bool(r.get("ecran")))
        # Read at start(): switching mid-recording would change nothing.
        self.ecran.set_sensitive(not self.recording)
        self.ecran.set_subtitle(
            "Verrouillé pendant l'enregistrement" if self.recording else
            "Chaque changement est gardé, puis lu par le modèle de vision (GPU)"
            if r.get("ecran") else "Coupé : aucun écran gardé, pas de modèle de vision")
        self.locuteurs.set_sensitive(not self.recording)

        # ---- the long run ------------------------------------------------
        self.suit_traitement(r)

        # ---- translation -------------------------------------------------
        tr = r.get("traduction") or {}
        self.traduction_active = tr.get("etat") == "running"
        verrou = not self.recording and not self.traduction_active
        for row in (self.source, self.source_tr):
            row.set_sensitive(verrou)
        self.traduire_contenu.set_label("Arrêter la traduction" if self.traduction_active
                                        else "Démarrer la traduction")
        self.traduire_contenu.set_icon_name("media-playback-stop-symbolic"
                                            if self.traduction_active
                                            else "media-playback-start-symbolic")
        for c in ("suggested-action", "destructive-action"):
            self.traduire.remove_css_class(c)
        self.traduire.add_css_class("destructive-action" if self.traduction_active
                                    else "suggested-action")
        # A running translation can always be stopped, whatever else happens
        # (a summary queued from the CLI used to grey this button out).
        self.traduire.set_sensitive(self.traduction_active
                                    or not (self.recording or self.busy))
        # Asked again while the daemon offers none -- every 30 s.
        if not self.traducteurs and time.monotonic() - self.traducteurs_essai > 30:
            self.traducteurs_essai = time.monotonic()
            self.relis_reglages()

        # ---- the two text zones -----------------------------------------
        blocs = (r.get("direct") or {}).get("blocs") or []
        # The speakers too: names given during a recording rename blocks
        # that are already there (direct._blocs applies the names).
        signe = ((len(blocs), blocs[-1]["debut"], len(blocs[-1]["texte"]),
                  tuple(b["qui"] for b in blocs)) if blocs else None)
        if signe != self.vu_direct:
            self.vu_direct = signe
            self.zone_direct.set_visible_child_name("texte" if blocs else "vide")
            self.redessine(self.transcription, self.defile_direct, "\n\n".join(
                "%s · %s\n%s" % (b["qui"], b["debut"], b["texte"]) for b in blocs))
        lignes = tr.get("lignes") or []
        # ⚠️ A SIGNATURE, NOT THE COUNT: the daemon sends its last 40 lines
        # only, so from the 40th sentence on the count no longer changed.
        signe = ((len(lignes), lignes[-1]["quand"], lignes[-1]["traduction"])
                 if lignes else None)
        if signe != self.vu_tr:
            self.vu_tr = signe
            self.zone_tr.set_visible_child_name("texte" if lignes else "vide")
            # ⚠️ LA TRADUCTION SEULE. ezvk : « il met les deux langues dans le
            # transcript ». L'original ne revient que si la traduction a échoué.
            self.redessine(self.sous_titres, self.defile_tr, "\n".join(
                "%s  %s" % (ligne["quand"], ligne["traduction"] or "(%s)" % ligne["original"])
                for ligne in lignes))

        # ---- reading aloud -------------------------------------------------
        lec = r.get("lecture") or {}
        lecture = lec.get("etat", "idle")
        libelle, icone = {
            "preparing": ("Préparation…", "content-loading-symbolic"),
            "playing": ("Pause", "media-playback-pause-symbolic"),
            "paused": ("Reprendre", "media-playback-start-symbolic"),
        }.get(lecture, ("Lire", "media-playback-start-symbolic"))
        self.lire_contenu.set_label(libelle)
        self.lire_contenu.set_icon_name(icone)
        self.lire.set_sensitive(lecture != "preparing")
        self.barre_lecture.set_revealed(lecture in ("playing", "paused", "preparing"))
        quoi = ("la sélection — %s" % (lec.get("titre") or "")
                if lec.get("session") == "texte"
                else "résumé de %s" % (lec.get("titre") or lec.get("session") or "la dernière séance"))
        self.lecture_titre.set_text("%s : %s" % (
            {"preparing": "Préparation", "paused": "En pause"}.get(lecture, "Lecture"), quoi))
        self.lecture_pause.set_icon_name(icone if lecture != "preparing"
                                         else "media-playback-pause-symbolic")
        nomme(self.lecture_pause, libelle)
        self.lecture_pause.set_sensitive(lecture != "preparing")

        # The daemon sends its last lines: keep what follows the overlap
        # with the previous answer (client.nouvelles_lignes).
        recues = list(r.get("log", []))
        for line in client.nouvelles_lignes(self.log_demon, recues):
            self.log(line)
        self.log_demon = recues

    def suit_traitement(self, r: dict) -> None:
        sid = r.get("processing") or ""
        abandon = r.get("abandon") or ""
        en_cours = sid or abandon
        if en_cours and (self.traitement is None or self.traitement[0] != en_cours):
            self.traitement = (en_cours, time.monotonic())
        if not en_cours and self.traitement is not None:
            fini = self.traitement[0]
            self.traitement = None
            if fini != self.abandon_demande:
                self.toast("Traitement de %s terminé" % fini, "Ouvrir",
                           lambda: self.ouvre_apres(fini))
                self.annonce("Traitement terminé")
                if self.pile.get_visible_child_name() == "seances":
                    self.charge_seances()
            self.abandon_demande = ""
        self.carte.set_visible(bool(en_cours))
        if not en_cours:
            return
        self.spinner.set_visible(True)
        self.traitement_titre.set_text(
            ("Abandon en cours : %s" if abandon and not sid else "Traitement : %s") % en_cours)
        ecoule = hms(time.monotonic() - self.traitement[1])
        # Until the daemon reports a step (P18), the last line of its log.
        derniere = (r.get("log") or [""])[-1]
        self.traitement_etape.set_text("%s · %s" % (ecoule, derniere.split("  ", 1)[-1])
                                       if derniere else ecoule)
        self.abandonner.set_sensitive(bool(sid))

    def ouvre_apres(self, sid: str) -> None:
        def ouvre(r):
            self.montre_seances(r)
            self.seance_ouvrir(sid)
        demande({"cmd": "sessions"}, ouvre, timeout=10)


def main() -> int:
    app = Adw.Application(application_id="org.geshtu.Window")

    def demarrage(a):
        # ⚠️ FORCED DARK THROUGH ADWAITA. `gtk-application-prefer-dark-theme`
        # was the one switch that worked in plain GTK; libadwaita warns that
        # it is unsupported and expects its StyleManager instead.
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    app.connect("startup", demarrage)
    quit_action = Gio.SimpleAction.new("quit", None)
    quit_action.connect("activate", lambda *_: app.quit())
    app.add_action(quit_action)
    # ⚠️ AN EXPLICIT WAY OUT. mango draws no title bar of its own, and geshtu
    # is a single-instance application: Ctrl+Q / Ctrl+W, and Quitter in the
    # menu; the daemon is not affected.
    app.set_accels_for_action("app.quit", ["<Control>q", "<Control>w"])
    app.set_accels_for_action("win.ouvrir", ["<Control>o"])
    app.set_accels_for_action("win.sources", ["<Control>r"])
    app.set_accels_for_action("win.preferences", ["<Control>comma"])
    for i, nom in enumerate(("reunion", "traduction", "seances"), 1):
        app.set_accels_for_action("win.onglet::%s" % nom, ["<Control>%d" % i])
    # ⚠️ ONE WINDOW. Each click on the icon starts geshtu-gui, which activates
    # this instance: a new Window per activation stacked windows, each with its
    # own 1 Hz poll.
    app.connect("activate", lambda a: (a.get_active_window() or Window(a)).present())
    return app.run(None)


if __name__ == "__main__":
    raise SystemExit(main())
