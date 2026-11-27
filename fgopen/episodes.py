"""Labelled synthetic episodes for training the edge classifier.

Each episode is one sensor observing background air plus at most one event.
Labels come from which source dominates the PM2.5 increment at each tick.
"""

import math
import random

from .physics import SEN55, Ambient
from .variables import CLASS_INDEX

LABEL_MIN_PM = 3.0  # µg/m³ increment before a tick is labelled as the source


class OU:
    """Ornstein-Uhlenbeck process: plume meander / gustiness."""

    def __init__(self, rng, tau, sigma, x0=0.0):
        self.rng, self.tau, self.sigma, self.x = rng, tau, sigma, x0

    def step(self, dt):
        a = math.exp(-dt / self.tau)
        self.x = a * self.x + self.sigma * math.sqrt(1 - a * a) * self.rng.gauss(0, 1)
        return self.x


def _loguniform(rng, lo, hi):
    return math.exp(rng.uniform(math.log(lo), math.log(hi)))


class Event:
    kind = "background"

    def pm(self, t):  # PM2.5 µg/m³ increment at the sensor at time t (s)
        return 0.0


class Wildfire(Event):
    kind = "wildfire"

    def __init__(self, rng, t0, dt):
        self.t0 = t0
        self.peak = _loguniform(rng, 6, 20000)  # far plume ... near-field saturation
        self.grow = rng.uniform(8, 45) * 60
        self.meander = OU(rng, rng.uniform(30, 120), rng.uniform(0.4, 1.3))
        self.dt, self.rng = dt, rng

    def pm(self, t):
        if t < self.t0:
            return 0.0
        g = min(1.0, ((t - self.t0) / self.grow) ** 2)
        off = self.meander.step(self.dt)
        return self.peak * g * math.exp(-0.5 * off * off) * (0.85 + 0.3 * self.rng.random())


class Cigarette(Event):
    kind = "cigarette"

    def __init__(self, rng, t0, dt):
        dur = rng.uniform(3, 9) * 60
        amp = _loguniform(rng, 8, 350)
        self.puffs = []
        t = t0
        while t < t0 + dur:
            self.puffs.append((t, amp * rng.uniform(0.3, 1.0)))
            t += rng.uniform(15, 60)
        self.tau = rng.uniform(12, 40)

    def pm(self, t):
        return sum(a * math.exp(-(t - tp) / self.tau) for tp, a in self.puffs if 0 <= t - tp < 8 * self.tau)


class Vehicle(Event):
    kind = "vehicle_exhaust"

    def __init__(self, rng, t0, dt):
        self.passes = [(t0 + rng.uniform(0, 600), _loguniform(rng, 6, 180), rng.uniform(15, 70))
                       for _ in range(rng.randint(1, 4))]

    def pm(self, t):
        return sum(a * math.exp(-0.5 * ((t - tc) / w) ** 2) for tc, a, w in self.passes)


class Dust(Event):
    kind = "dust_pollen"

    def __init__(self, rng, t0, dt):
        self.t0, self.t1 = t0, t0 + rng.uniform(1, 25) * 60
        self.amp = _loguniform(rng, 4, 120)
        self.gust = OU(rng, rng.uniform(10, 60), 1.0)
        self.dt = dt

    def pm(self, t):
        if not self.t0 <= t <= self.t1:
            return 0.0
        return self.amp * max(0.0, 0.6 + 0.5 * self.gust.step(self.dt))


class Incense(Event):
    """Bakhoor burned near a majlis, worker housing or farm gate: rises over a few
    minutes, burns steadily (no growth) for 15-60 min, then fades."""
    kind = "incense"

    def __init__(self, rng, t0, dt):
        self.t0 = t0
        self.ramp = rng.uniform(2, 6) * 60
        self.t1 = t0 + rng.uniform(15, 60) * 60
        self.amp = _loguniform(rng, 5, 150)
        self.wobble = OU(rng, rng.uniform(60, 200), 0.25)
        self.dt = dt

    def pm(self, t):
        if t < self.t0:
            return 0.0
        rise = min(1.0, (t - self.t0) / self.ramp)
        fade = 1.0 if t <= self.t1 else math.exp(-(t - self.t1) / 300)
        if fade < 0.01:
            return 0.0
        return self.amp * rise * fade * max(0.1, 1 + self.wobble.step(self.dt))


class Charcoal(Event):
    """Shisha or BBQ: a smoky lighting phase, then a steady burn with puffs."""
    kind = "charcoal_bbq"

    def __init__(self, rng, t0, dt):
        self.t0 = t0
        self.light = rng.uniform(4, 10) * 60
        self.t1 = t0 + rng.uniform(30, 120) * 60
        self.amp = _loguniform(rng, 5, 150)
        self.wobble = OU(rng, rng.uniform(30, 120), 0.35)
        self.dt, self.rng = dt, rng

    def pm(self, t):
        if t < self.t0:
            return 0.0
        fade = 1.0 if t <= self.t1 else math.exp(-(t - self.t1) / 400)
        if fade < 0.01:
            return 0.0
        lighting = 2.0 if t - self.t0 < self.light else 1.0
        puff = 1.6 if self.rng.random() < 0.15 else 1.0
        return self.amp * lighting * puff * fade * max(0.1, 1 + self.wobble.step(self.dt))


EVENTS = {"wildfire": Wildfire, "cigarette": Cigarette, "vehicle_exhaust": Vehicle,
          "dust_pollen": Dust, "incense": Incense, "charcoal_bbq": Charcoal}


def episode(rng: random.Random, kind: str, duration_s=5400, dt=10.0):
    """Yield (t, reading, label_index). kind in CLASSES."""
    sen = SEN55(rng)
    amb = Ambient(rng, t_mean=rng.uniform(12, 40), t_amp=rng.uniform(3, 9), dew_spread=rng.uniform(3, 20))  # up to UAE summer
    start = rng.uniform(0, 86400)
    ev = EVENTS[kind](rng, start + rng.uniform(15, 40) * 60, dt) if kind in EVENTS else None
    # UAE dust season: 30% of smoke episodes also get a sandstorm on top, labelled by the
    # smoke source, so the model learns that "smoke plus coarse sand" is not automatically fire
    storm = None
    if kind not in ("dust_pollen", "fog", "background") and rng.random() < 0.3:
        storm = Dust(rng, start + rng.uniform(20, 60) * 60, dt)
        storm.amp, storm.t1 = rng.uniform(20, 200), storm.t0 + rng.uniform(8, 25) * 60
    fog_on = kind == "fog"
    fog_t0, fog_t1 = start + rng.uniform(10, 30) * 60, start + duration_s * rng.uniform(0.7, 1.0)
    voc_bumps = [(start + rng.uniform(0, duration_s), _loguniform(rng, 5, 120), rng.uniform(60, 900))
                 for _ in range(rng.randint(0, 2))]  # resin/animals/decay — gas without smoke
    t = start
    while t < start + duration_s:
        if fog_on:
            ramp = min(1.0, max(0.0, (t - fog_t0) / 1200)) * min(1.0, max(0.0, (fog_t1 - t) / 1200))
            amb.fog = ramp
        a = amb.at(t)
        a["voc_bg"] += sum(m * math.exp(-0.5 * ((t - tc) / w) ** 2) for tc, m, w in voc_bumps)
        contrib = {}
        m = ev.pm(t) if ev else 0.0
        if ev and m > 0:
            contrib[ev.kind] = m
        md = storm.pm(t) if storm else 0.0
        if md > 0:
            contrib["dust_pollen"] = md
        r = sen.read(a, contrib, dt)
        if ev and m >= LABEL_MIN_PM:
            label = CLASS_INDEX[ev.kind]
        elif md >= LABEL_MIN_PM:
            label = CLASS_INDEX["dust_pollen"]
        elif fog_on and a["rh"] > 96 and r["pm10p0"] - r["pm2p5"] > 4:
            label = CLASS_INDEX["fog"]
        else:
            label = CLASS_INDEX["background"]
        yield t, r, label
        t += dt
