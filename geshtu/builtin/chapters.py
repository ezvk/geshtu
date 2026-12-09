"""Chaptering by topic, using embeddings — and why it is not optional.

⚠️ THE ACCELERATOR HAS A HARD PROMPT CEILING. Measured on an Intel NPU
(2026-09-19) by bisection: 8192 tokens compiles in 75 s, 9216 is refused in
15 s, and so is 16384. A lighter model does not help -- Mistral-7B, a gigabyte
smaller, fails at exactly the same 9216. It is a compiler constant, not a
memory limit, so it cannot be raised by configuration or firmware.

One hour of speech is 10,000 to 15,000 tokens. The whole transcript therefore
NEVER fits. Chaptering is what makes duration stop being a constraint: only
one chapter is ever submitted at a time. Proven on a 2 h 35 conference.

A meeting that fits the word budget is ONE chapter. One that does not is cut
where consecutive slices are least alike (the deepest similarity trough),
then each half again, until every part fits: a cut lands on a change of
subject rather than at a fixed length, and only where the budget forces one.
"""
from __future__ import annotations

import bisect
import math

from geshtu import engines
from geshtu.models import Chapter

# ⚠️ UN BUDGET DE MOTS, PAS UN NOMBRE DE TRANCHES. La version precedente
# forcait une coupe toutes les 8 tranches, ce qui tenait tant qu une tranche
# faisait deux minutes. Depuis que la transcription coupe aussi sur les
# changements de voix, une tranche fait 55 s en moyenne : le meme 8 forcait
# une coupe toutes les sept minutes, d ou 22 chapitres sur une conference de
# 2 h 35 dont quatre portaient le meme titre.
#
# La contrainte reelle n a jamais ete un nombre de tranches, c est ce qui
# tient dans le modele. On la formule donc en mots -- la seule unite qui ait
# un rapport avec la limite qu on essaie de respecter.
#
# ⚠️ 3600, PAS 4500 : MESURE, PAS ESTIME. Reunion du 2026-11-05 (3 h 35,
# 32 445 mots), tokenizer de Qwen3-30B : 1,91 jeton par mot, prefixes
# « Speaker N: » compris. 4500 mots faisaient donc ~8600 jetons, au-dessus du
# plafond du NPU AVANT meme la consigne. 3600 mots ~ 6900 jetons ; la consigne
# (~150), les titres deja donnes et le resume cumulatif (<= 400 caracteres)
# laissent de la marge sous 8192.
MAX_MOTS = 3600
# The same measure, for an endpoint that declares its own ceiling
# ([engines.llm] max_prompt, in tokens): 1.91 tokens per word, and 1 500
# tokens kept for the instruction, the titles already given and the answer.
# ⚠️ THE WHOLE MEETING IN ONE PROMPT WHEN IT FITS. ezvk, 2026-11-20: « on ne
# peut résumer que sur le gpu, on a besoin du contexte max pour être
# cohérent ». A chapter only exists to fit the model; on the GPU, a meeting
# under the budget is summarised in one piece.
JETONS_PAR_MOT = 1.91
RESERVE = 1500
MIN_SLICES = 2          # evite les chapitres croupions
MOTS_EMBED = 250        # sous le plafond de 512 jetons de l embedder
MIN_MOTS = 40           # below this, a slice joins its neighbour rather than
                        # deciding a topic boundary on its own


def budget_mots(cfg) -> int:
    eng = cfg.engines.get("llm")
    jetons = getattr(eng, "max_prompt", 0) or 0
    if jetons <= RESERVE:
        return MAX_MOTS
    return int((jetons - RESERVE) / JETONS_PAR_MOT)


class Chaptering:
    name = "chapter"
    requires = ("segments",)
    provides = ("chapters",)

    def run(self, session, cfg, report) -> None:
        segs = session.segments
        if not segs:
            report("nothing to chapter")
            return

        # ⚠️ LES TRANCHES MINUSCULES NE FONT PAS DES CHAPITRES. Depuis que la
        # transcription coupe aussi sur les changements de voix, une
        # interjection de trois secondes est une tranche a part entiere --
        # c est voulu pour l attribution. Mais la traiter comme un candidat de
        # chapitre produit « chapter 4 skipped: 7 words » : un chapitre vide
        # dans la note, et une frontiere de sujet decidee sur sept mots, ce
        # qui n a aucun sens. Elles rejoignent le chapitre de leur voisine.
        gros = [i for i, x in enumerate(segs) if len(x.text.split()) >= MIN_MOTS]
        if len(gros) <= MIN_SLICES:
            session.chapters = [Chapter(segs[0].start, segs[-1].end, "", "")]
            report("%d slices, too few to chapter" % len(gros))
            return

        # ⚠️ LE BUDGET COMPTE TOUS LES MOTS, pas seulement ceux des grosses
        # tranches. Chaque petite tranche est comptee avec la grosse qui la
        # precede -- celle dont elle rejoint le chapitre (celles d avant la
        # premiere vont au premier). Mesure du 2026-11-05 : seules 132 tranches
        # sur 2601 depassaient 40 mots, 9 343 mots sur 32 445 ; les chapitres
        # « sous budget » en faisaient 11 091 et 16 629, refuses par le NPU.
        mots = [0] * len(gros)
        for i, x in enumerate(segs):
            mots[max(bisect.bisect_right(gros, i) - 1, 0)] += len(x.text.split())
        budget = budget_mots(cfg)
        # ⚠️ SOUS LE BUDGET, LE RESULTAT EST CONNU : un seul chapitre. Les
        # embeddings ne servent qu a choisir ou couper ; les demander quand
        # rien ne sera coupe demarrait le serveur d embeddings pour rien.
        if sum(mots) <= budget:
            session.chapters = [Chapter(segs[0].start, segs[-1].end, "", "")]
            report("%d words within the %d-word budget: one chapter" % (sum(mots), budget))
            return

        # ⚠️ L EMBEDDER A UN PLAFOND, ET IL REFUSE AU LIEU DE COUPER. harrier
        # sur OVMS (2026-11-20) : « Input length 562 longer than allowed » --
        # un 400 pour une tranche de 334 mots, qui emportait tout le
        # chapitrage. Le sujet d une tranche se lit dans son debut : on
        # n envoie que ses MOTS_EMBED premiers mots (300 passent, mesure).
        vectors = engines.embed(cfg.engine("embed"),
                                [" ".join(segs[i].text.split()[:MOTS_EMBED]) for i in gros])
        scores = [_cosine(vectors[i], vectors[i + 1]) for i in range(len(vectors) - 1)]
        report("%d slices, %d words over the %d-word budget: cut at the deepest troughs"
               % (len(segs), sum(mots), budget))
        groups = _one(list(range(len(gros))), scores, mots, budget)
        # ⚠️ ON REVIENT AUX BORNES REELLES : les groupes portent des indices
        # dans la liste des tranches RETENUES, pas dans la transcription.
        # ⚠️ ET LES CHAPITRES SE SUIVENT SANS TROU : un chapitre finit sur la
        # tranche qui precede la premiere grosse tranche du suivant. Finir sur
        # sa propre derniere grosse tranche laissait hors de tout chapitre les
        # petites tranches d entre-deux -- 170 tranches, 1 407 mots jamais
        # resumes le 2026-11-05.
        bornes = []
        for n, g in enumerate(groups):
            debut = segs[0].start if n == 0 else segs[gros[g[0]]].start
            if n == len(groups) - 1:
                fin = segs[-1].end
            else:
                fin = segs[gros[groups[n + 1][0]] - 1].end
            bornes.append(Chapter(debut, fin, "", ""))
        session.chapters = bornes
        report("%d chapters" % len(session.chapters))


def _one(idx, scores, mots, budget=MAX_MOTS):
    """Cut at the deepest similarity trough inside the group, then recurse:
    this keeps long monologues from becoming one giant chapter.

    ⚠️ ONE SLICE OVER THE BUDGET STAYS ONE CHAPTER. A big slice followed by
    many small ones counts all their words; there is no trough inside a group
    of one, and asking for its minimum crashed the stage -- and the summary
    with it. Too long for the model, that chapter alone fails in the summary
    step (one chapter lost, not the meeting)."""
    if len(idx) < 2 or sum(mots[i] for i in idx) <= budget:
        return [idx]
    _, at = min((scores[i], i) for i in idx[:-1])
    return (_one([i for i in idx if i <= at], scores, mots, budget)
            + _one([i for i in idx if i > at], scores, mots, budget))


def _cosine(a, b):
    num = sum(x * y for x, y in zip(a, b))
    da = math.sqrt(sum(x * x for x in a))
    db = math.sqrt(sum(y * y for y in b))
    return num / (da * db) if da and db else 0.0


PLUGIN = Chaptering
