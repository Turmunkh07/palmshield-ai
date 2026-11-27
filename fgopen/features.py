"""Feature extraction from the 18-variable stream.

Mirrored 1:1 in firmware/lib/fgcore/fg_features.cpp. Any change here must be
made there too; tests/test_firmware_parity.py compiles the C++ on the host and
checks both produce the same features and class probabilities.

Works with irregular sampling (10 s edge ticks, 30 s burst uplinks, 300 s
normal uplinks), so the same extractor runs on the device and on the server.
"""

import math

FEATURES = [
    "d_pm25", "log_pm25", "r_pm1_pm25", "r_pm10_pm25", "tps", "fine_frac",
    "voc_index", "nox_index", "d_raw_voc", "d_raw_nox", "d_temp", "rh",
    "persist", "slope_pm25", "cv_pm25", "voc_per_pm", "elev_min",
]
N_FEATURES = len(FEATURES)

WINDOW_S = 360.0       # 6 min feature window
BASE_TAU_S = 7200.0    # 2 h baseline time constant
ELEV_PM = 5.0          # µg/m³ above baseline counts as "elevated"
ELEV_GAP_S = 240.0     # an elevation episode survives gaps shorter than this
MAX_WIN = 64


class FeatureExtractor:
    def __init__(self):
        self.base = None       # pm2p5, raw_voc, raw_nox, temp
        self.win = []          # (ts, d_pm25, pm25)
        self.last_ts = None
        self.elev_start = None
        self.last_elev_ts = None

    def update(self, ts: float, r: dict) -> list[float]:
        pm25 = r["pm2p5"]
        if self.base is None:
            self.base = [pm25, r["raw_voc"], r["raw_nox"], r["temp"]]
            self.last_ts = ts
        dt = max(0.0, ts - self.last_ts)
        self.last_ts = ts
        b = self.base
        d_pm25 = pm25 - b[0]
        quiet = d_pm25 < ELEV_PM and r["voc_index"] < 150 and r["nox_index"] < 20
        if quiet:  # only learn the baseline from quiet air
            a = 1 - math.exp(-dt / BASE_TAU_S) if dt > 0 else 0.0
            b[0] += a * (pm25 - b[0])
            b[1] += a * (r["raw_voc"] - b[1])
            b[2] += a * (r["raw_nox"] - b[2])
            b[3] += a * (r["temp"] - b[3])

        # elevation episode tracking (survives short gaps / plume meander)
        if d_pm25 >= ELEV_PM:
            if self.elev_start is None or ts - self.last_elev_ts > ELEV_GAP_S:
                self.elev_start = ts
            self.last_elev_ts = ts
        elif self.last_elev_ts is not None and ts - self.last_elev_ts > ELEV_GAP_S:
            self.elev_start = None
        elev_min = 0.0 if self.elev_start is None else min(60.0, (ts - self.elev_start) / 60)

        self.win.append((ts, d_pm25, pm25))
        while self.win and (ts - self.win[0][0] > WINDOW_S or len(self.win) > MAX_WIN):
            self.win.pop(0)
        n = len(self.win)
        persist = sum(1 for w in self.win if w[1] >= ELEV_PM) / n
        third = max(1, n // 3)
        early = sum(w[1] for w in self.win[:third]) / third
        late = sum(w[1] for w in self.win[-third:]) / third
        span_min = max(1.0, (self.win[-1][0] - self.win[0][0]) / 60)
        slope = (late - early) / span_min
        mean = sum(w[2] for w in self.win) / n
        var = sum((w[2] - mean) ** 2 for w in self.win) / n
        cv = math.sqrt(var) / (mean + 1.0)

        return [
            d_pm25,
            math.log1p(max(0.0, pm25)),
            r["pm1p0"] / (pm25 + 0.5),
            r["pm10p0"] / (pm25 + 0.5),
            r["tps"],
            r["nc0p5"] / (r["nc10p0"] + 0.1),
            r["voc_index"],
            r["nox_index"],
            (b[1] - r["raw_voc"]) / 1000.0,
            (r["raw_nox"] - b[2]) / 1000.0,
            r["temp"] - b[3],
            r["rh"],
            persist,
            slope,
            cv,
            (r["voc_index"] - 100.0) / (max(0.0, d_pm25) + 5.0),
            elev_min,
        ]
