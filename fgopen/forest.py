"""Dependency-free random forest (histogram CART) small enough to run on an
ESP32. Trees are flattened into arrays so the same model is evaluated by
Python (server) and C++ (firmware, generated header)."""

import json
import math
import random
import struct


class Tree:
    def __init__(self):
        self.feat, self.thr, self.left, self.right, self.leaf = [], [], [], [], []

    def _new(self):
        for a in (self.feat, self.thr, self.left, self.right, self.leaf):
            a.append(None)
        return len(self.feat) - 1

    def predict(self, x):
        i = 0
        while self.feat[i] >= 0:
            i = self.left[i] if x[self.feat[i]] <= self.thr[i] else self.right[i]
        return self.leaf[i]


def _f32(v):
    return struct.unpack("<f", struct.pack("<f", v))[0]


def _gini(counts, n):
    return 1.0 - sum((c / n) ** 2 for c in counts) if n else 0.0


def _bins(X, n_bins):
    """Per-feature candidate thresholds from quantiles."""
    nf = len(X[0])
    out = []
    for f in range(nf):
        col = sorted(r[f] for r in X)
        # thresholds are stored as float32 so C++ (float arrays) and Python
        # compare against bit-identical values
        qs = sorted({_f32(col[int(len(col) * k / n_bins)]) for k in range(1, n_bins)})
        out.append(qs)
    return out


def _grow(tree, X, y, idx, depth, cfg, thresholds, rng, n_cls):
    node = tree._new()
    counts = [0] * n_cls
    for i in idx:
        counts[y[i]] += 1
    n = len(idx)
    if depth >= cfg["max_depth"] or n < 2 * cfg["min_leaf"] or max(counts) == n:
        tree.feat[node] = -1
        tree.leaf[node] = [round(c / n, 4) for c in counts]
        return node
    parent = _gini(counts, n)
    best = (0.0, None, None)
    feats = rng.sample(range(len(X[0])), cfg["mtry"])
    for f in feats:
        th = thresholds[f]
        if not th:
            continue
        # histogram: class counts per threshold bucket
        hist = [[0] * n_cls for _ in range(len(th) + 1)]
        for i in idx:
            v = X[i][f]
            lo, hi = 0, len(th)
            while lo < hi:  # first threshold >= v
                mid = (lo + hi) // 2
                if th[mid] < v:
                    lo = mid + 1
                else:
                    hi = mid
            hist[lo][y[i]] += 1
        left = [0] * n_cls
        nl = 0
        for b in range(len(th)):
            for c in range(n_cls):
                left[c] += hist[b][c]
            nl += sum(hist[b])
            nr = n - nl
            if nl < cfg["min_leaf"] or nr < cfg["min_leaf"]:
                continue
            right = [counts[c] - left[c] for c in range(n_cls)]
            gain = parent - (nl * _gini(left, nl) + nr * _gini(right, nr)) / n
            if gain > best[0]:
                best = (gain, f, th[b])
    if best[1] is None or best[0] < 1e-6:
        tree.feat[node] = -1
        tree.leaf[node] = [round(c / n, 4) for c in counts]
        return node
    _, f, t = best
    li = [i for i in idx if X[i][f] <= t]
    ri = [i for i in idx if X[i][f] > t]
    tree.feat[node], tree.thr[node] = f, t
    tree.left[node] = _grow(tree, X, y, li, depth + 1, cfg, thresholds, rng, n_cls)
    tree.right[node] = _grow(tree, X, y, ri, depth + 1, cfg, thresholds, rng, n_cls)
    return node


class Forest:
    def __init__(self, trees=None, classes=None, features=None):
        self.trees = trees or []
        self.classes = classes or []
        self.features = features or []

    @classmethod
    def train(cls, X, y, classes, features, n_trees=12, max_depth=9, min_leaf=8,
              mtry=None, n_bins=48, sample_frac=0.6, seed=7):
        rng = random.Random(seed)
        cfg = {"max_depth": max_depth, "min_leaf": min_leaf,
               "mtry": mtry or max(1, int(math.sqrt(len(features)) + 1))}
        thresholds = _bins(X, n_bins)
        trees = []
        for _ in range(n_trees):
            idx = [rng.randrange(len(X)) for _ in range(int(len(X) * sample_frac))]
            t = Tree()
            _grow(t, X, y, idx, 0, cfg, thresholds, rng, len(classes))
            trees.append(t)
        return cls(trees, classes, features)

    def proba(self, x):
        acc = [0.0] * len(self.classes)
        for t in self.trees:
            for c, p in enumerate(t.predict(x)):
                acc[c] += p
        return [a / len(self.trees) for a in acc]

    # ---- persistence ----------------------------------------------------
    def to_json(self):
        return json.dumps({
            "classes": self.classes, "features": self.features,
            "trees": [{"feat": t.feat, "thr": t.thr, "left": t.left, "right": t.right,
                       "leaf": t.leaf} for t in self.trees]})

    @classmethod
    def from_json(cls, s):
        d = json.loads(s)
        trees = []
        for td in d["trees"]:
            t = Tree()
            t.feat, t.thr, t.left, t.right, t.leaf = td["feat"], td["thr"], td["left"], td["right"], td["leaf"]
            trees.append(t)
        return cls(trees, d["classes"], d["features"])

    def to_c_header(self):
        """Flatten all trees into const arrays for fg_forest.cpp."""
        feat, thr, left, right, leaf_idx, leaves, roots = [], [], [], [], [], [], []
        for t in self.trees:
            off = len(feat)
            roots.append(off)
            for i in range(len(t.feat)):
                feat.append(t.feat[i])
                thr.append(t.thr[i] if t.thr[i] is not None else 0.0)
                left.append(off + t.left[i] if t.feat[i] >= 0 else -1)
                right.append(off + t.right[i] if t.feat[i] >= 0 else -1)
                if t.feat[i] < 0:
                    leaf_idx.append(len(leaves) // len(self.classes))
                    leaves.extend(t.leaf[i])
                else:
                    leaf_idx.append(-1)

        def arr(name, ctype, vals, fmt):
            body = ",".join(fmt(v) for v in vals)
            return f"static const {ctype} {name}[{len(vals)}] = {{{body}}};\n"

        h = ["// Generated by ml/train.py — do not edit.\n#pragma once\n#include <stdint.h>\n",
             f"#define FG_N_TREES {len(self.trees)}\n#define FG_N_CLASSES {len(self.classes)}\n",
             f"#define FG_N_NODES {len(feat)}\n",
             "// classes: " + ", ".join(self.classes) + "\n",
             arr("FG_ROOT", "int16_t", roots, str),
             arr("FG_FEAT", "int8_t", feat, str),
             arr("FG_THR", "float", thr, lambda v: repr(float(v)) + "f"),
             arr("FG_LEFT", "int16_t", left, str),
             arr("FG_RIGHT", "int16_t", right, str),
             arr("FG_LEAF", "int16_t", leaf_idx, str),
             arr("FG_LEAF_P", "float", leaves, lambda v: repr(float(v)) + "f")]
        return "".join(h)
