"""Transcription stage: mix the tracks, slice on silence, send each slice."""
from __future__ import annotations

from geshtu import audio
from geshtu import engines
from geshtu.models import Segment
# Whisper s known inventions on near-silence, shared with the live views.
from geshtu.traduction import FANTOMES

TARGET = 120.0          # seconds aimed at per slice
SUITE = 5               # failures in a row that mean the server is down


class Transcribe:
    name = "transcribe"
    requires = ()
    provides = ("segments",)

    def run(self, session, cfg, report) -> None:
        if not audio.ensure_mixed(session, cfg, report):
            return
        if audio.is_silent(session.mixed):
            report("the mix is silent -- refusing to transcribe")
            return

        total = audio.duration(session.mixed)
        cuts = audio.silence_cuts(session.mixed)
        bounds = _bounds(cuts, total, session.turns)
        report("%d slices over %.0f s" % (len(bounds), total))

        engine = cfg.engine("asr")
        work = session.root / "slices"
        work.mkdir(exist_ok=True)
        session.segments = []
        # ⚠️ ONE SLICE THAT FAILS MUST NOT COST THE MEETING. A 500 from the
        # model server on slice 300 of 800 raised out of the stage: no
        # chapters, no note, for one bad request. A slice that fails is now a
        # hole, counted and said in the log (ezvk's call: in the log only, not
        # in the note). But a server that is DOWN fails every slice, and each
        # failure can take a full timeout: after SUITE failures in a row the
        # stage stops -- raising when nothing was transcribed at all (the
        # stage then failed, as before), keeping what it has otherwise.
        # ⚠️ AND A SHORT MEETING WHERE EVERY SLICE FAILED fails too: three
        # slices never make SUITE in a row, and an empty transcript is not a
        # success. The slice is a hole whether ffmpeg or the server failed.
        perdues: list[tuple[float, float]] = []
        de_suite = 0
        for i, (start, end) in enumerate(bounds):
            try:
                piece = audio.slice_out(session.mixed, work / ("%03d.wav" % i),
                                        start, end, cfg.rate)
                text = engines.transcribe(engine, piece, session.langue_entree or None)
            except Exception as exc:                     # noqa: BLE001
                perdues.append((start, end))
                de_suite += 1
                report("  slice %d/%d failed: %s" % (i + 1, len(bounds), exc))
                if de_suite == len(bounds):
                    raise
                if de_suite >= SUITE:
                    if not session.segments:
                        raise
                    perdues += bounds[i + 1:]
                    report("⚠️  %d slices failed in a row -- the model server looks "
                           "down, transcription stopped at slice %d/%d"
                           % (SUITE, i + 1, len(bounds)))
                    break
                continue
            de_suite = 0
            # ⚠️ A SLICE THAT SAYS ONLY « Merci. » IS SILENCE. Seen on the
            # 2026-10-20 meeting note: dozens of lone « Merci. » on the quiet
            # gaps, the known Whisper invention the live views already drop.
            # Only a WHOLE slice equal to one is dropped -- a real « merci »
            # inside speech stays.
            if not text or text.strip().lower() in FANTOMES:
                continue
            seg = Segment(start=start, end=end, text=text)
            seg.speaker = _qui(session.turns, start, end)
            session.segments.append(seg)
            report("  slice %d/%d  %.0f-%.0f s  %d words%s"
                   % (i + 1, len(bounds), start, end, len(text.split()),
                      "  " + seg.speaker if seg.speaker else ""))
        if perdues:
            report("⚠️  %d slices lost (%.0f s) -- the transcript has holes; "
                   "reprocess the session to try them again"
                   % (len(perdues), sum(b - a for a, b in perdues)))


def _qui(turns, start, end):
    """Le locuteur qui occupe le plus cette tranche.

    ⚠️ AU PLUS GRAND RECOUVREMENT, pas au premier qui commence : une tranche
    coupee sur un silence commence regulierement dans la traine du precedent.
    """
    best, meilleur = None, 0.0
    for t in turns:
        part = min(end, t.end) - max(start, t.start)
        if part > meilleur:
            best, meilleur = t.speaker, part
    return best


def _bounds(cuts: list[float], total: float,
            turns=()) -> list[tuple[float, float]]:
    """Group silence points into slices of roughly TARGET seconds.

    ⚠️ CUT ON SILENCE, NEVER AT A FIXED INTERVAL: a fixed cut slices through
    a word and the engine returns two confident halves of nothing.

    ⚠️ AND CUT AT EVERY CHANGE OF VOICE, whatever the length. ezvk, on a
    conference recording: "là y a des questions du public". A question lasts
    a few seconds inside a stretch of lecture; with slices cut only on
    silence, it lands in the middle of a two-minute block and the speaker
    who occupies most of that block takes the credit. Measured before this
    change: three speakers found, one single label in the whole note.
    """
    if total <= 0:
        return []
    frontieres = {0.0, total}
    for t in turns:
        # ⚠️ Les bornes de tour, meme tres rapprochees : c est exactement ce
        # qu on veut conserver ici.
        if 0.0 < t.start < total:
            frontieres.add(round(t.start, 3))
        if 0.0 < t.end < total:
            frontieres.add(round(t.end, 3))

    if not turns:
        if total <= TARGET or not cuts:
            return [(0.0, total)]
        bornes, debut = [], 0.0
        for c in cuts:
            if c - debut >= TARGET:
                bornes.append((debut, c))
                debut = c
        if total - debut > 1.0:
            bornes.append((debut, total))
        return bornes or [(0.0, total)]

    # avec des tours : on decoupe d abord par locuteur, puis on aere les
    # longues plages sur les silences pour ne pas depasser le plafond du
    # moteur de transcription
    points = sorted(frontieres)
    bornes = []
    for a, b in zip(points, points[1:]):
        if b - a < 0.2:
            continue
        debut = a
        for c in cuts:
            if a < c < b and c - debut >= TARGET:
                bornes.append((debut, c))
                debut = c
        if b - debut > 0.2:
            bornes.append((debut, b))
    return bornes or [(0.0, total)]


PLUGIN = Transcribe
