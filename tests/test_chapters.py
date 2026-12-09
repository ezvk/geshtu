"""chapters: one chapter without asking for embeddings when everything fits;
no crash on a single slice over the budget; same cuts as before otherwise."""
import types

from geshtu import models
from geshtu.builtin import chapters


def seance(longueurs):
    segs, t = [], 0.0
    for n in longueurs:
        segs.append(models.Segment(start=t, end=t + 10, text=" ".join(["mot"] * n)))
        t += 10
    return types.SimpleNamespace(segments=segs, chapters=[])


def cfg(max_prompt=0):
    return types.SimpleNamespace(engines={"llm": types.SimpleNamespace(max_prompt=max_prompt)},
                                 engine=lambda name: name)


def test_within_budget_one_chapter_and_no_embedding(monkeypatch):
    def interdit(*a):
        raise AssertionError("embeddings asked for a meeting that fits")
    monkeypatch.setattr(chapters.engines, "embed", interdit)
    s = seance([100] * 10)                          # 1 000 words, budget 3 600
    chapters.Chaptering().run(s, cfg(), lambda *a: None)
    assert [(c.start, c.end) for c in s.chapters] == [(0.0, 100.0)]


def test_one_big_slice_over_the_budget_does_not_crash(monkeypatch):
    # slice 1 has 50 words and 400 small slices follow it: 2 050 words for one
    # group of one, over a 1 000-word budget
    monkeypatch.setattr(chapters, "budget_mots", lambda c: 1000)
    monkeypatch.setattr(chapters.engines, "embed",
                        lambda eng, textes: [[1.0, float(i % 2)] for i in range(len(textes))])
    s = seance([50, 50] + [5] * 400 + [50])
    chapters.Chaptering().run(s, cfg(), lambda *a: None)
    assert len(s.chapters) >= 2
    assert s.chapters[0].start == 0.0 and s.chapters[-1].end == s.segments[-1].end
    for a, b in zip(s.chapters, s.chapters[1:]):    # no gap between chapters
        assert b.start >= a.end


def test_cuts_unchanged():
    # the recursion itself, against cuts worked out by hand: deepest trough first
    scores = [0.9, 0.2, 0.8, 0.5, 0.95]
    mots = [1000] * 6
    assert chapters._one(list(range(6)), scores, mots, 2500) == [[0, 1], [2, 3], [4, 5]]
    assert chapters._one(list(range(6)), scores, mots, 6000) == [list(range(6))]
    assert chapters._one([3], scores, [9000] * 6, 2500) == [[3]]
