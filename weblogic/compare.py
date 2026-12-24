"""What is different between two captures: in the signals, pulse by pulse, and in what was decoded, like a comparison of two texts."""
from __future__ import annotations

import numpy as np

from .detect import lines

EDGES = 1_000_000                       # of each channel
ITEMS = 20_000                          # of what was decoded, after the part that is equal at the beginning
STEPS = 250


def zero(cap, align: str, chans: list[int]) -> int:
    """The sample of a capture that corresponds to the same one of the other: the trigger (or the beginning), or the first change of any channel."""
    if align == "activity":
        first = [e for c in chans if (e := cap.next_edge(c, 0)) is not None]
        return min(first) if first else 0
    return cap.head.trigger or 0


def signals(a, b, chans: list[int], names: list[str], za: int, zb: int, tolerance: float = 0.02) -> dict:
    """Compares the part of time that both have.  Two pulses are equal if their widths differ in less than two samples or the tolerance."""
    ra, rb = a.rate or 1, b.rate or 1
    before, after = min(za / ra, zb / rb), min((a.count - za) / ra, (b.count - zb) / rb)
    A = lines(a, names, chans, round(za - before * ra), round(za + after * ra), EDGES)
    B = lines(b, names, chans, round(zb - before * rb), round(zb + after * rb), EDGES)
    slack, out = 1.6 / ra + 1.6 / rb, []
    for x, y in zip(A, B):
        ta, tb = (x.e - za) / ra, (y.e - zb) / rb
        n = min(len(ta), len(tb))
        diff = None
        if x.first != y.first:
            diff = {"t": -before, "what": f"it begins {'high' if x.first else 'low'} here and {'high' if y.first else 'low'} in the other"}
        else:
            wa, wb = np.diff(ta[:n]), np.diff(tb[:n])
            bad = np.flatnonzero(np.abs(wa - wb) > np.maximum(slack, tolerance * np.maximum(wa, wb)))
            if n and abs(ta[0] - tb[0]) > max(slack, tolerance * (abs(ta[0]) + before)):
                diff = {"t": float(ta[0]), "a": float(ta[0]), "b": float(tb[0]), "what": "first change"}
            elif len(bad):
                i = int(bad[0])
                diff = {"t": float(ta[i]), "a": float(wa[i]), "b": float(wb[i]), "what": "high" if x.first ^ (i + 1 & 1) else "low"}
            elif len(ta) != len(tb):
                more, t = (ta, "only here") if len(ta) > len(tb) else (tb, "only in the other")
                end = min(x.end, a.count) / ra - za / ra
                if end - more[n] > slack + tolerance * (end + before):      # and not one that fell just outside
                    diff = {"t": float(more[n]), "what": f"{abs(len(ta) - len(tb))} more changes {t}"}
        out.append({"ch": x.ch, "edges": [len(ta), len(tb)], "freq": [_freq(x, ra), _freq(y, rb)], "duty": [_duty(x), _duty(y)], "diff": diff})
    return {"channels": out, "from": -before, "to": after}


def _freq(x, rate):
    r = x.rise
    return float((len(r) - 1) * rate / (r[-1] - r[0])) if len(r) > 1 else None


def _duty(x):
    t = np.concatenate([[x.start], x.e, [x.end]])
    w = np.diff(t)
    return float(w[(0 if x.first else 1)::2].sum() / max(1, x.end - x.start))


def decoded(a: list[tuple], b: list[tuple], ra: float, rb: float, za: int, zb: int, more: bool = False, most: int = 400) -> dict:
    """a, b: [(start, end, row, text)...].  Blocks that are different, in order, with the number of equal ones between them."""
    ids: dict = {}
    A, B = (np.array([ids.setdefault(x[2:], len(ids)) for x in v], np.int64) for v in (a, b))
    pairs, cut = align(A, B)
    na, nb = cut
    hunks, i, j, changed = [], 0, 0, [0, 0]

    def item(v, k, rate, z):
        s, e, row, text = v[k]
        return [(s - z) / rate, (e - z) / rate, f"{row[0]}.{row[1]}", text]
    pairs = np.array(pairs, np.int64).reshape(-1, 2)
    ends = np.vstack([pairs, [[na, nb]]])
    # only where the sequence of equal ones is interrupted
    jump = np.flatnonzero(np.any(np.diff(np.vstack([[[-1, -1]], ends]), axis=0) != 1, axis=1))
    for k in jump.tolist():
        i, j = (ends[k - 1] + 1).tolist() if k else (0, 0)
        x, y = ends[k].tolist()
        if x == i and y == j:
            continue
        changed[0] += x - i
        changed[1] += y - j
        if len(hunks) < most:
            hunks.append({"equal": i if not hunks else None, "ai": i, "bi": j, "a": [item(a, q, ra, za) for q in range(i, min(x, i + 50))], "b": [item(b, q, rb, zb) for q in range(j, min(y, j + 50))],
                          "na": x - i, "nb": y - j, "t": (a[i][0] - za) / ra if i < len(a) else (b[j][0] - zb) / rb if j < len(b) else 0})
    out = {"equal": len(pairs), "only_a": changed[0], "only_b": changed[1], "hunks": hunks, "blocks": len(jump) - (1 if len(jump) and _empty(ends, int(jump[-1])) else 0), "partial": more or na < len(a) or nb < len(b)}
    if len(pairs):
        sa, sb = (np.array([v[k][0] for k in pairs[:, c].tolist()]) for c, v in ((0, a), (1, b)))
        d = (sb - zb) / rb - (sa - za) / ra
        m = float(np.median(d))
        w = int(np.abs(d - m).argmax())
        out["shift"] = {"median": m, "worst": float(d[w] - m), "at": float((sa[w] - za) / ra), "first": [int(sa[0]), int(sb[0])]}
    return out


def _empty(ends, k: int) -> bool:
    i, j = (ends[k - 1] + 1).tolist() if k else (0, 0)
    return ends[k].tolist() == [i, j]


def align(A: np.ndarray, B: np.ndarray) -> tuple[list[tuple[int, int]], tuple[int, int]]:
    """Pairs of equal elements, with the fewest differences (Myers).  If there are too many differences, it advances to the best point it found
    and goes on from there: then it may not be the shortest, but it takes a reasonable time.  Also how much of each was looked at."""
    n = min(len(A), len(B))
    d = np.flatnonzero(A[:n] != B[:n])
    head = int(d[0]) if len(d) else n
    d = np.flatnonzero(A[len(A) - n:][::-1] != B[len(B) - n:][::-1])
    tail = min(int(d[0]) if len(d) else n, n - head)
    pairs = [(i, i) for i in range(head)]
    a, b = A[head:len(A) - tail].tolist(), B[head:len(B) - tail].tolist()
    whole = len(a) <= ITEMS and len(b) <= ITEMS
    if not whole:
        a, b, tail = a[:ITEMS], b[:ITEMS], 0
    x0 = y0 = 0
    while x0 < len(a) and y0 < len(b):
        got, x0, y0 = _myers(a, b, x0, y0)
        pairs += [(x + head, y + head) for x, y in got]
    if whole:
        pairs += [(len(A) - tail + i, len(B) - tail + i) for i in range(tail)]
        return pairs, (len(A), len(B))
    return pairs, (head + len(a), head + len(b))


def _myers(a, b, x0: int, y0: int):
    n, m = len(a) - x0, len(b) - y0
    v, trace = {1: 0}, []
    end = None
    for d in range(STEPS + 1):
        trace.append(dict(v))
        for k in range(-d, d + 1, 2):
            x = v[k + 1] if k == -d or k != d and v.get(k - 1, -1) < v.get(k + 1, -1) else v[k - 1] + 1
            y = x - k
            while x < n and y < m and a[x0 + x] == b[y0 + y]:
                x += 1
                y += 1
            v[k] = x
            if x >= n and y >= m:
                end = (d, k)
                break
        if end:
            break
    if not end:                                                     # too different: as far as it got
        k = max((k for k in v if v[k] <= n and 0 <= v[k] - k <= m and (k + d) % 2 == 0), key=lambda k: 2 * v[k] - k)
        end = (d, k)
    d, k = end
    x, y = v[k], v[k] - k
    stop = (x0 + x, y0 + y)
    got = []
    for q in range(d, -1, -1):
        w = trace[q]
        k = x - y
        p = k + 1 if k == -q or k != q and w.get(k - 1, -1) < w.get(k + 1, -1) else k - 1
        px = w[p] if q else 0
        py = px - p if q else 0
        while x > max(px, 0) and y > max(py, 0) and a[x0 + x - 1] == b[y0 + y - 1]:
            x -= 1
            y -= 1
            got.append((x0 + x, y0 + y))
        x, y = px, py
    return got[::-1], *stop
