"""Train the edge classifier on synthetic episodes and export it.

    python3 -m ml.train            # writes models/forest.json + firmware header

Prints tick-level confusion matrix and episode-level metrics (wildfire
detection latency, false-alarm rate on non-fire episodes).
"""

import os
import random
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fgopen.episodes import episode  # noqa: E402
from fgopen.features import FEATURES, FeatureExtractor  # noqa: E402
from fgopen.forest import Forest  # noqa: E402
from fgopen.variables import CLASSES, CLASS_INDEX  # noqa: E402

MIX = {"background": 70, "wildfire": 80, "cigarette": 60, "vehicle_exhaust": 50,
       "dust_pollen": 45, "fog": 30, "incense": 90, "charcoal_bbq": 90}
WARMUP_S = 600


def run_episode(rng, kind):
    dt = rng.choice([10.0, 10.0, 30.0])
    fx = FeatureExtractor()
    rows = []
    t0 = None
    for t, r, y in episode(rng, kind, duration_s=rng.uniform(4800, 7200), dt=dt):
        t0 = t if t0 is None else t0
        f = fx.update(t, r)
        if t - t0 >= WARMUP_S:
            rows.append((t, f, y))
    return rows


def build(seed, scale=1.0):
    rng = random.Random(seed)
    eps = []
    for kind, n in MIX.items():
        for _ in range(max(1, int(n * scale))):
            eps.append((kind, run_episode(rng, kind)))
    return eps


def flatten(eps, rng, bg_keep=0.12):
    X, y = [], []
    for kind, rows in eps:
        for _, f, lab in rows:
            if lab == 0 and rng.random() > bg_keep:
                continue
            X.append(f)
            y.append(lab)
    return X, y


def evaluate(model, eps, thresh=0.5):
    n = len(CLASSES)
    cm = [[0] * n for _ in range(n)]
    latencies, missed, fa = [], 0, {k: [0, 0] for k in MIX if k != "wildfire"}
    for kind, rows in eps:
        consec, fired, first_fire_t, alarm_t = 0, False, None, None
        for t, f, lab in rows:
            p = model.proba(f)
            pred = max(range(n), key=lambda c: p[c])
            cm[lab][pred] += 1
            if lab == CLASS_INDEX["wildfire"] and first_fire_t is None:
                first_fire_t = t
            consec = consec + 1 if p[CLASS_INDEX["wildfire"]] >= thresh else 0
            if consec >= 2 and not fired:
                fired, alarm_t = True, t
        if kind == "wildfire":
            if fired and first_fire_t is not None:
                latencies.append(max(0.0, alarm_t - first_fire_t) / 60)
            else:
                missed += 1
        else:
            fa[kind][0] += fired
            fa[kind][1] += 1
    return cm, latencies, missed, fa


def report(cm, latencies, missed, fa):
    w = max(len(c) for c in CLASSES)
    print("\nconfusion matrix (rows = truth, cols = predicted)")
    print(" " * (w + 1) + " ".join(f"{c[:6]:>7}" for c in CLASSES) + "   recall")
    for i, c in enumerate(CLASSES):
        tot = sum(cm[i]) or 1
        print(f"{c:>{w}} " + " ".join(f"{v:7d}" for v in cm[i]) + f"   {cm[i][i] / tot:6.1%}")
    for j, c in enumerate(CLASSES):
        col = sum(cm[i][j] for i in range(len(CLASSES))) or 1
        print(f"  precision {c:<16} {cm[j][j] / col:6.1%}")
    lat = sorted(latencies)
    if lat:
        print(f"\nwildfire episodes: detected {len(lat)}/{len(lat) + missed}; "
              f"latency after smoke reaches sensor: median {lat[len(lat) // 2]:.1f} min, "
              f"p90 {lat[int(len(lat) * 0.9)]:.1f} min")
    for k, (a, n) in fa.items():
        print(f"false wildfire alarms on {k:<16} episodes: {a}/{n}")


def main():
    t = time.time()
    train = build(seed=1)
    X, y = flatten(train, random.Random(2))
    print(f"training rows: {len(X)}  ({time.time() - t:.1f}s to simulate)")
    t = time.time()
    model = Forest.train(X, y, CLASSES, FEATURES, n_trees=24, max_depth=11, min_leaf=6)
    print(f"trained {len(model.trees)} trees in {time.time() - t:.1f}s, "
          f"{sum(len(tr.feat) for tr in model.trees)} nodes")
    test = build(seed=99, scale=0.5)
    report(*evaluate(model, test))
    os.makedirs(os.path.join(ROOT, "models"), exist_ok=True)
    with open(os.path.join(ROOT, "models", "forest.json"), "w") as fh:
        fh.write(model.to_json())
    hdr = os.path.join(ROOT, "firmware", "lib", "fgcore", "fg_model.h")
    os.makedirs(os.path.dirname(hdr), exist_ok=True)
    with open(hdr, "w") as fh:
        fh.write(model.to_c_header())
    print(f"\nwrote models/forest.json and {os.path.relpath(hdr, ROOT)}")


if __name__ == "__main__":
    main()
