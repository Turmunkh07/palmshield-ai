"""Physically-motivated model of a SEN55 under a forest canopy.

Everything here is *synthetic*: it exists so the classifier, firmware logic and
server can be developed and tested before field data exists. Replace the
training set with labelled field recordings (controlled burns, smokers, road
traffic, dust, fog) before trusting the model in production.

Aerosols are lognormal size distributions; the SEN55's optical counter sees
particles >= 0.3 µm. Each source is specified by its PM2.5 mass increment at
the sensor (µg/m³); the module derives PM1/4/10, number concentrations and
typical particle size from the distribution. Gases go through an SGP41-like
MOX model plus an emulation of Sensirion's adaptive VOC/NOx index.
"""

import math
import random

from .variables import VARIABLES

SQRT2 = math.sqrt(2)


def _phi(z):
    return 0.5 * (1 + math.erf(z / SQRT2))


class Aerosol:
    """Lognormal aerosol; precomputes SEN55 response per µg/m³ of PM2.5."""

    def __init__(self, name, cmd, gsd, rho):
        self.name, self.cmd, self.gsd, self.rho = name, cmd, gsd, rho
        lg = math.log(gsd)
        mmd = cmd * math.exp(3 * lg * lg)
        fm = lambda d: _phi(math.log(d / mmd) / lg)  # mass fraction below d
        fn = lambda d: _phi(math.log(d / cmd) / lg)  # number fraction below d
        m_tot = 1.0 / fm(2.5)  # total mass per unit PM2.5
        mean_d3 = math.exp(3 * math.log(cmd) + 4.5 * lg * lg)
        n_tot = m_tot / (rho * math.pi / 6 * mean_d3)  # #/cm³ per µg/m³
        self.pm = {x: m_tot * fm(x) for x in (1.0, 2.5, 4.0, 10.0)}
        lo = fn(0.3)
        self.nc = {x: n_tot * (fn(x) - lo) for x in (0.5, 1.0, 2.5, 4.0, 10.0)}
        # number-weighted mean diameter of counted particles (0.3–10 µm)
        edges = [0.3 * (10 / 0.3) ** (i / 60) for i in range(61)]
        sn = sdn = 0.0
        for a, b in zip(edges, edges[1:]):
            n = fn(b) - fn(a)
            sn += n
            sdn += n * math.sqrt(a * b)
        self.counted = n_tot * sn
        self.sum_dn = n_tot * sdn


AEROSOLS = {
    "background": Aerosol("background", 0.11, 2.0, 1.6),
    "coarse_bg": Aerosol("coarse_bg", 1.6, 2.0, 2.0),
    "wildfire": Aerosol("wildfire", 0.13, 1.75, 1.3),
    "haze": Aerosol("haze", 0.22, 1.55, 1.4),
    "cigarette": Aerosol("cigarette", 0.18, 1.5, 1.1),
    "vehicle_exhaust": Aerosol("vehicle_exhaust", 0.07, 1.9, 1.0),
    "dust_pollen": Aerosol("dust_pollen", 1.2, 2.1, 2.2),
    "fog": Aerosol("fog", 4.0, 1.6, 1.0),
    # UAE-specific nuisance smokes
    "incense": Aerosol("incense", 0.11, 1.6, 1.2),        # bakhoor / oud on charcoal discs
    "charcoal_bbq": Aerosol("charcoal_bbq", 0.09, 1.8, 1.3),  # shisha coals, BBQ
}

# gas co-emission per µg/m³ PM2.5 at the sensor: (VOC ppb, NOx ppb, °C heat)
GAS = {
    "wildfire": (0.55, 0.06, 0.004),
    "haze": (0.08, 0.02, 0.0),
    "cigarette": (1.6, 0.03, 0.0),
    "vehicle_exhaust": (0.6, 4.0, 0.0),
    "dust_pollen": (0.0, 0.0, 0.0),
    "fog": (0.0, 0.0, 0.0),
    "incense": (3.2, 0.03, 0.0),       # resin aromatics: very VOC-rich per µg of smoke
    "charcoal_bbq": (1.4, 0.9, 0.0),   # CO-heavy (MOX sees it as VOC) with some NOx
    "background": (0.0, 0.0, 0.0),
    "coarse_bg": (0.0, 0.0, 0.0),
}


def es(t):
    """Saturation vapour pressure (hPa), Magnus."""
    return 6.112 * math.exp(17.62 * t / (243.12 + t))


def rh_from(t, dewpoint):
    return min(100.0, 100 * es(dewpoint) / es(t))


class Ambient:
    """Diurnal forest-floor microclimate."""

    def __init__(self, rng, t_mean=24.0, t_amp=7.0, dew_spread=9.0):
        self.rng = rng
        self.t_mean, self.t_amp, self.dew_spread = t_mean, t_amp, dew_spread
        self.fog = 0.0  # 0..1, pushes dewpoint to temperature

    def at(self, t_s):
        h = (t_s / 3600) % 24
        temp = self.t_mean + self.t_amp * math.sin(2 * math.pi * (h - 9) / 24)
        dew = self.t_mean - self.dew_spread + 1.5 * math.sin(2 * math.pi * (h - 6) / 24)
        dew = dew + (temp - dew + 0.15) * self.fog
        rh = rh_from(temp, dew)
        # terpene emissions peak in warm afternoons under pines
        voc_bg = 4 + 7 * max(0.0, math.sin(2 * math.pi * (h - 8) / 24))
        return {"temp": temp, "rh": rh, "dew": dew, "voc_bg": voc_bg, "nox_bg": 1.5, "pm_bg": 6.0}


class AdaptiveIndex:
    """Emulates the behaviour of Sensirion's VOC/NOx index: a gated,
    slowly-learning mean of the raw signal, mapped to an index."""

    def __init__(self, mean, sigma, kind):
        self.mu, self.sigma, self.kind = mean, sigma, kind
        self.sigma_floor = 150.0 if kind == "voc" else 60.0

    def step(self, sraw, dt):
        z = (self.mu - sraw) if self.kind == "voc" else (sraw - self.mu)
        z /= max(self.sigma, self.sigma_floor)
        tau = 12 * 3600 if abs(z) < 2.5 else 12 * 3600 * 25  # gating during events
        a = 1 - math.exp(-dt / tau)
        self.mu += a * (sraw - self.mu)
        self.sigma += a * (abs(sraw - self.mu) * 1.25 - self.sigma)
        if self.kind == "voc":
            return max(1.0, min(500.0, 100 * math.exp(0.42 * z)))
        return max(1.0, min(500.0, 1 + 30 * max(0.0, z - 1.5) ** 1.5))  # dead-band: noise stays at 1


class SEN55:
    """One physical SEN55 with unit-to-unit offsets and noise."""

    def __init__(self, rng: random.Random):
        self.rng = rng
        self.s0_voc = 28000 + rng.uniform(-1500, 1500)
        self.s0_nox = 16000 + rng.uniform(-800, 800)
        self.self_heat = rng.uniform(1.6, 2.6)
        self.pm_gain = rng.uniform(0.92, 1.08)
        self.drift = 0.0
        self.voc_idx = AdaptiveIndex(self._sraw_voc(7.0, 0), 300.0, "voc")  # warm: days of history
        self.nox_idx = AdaptiveIndex(self._sraw_nox(1.5, 0), 60.0, "nox")

    def _sraw_voc(self, ppb, noise=1):
        return self.s0_voc - 1800 * math.log(1 + ppb / 15) + self.drift + noise * self.rng.gauss(0, 30)

    def _sraw_nox(self, ppb, noise=1):
        return self.s0_nox + 1500 * math.log(1 + ppb / 5) + noise * self.rng.gauss(0, 20)

    def read(self, amb: dict, contrib: dict, dt: float) -> dict:
        """amb from Ambient.at(); contrib maps aerosol name -> PM2.5 µg/m³."""
        g = self.rng.gauss
        hyg = 1 + 0.6 * max(0.0, (amb["rh"] - 80) / 20) ** 2  # hygroscopic growth
        parts = dict(contrib)
        parts["background"] = parts.get("background", 0) + amb["pm_bg"] * hyg
        parts["coarse_bg"] = parts.get("coarse_bg", 0) + 0.8 * hyg
        if amb["rh"] > 95:
            parts["fog"] = parts.get("fog", 0) + (amb["rh"] - 95) * 0.45
        pm = {x: 0.0 for x in (1.0, 2.5, 4.0, 10.0)}
        nc = {x: 0.0 for x in (0.5, 1.0, 2.5, 4.0, 10.0)}
        cnt = sdn = voc = nox = heat = 0.0
        for name, m in parts.items():
            if m <= 0:
                continue
            a = AEROSOLS[name]
            for x in pm:
                pm[x] += a.pm[x] * m
            for x in nc:
                nc[x] += a.nc[x] * m
            cnt += a.counted * m
            sdn += a.sum_dn * m
            gv, gn, gh = GAS[name]
            voc += gv * m
            nox += gn * m
            heat += gh * m
        temp = amb["temp"] + min(6.0, heat)
        e = es(amb["dew"])
        raw_temp = temp + self.self_heat + g(0, 0.05)
        comp_temp = raw_temp - self.self_heat + g(0, 0.08)
        raw_rh = min(100.0, 100 * e / es(raw_temp)) + g(0, 0.3)
        comp_rh = min(100.0, 100 * e / es(comp_temp)) + g(0, 0.4)
        voc_ppb = amb["voc_bg"] + voc
        nox_ppb = amb["nox_bg"] + nox
        s_voc = self._sraw_voc(voc_ppb)
        s_nox = self._sraw_nox(nox_ppb)

        def pmnoise(v):
            return max(0.0, v * self.pm_gain * (1 + g(0, 0.03)) + g(0, 0.4))

        out = {
            "pm1p0": pmnoise(pm[1.0]),
            "pm2p5": 0, "pm4p0": 0, "pm10p0": 0,
            "nc0p5": max(0.0, nc[0.5] * self.pm_gain + g(0, 0.5)),
        }
        # optical counters report cumulative bins: enforce monotonicity
        out["pm2p5"] = max(out["pm1p0"], pmnoise(pm[2.5]))
        out["pm4p0"] = max(out["pm2p5"], pmnoise(pm[4.0]))
        out["pm10p0"] = max(out["pm4p0"], pmnoise(pm[10.0]))
        prev = out["nc0p5"]
        for x, k in ((1.0, "nc1p0"), (2.5, "nc2p5"), (4.0, "nc4p0"), (10.0, "nc10p0")):
            prev = max(prev, nc[x] * self.pm_gain + g(0, 0.5))
            out[k] = prev
        out["tps"] = max(0.3, min(10.0, (sdn / cnt if cnt > 0 else 0.5) + g(0, 0.02)))
        out.update({
            "rh": comp_rh, "temp": comp_temp,
            "voc_index": self.voc_idx.step(s_voc, dt),
            "nox_index": self.nox_idx.step(s_nox, dt),
            "raw_rh": raw_rh, "raw_temp": raw_temp,
            "raw_voc": max(0.0, min(65534.0, s_voc)),
            "raw_nox": max(0.0, min(65534.0, s_nox)),
        })
        for v in VARIABLES:  # clip to datasheet ranges and quantise like the wire format
            out[v.key] = round(max(v.lo, min(v.hi, out[v.key])) * v.scale) / v.scale
        return out
