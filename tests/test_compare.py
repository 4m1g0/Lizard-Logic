import difflib
import random

import numpy as np
import pytest

from weblogic import compare, demo
from test_core import make


def lcs(a, b):
    t = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            t[i + 1][j + 1] = t[i][j] + 1 if x == y else max(t[i][j + 1], t[i + 1][j])
    return t[-1][-1]


def test_alignment_is_the_best_one():
    rnd = random.Random(2)
    for _ in range(600):
        a, b = ([rnd.randrange(4) for _ in range(rnd.randint(0, 14))] for _ in range(2))
        p, cut = compare.align(np.array(a, np.int64), np.array(b, np.int64))
        assert cut == (len(a), len(b)) and all(a[i] == b[j] for i, j in p) and len(p) == lcs(a, b), (a, b, p)
        assert all(x[0] < y[0] and x[1] < y[1] for x, y in zip(p, p[1:]))


def test_very_different_sequences_take_a_reasonable_time():
    import time
    r = np.random.default_rng(1)
    a, b = r.integers(0, 200, 30_000), r.integers(0, 200, 30_000)
    t = time.perf_counter()
    p, cut = compare.align(a, b)
    assert time.perf_counter() - t < 15 and cut == (compare.ITEMS, compare.ITEMS) and all(a[i] == b[j] for i, j in p)
    c = np.delete(a, [100, 15_000]).copy()
    c[20_000] = 999
    p, cut = compare.align(a, c)
    assert len(p) == 30_000 - 3 and cut == (30_000, 29_998)


def test_decoded():
    seq = lambda texts, step=100: [(i * step, i * step + 50, (0, 1), t) for i, t in enumerate(texts)]
    a = seq("Start 48 A 01 02 03 Stop Start 49 Stop".split())
    b = seq("Start 48 A 01 FF 03 Stop Start 49 A Stop".split())
    r = compare.decoded(a, b, 1000, 1000, 0, 0)
    assert (r["equal"], r["only_a"], r["only_b"], r["blocks"]) == (9, 1, 2, 2) and not r["partial"]
    h = r["hunks"]
    assert [x[3] for x in h[0]["a"]] == ["02"] and [x[3] for x in h[0]["b"]] == ["FF"] and h[0]["t"] == 0.4
    assert h[1]["a"] == [] and [x[3] for x in h[1]["b"]] == ["A"]
    assert r["shift"]["worst"] == pytest.approx(0.1)
    same = compare.decoded(a, a, 1000, 1000, 0, 0)
    assert same["hunks"] == [] and same["blocks"] == 0 and same["equal"] == len(a)
    assert compare.decoded([], b, 1, 1, 0, 0)["only_b"] == len(b) and compare.decoded([], [], 1, 1, 0, 0)["equal"] == 0


def test_signals(tmp_path):
    p = demo.pattern(4_000_000)
    a = make(tmp_path, p, 4_000_000, "a")
    q = demo.pattern(8_000_000)                                          # the same at another rate
    r = compare.signals(a, make(tmp_path, q, 8_000_000, "b"), list(range(8)), demo.NAMES, 0, 0)
    assert all(c["diff"] is None for c in r["channels"]), r
    x = p.copy()
    x[300_000:300_020] ^= 1 << 2                                         # a pulse that was not there
    r = compare.signals(a, make(tmp_path, x, 4_000_000, "c"), list(range(8)), demo.NAMES, 0, 0)
    bad = [c for c in r["channels"] if c["diff"]]
    assert [c["ch"] for c in bad] == [2] and bad[0]["edges"][1] == bad[0]["edges"][0] + 2
    d = make(tmp_path, np.concatenate([np.full(7777, p[0], np.uint8), p]), 4_000_000, "d")       # the same, later
    z = [compare.zero(c, "activity", list(range(8))) for c in (a, d)]
    assert z[1] - z[0] == 7777
    r = compare.signals(a, d, list(range(8)), demo.NAMES, *z)
    assert all(c["diff"] is None for c in r["channels"])
    assert any(c["diff"] for c in compare.signals(a, d, list(range(8)), demo.NAMES, 0, 0)["channels"])
