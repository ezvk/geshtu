"""ecran.Detecteur: the faster voit() keeps EXACTLY the same pictures.

The reference below is voit() as it was at 1ecfa8d (per-pixel Counters),
kept verbatim so any drift in the optimised version shows up here.
"""
import collections
import random

import pytest

from geshtu import ecran
from geshtu.ecran import GRILLE


class Reference(ecran.Detecteur):

    def _cellule(self, i, w, h):
        x, y = i % w, i // w
        return (y * GRILLE[1] // h) * GRILLE[0] + (x * GRILLE[0] // w)

    def voit(self, gris, w, h):
        if self.prev is None or len(self.prev) != len(gris):
            self.prev = self.ref = gris
            self.attente, self.calme = True, 0
            self.histoire = {c: collections.deque(maxlen=60)
                             for c in range(GRILLE[0] * GRILLE[1])}
            return False
        p = self.r.pixel
        bouge_cell = collections.Counter()
        ecart_cell = collections.Counter()
        taille = collections.Counter()
        for i in range(len(gris)):
            c = self._cellule(i, w, h)
            taille[c] += 1
            g = gris[i]
            if abs(g - self.prev[i]) > p:
                bouge_cell[c] += 1
            if abs(g - self.ref[i]) > p:
                ecart_cell[c] += 1
        bouges = {c for c in self.histoire if bouge_cell[c] > 0.02 * max(taille[c], 1)}
        local = len(bouges) < len(self.histoire) // 4
        for c, hist in self.histoire.items():
            hist.append(local and c in bouges)
        vivants = {c for c, hist in self.histoire.items() if sum(hist) >= self.r.vivant}
        regardes = sum(n for c, n in taille.items() if c not in vivants) or 1
        bouge = sum(n for c, n in bouge_cell.items() if c not in vivants) / regardes
        change = any(n > self.r.cellule * taille[c]
                     for c, n in ecart_cell.items() if c not in vivants)
        self.prev = gris
        if change:
            self.attente = True
        self.calme = self.calme + 1 if bouge < self.r.mouvement else 0
        if self.attente and self.calme >= self.r.stable:
            self.ref, self.attente = gris, False
            return True
        return False


def film(w, h, n, graine):
    """Slides that change now and then, a bullet revealed, sensor noise, and
    a camera tile in a corner that never holds still."""
    rnd = random.Random(graine)
    fond = [rnd.randrange(256) for _ in range(w * h)]
    images = []
    for t in range(n):
        if rnd.random() < 0.08:                       # a new slide
            fond = [rnd.randrange(256) for _ in range(w * h)]
        if rnd.random() < 0.05:                       # a bullet revealed
            x0, y0 = rnd.randrange(w), rnd.randrange(h)
            for y in range(y0, min(h, y0 + 2)):
                for x in range(x0, min(w, x0 + 4)):
                    fond[y * w + x] = 255 - fond[y * w + x]
        img = [min(255, max(0, v + rnd.randint(-3, 3))) for v in fond]
        if rnd.random() < 0.4:                        # a cursor, a scroll: near the thresholds
            x0, y0 = rnd.randrange(w), rnd.randrange(h)
            d = rnd.randint(15, 40) * rnd.choice((-1, 1))
            for y in range(y0, min(h, y0 + rnd.randint(1, h))):
                for x in range(x0, min(w, x0 + rnd.randint(1, w))):
                    img[y * w + x] = min(255, max(0, img[y * w + x] + d))
        for y in range(h // 4):                       # the camera tile
            for x in range(w - w // 5, w):
                img[y * w + x] = rnd.randrange(256)
        images.append(bytes(img))
    return images


@pytest.mark.parametrize("w, h, graine", [
    (40, 30, 1), (37, 23, 2), (160, 90, 3),
    (5, 4, 4),       # fewer pixels than cells: some cells are empty
])
def test_same_pictures_as_before(w, h, graine):
    images = film(w, h, 150, graine)
    reglages = ecran.Reglages(stable=1, vivant=3)
    for r in (ecran.Reglages(), reglages):
        a, b = Reference(r), ecran.Detecteur(r)
        avant = [a.voit(g, w, h) for g in images]
        apres = [b.voit(g, w, h) for g in images]
        assert apres == avant
        assert any(avant) or w * h < 48


def test_same_after_a_size_change():
    images = film(40, 30, 60, 5) + film(30, 20, 60, 6) + film(40, 30, 60, 7)
    dims = [(40, 30)] * 60 + [(30, 20)] * 60 + [(40, 30)] * 60
    a, b = Reference(), ecran.Detecteur()
    assert ([b.voit(g, *d) for g, d in zip(images, dims)]
            == [a.voit(g, *d) for g, d in zip(images, dims)])


def test_grey_conversion_unchanged(monkeypatch):
    rnd = random.Random(8)
    w, h = 13, 7
    rgb = bytes(rnd.randrange(256) for _ in range(w * h * 3))
    attendu = bytes((rgb[i] * 299 + rgb[i + 1] * 587 + rgb[i + 2] * 114) // 1000
                    for i in range(0, len(rgb), 3))
    import subprocess
    import types
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(
        returncode=0, stdout=b"P6\n%d %d\n255\n" % (w, h) + rgb, stderr=b""))
    assert ecran._vignette(["grim"]) == (attendu, w, h)
