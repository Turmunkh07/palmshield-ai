"""Virtual forest site: N nodes on a grid, Gaussian-plume smoke transport,
scripted events, each node running the real edge logic + 44-byte payload.

    # against a running backend, 60x real time (watch the dashboard)
    python3 -m sim.simulate --server http://127.0.0.1:8080 --speed 60

    # headless, in-process, as fast as possible (used by the tests)
    python3 -m sim.simulate --direct --scenario all
"""

import argparse
import json
import math
import os
import random
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fgopen.edge import TICK_S, EdgeNode  # noqa: E402
from fgopen.episodes import OU, Charcoal, Cigarette, Dust, Incense, Vehicle  # noqa: E402
from fgopen.forest import Forest  # noqa: E402
from fgopen.physics import SEN55, Ambient  # noqa: E402

# Site centre: a pine forest area in Muğla, Turkey (illustrative coordinates)
LAT0, LON0 = 37.0950, 28.3640
M_PER_DEG_LAT = 111_320.0
START_EPOCH = 1785571200 + 8 * 3600  # 2026-08-01 16:00 UTC: hot Aegean afternoon (model hour = UTC hour)

# site presets: origin, grid spacing, microclimate, labels
SITES = {
    "mugla": {"lat0": 37.0950, "lon0": 28.3640, "spacing": 400.0, "site": "mugla-demo",
              "climate": {"t_mean": 29, "t_amp": 8, "dew_spread": 17}},
    # illustrative date-palm farm in the Al Ain area: 16 ha, one node per hectare, hot inland summer
    "uae_farm": {"lat0": 24.1900, "lon0": 55.6500, "spacing": 100.0, "site": "uae-palm-farm",
                 "climate": {"t_mean": 38, "t_amp": 6, "dew_spread": 20}},
}


def to_latlon(x, y, lat0=LAT0, lon0=LON0):
    return lat0 + y / M_PER_DEG_LAT, lon0 + x / (M_PER_DEG_LAT * math.cos(math.radians(lat0)))


class Fire:
    """Growing surface fire emitting PM2.5; smoke follows a ground-level
    Gaussian plume (Briggs rural, neutral stability) under the canopy."""

    EF_PM25 = 12.0  # g PM2.5 per kg fuel (biomass, smouldering-flaming mix)

    def __init__(self, x, y, t_ignite, ros_m_min=0.6, r0=0.4):
        self.x, self.y, self.t0, self.ros, self.r0 = x, y, t_ignite, ros_m_min, r0

    def q(self, t):  # g/s
        if t < self.t0:
            return 0.0
        r = self.r0 + self.ros * (t - self.t0) / 60
        burn = 0.0015 * math.pi * r * r  # kg/s
        return self.EF_PM25 * burn

    def at(self, sx, sy, t, wind_u, wind_dir_rad, meander):
        dx, dy = sx - self.x, sy - self.y
        xd = dx * math.cos(wind_dir_rad) + dy * math.sin(wind_dir_rad)
        yc = -dx * math.sin(wind_dir_rad) + dy * math.cos(wind_dir_rad)
        if xd < 2:
            return 0.0
        q = self.q(t - xd / wind_u)
        if q <= 0:
            return 0.0
        sy_ = 0.08 * xd / math.sqrt(1 + 0.0001 * xd) * meander
        sz_ = 0.06 * xd / math.sqrt(1 + 0.0015 * xd)
        c = q / (math.pi * wind_u * sy_ * sz_) * math.exp(-0.5 * (yc / sy_) ** 2)
        return c * 1e6  # µg/m³


class Node:
    def __init__(self, idx, x, y, model, rng, lat0=LAT0, lon0=LON0):
        self.id = f"fgo-{idx:02d}"
        self.name = f"Node {idx:02d}"
        self.x, self.y = x, y
        self.lat, self.lon = to_latlon(x, y, lat0, lon0)
        self.sen = SEN55(rng)
        self.edge = EdgeNode(model, self.id)
        self.battery = rng.uniform(3.85, 4.05)
        self.tilt = rng.uniform(0, 3)
        self.local = []  # local events (cigarette, vehicle, dust)
        self.smoke_hist = []
        self.rssi = -92 - rng.uniform(0, 20)
        self.snr = 6 - rng.uniform(0, 10)


def build_site(model, rng, n_side=4, spacing=400.0, lat0=LAT0, lon0=LON0):
    nodes = []
    off = (n_side - 1) * spacing / 2
    jit = spacing * 0.075
    for i in range(n_side):
        for j in range(n_side):
            x = j * spacing - off + rng.uniform(-jit, jit)
            y = i * spacing - off + rng.uniform(-jit, jit)
            nodes.append(Node(len(nodes) + 1, x, y, model, rng, lat0, lon0))
    return nodes


SCENARIOS = {
    # name: list of (minute, action, params)
    "wildfire": [(60, "fire", {"near": 6, "dist": 120})],
    "nuisance": [(20, "cigarette", {"node": 3}), (40, "vehicle", {"nodes": [1, 2, 3, 4]}),
                 (70, "dust", {"nodes": [9, 10]}), (95, "cigarette", {"node": 11})],
    "haze": [(30, "haze", {"peak": 45, "ramp_min": 25})],
    "tamper": [(30, "tamper", {"node": 14, "deg": 38})],
    "all": [(20, "cigarette", {"node": 3}), (40, "vehicle", {"nodes": [1, 2, 3, 4]}),
            (70, "dust", {"nodes": [9, 10]}), (90, "tamper", {"node": 14, "deg": 38}),
            (120, "fire", {"near": 6, "dist": 120})],
    # UAE palm farm pitch demo (use with --site uae_farm)
    "uae_demo": [
        (8, "incense", {"node": 2, "caption": "Workers burn bakhoor (oud incense) at the farm majlis"}),
        (22, "vehicle", {"nodes": [13, 14, 15], "caption": "A diesel pickup idles on the farm road"}),
        (36, "charcoal", {"node": 8, "caption": "Shisha and BBQ charcoal lit by the staff housing"}),
        (52, "sandstorm", {"caption": "A sandstorm sweeps across the whole farm"}),
        (72, "fire", {"near": 6, "dist": 40, "caption": "Dead palm fronds ignite 40 m from node 06"}),
    ],
}


class Sim:
    def __init__(self, model, scenario, seed=11, n_side=4, sink=None, site="mugla", event_sink=None):
        self.rng = random.Random(seed)
        self.cfg = SITES[site]
        self.nodes = build_site(model, self.rng, n_side, self.cfg["spacing"], self.cfg["lat0"], self.cfg["lon0"])
        self.amb = Ambient(self.rng, **self.cfg["climate"])
        self.event_sink = event_sink
        self.wind_dir = OU(self.rng, 600, 0.25, 0.0)
        self.wind_spd = OU(self.rng, 300, 0.6, 0.0)
        self.meander = OU(self.rng, 90, 0.35)
        self.base_dir = math.radians(self.rng.uniform(0, 360))
        self.fires = []
        self.haze = None
        self.events = sorted(SCENARIOS[scenario], key=lambda e: e[0])
        self.log = []
        self.sink = sink
        self.t = START_EPOCH
        self.uplinks = 0
        self.smoke_seen = False

    def _announce(self, kind, nodes, p, extra=None):
        """Ground-truth annotation for the dashboard's demo captions."""
        if self.event_sink and p.get("caption"):
            ev = {"ts": self.t, "kind": kind, "nodes": nodes, "caption": p["caption"], **(extra or {})}
            self.event_sink(ev)

    def _apply(self, action, p):
        t = self.t
        if action == "incense":
            n = self.nodes[p["node"] - 1]
            ev = Incense(self.rng, t, TICK_S)
            ev.amp, ev.t1 = max(ev.amp, 60.0), t + 25 * 60  # visible, and done before the sandstorm
            n.local.append(ev)
            self.log.append((t, "INCENSE", {"node": n.id}))
            self._announce("incense", [n.id], p)
            return
        if action == "charcoal":
            n = self.nodes[p["node"] - 1]
            ev = Charcoal(self.rng, t, TICK_S)
            ev.amp = max(ev.amp, 50.0)
            ev.t1 = t + 12 * 60  # demo staging: done before the sandstorm (mixtures are untrained)
            n.local.append(ev)
            self.log.append((t, "CHARCOAL", {"node": n.id}))
            self._announce("charcoal_bbq", [n.id], p)
            return
        if action == "sandstorm":
            for n in self.nodes:
                ev = Dust(self.rng, t + self.rng.uniform(0, 90), TICK_S)
                ev.amp, ev.t1 = self.rng.uniform(80, 160), t + self.rng.uniform(12, 16) * 60
                n.local.append(ev)
            self.log.append((t, "SANDSTORM", {"nodes": "all"}))
            self._announce("dust_pollen", [n.id for n in self.nodes], p)
            return
        if action == "fire":
            n = self.nodes[p["near"] - 1]
            # put the ignition upwind of the node at the requested distance
            d = self.base_dir + self.wind_dir.x
            fx, fy = n.x - p["dist"] * math.cos(d), n.y - p["dist"] * math.sin(d)
            self.fires.append(Fire(fx, fy, t))
            lat, lon = to_latlon(fx, fy, self.cfg["lat0"], self.cfg["lon0"])
            self.log.append((t, "IGNITION", {"x": round(fx), "y": round(fy), "lat": lat, "lon": lon,
                                             "upwind_of": n.id, "dist_m": p["dist"]}))
            self._announce("wildfire", [n.id], p, {"lat": lat, "lon": lon})
        elif action == "cigarette":
            self.nodes[p["node"] - 1].local.append(Cigarette(self.rng, t, TICK_S))
            self.log.append((t, "CIGARETTE", {"node": self.nodes[p["node"] - 1].id}))
        elif action == "vehicle":
            for i, k in enumerate(p["nodes"]):
                ev = Vehicle(self.rng, t, TICK_S)
                if p.get("caption"):  # demo: one clear idling pass per node in the first few minutes
                    ev.passes = [(t + 60 + 45 * i, self.rng.uniform(60, 140), self.rng.uniform(50, 90))]
                self.nodes[k - 1].local.append(ev)
            self.log.append((t, "VEHICLES", {"nodes": [self.nodes[k - 1].id for k in p["nodes"]]}))
            self._announce("vehicle_exhaust", [self.nodes[k - 1].id for k in p["nodes"]], p)
        elif action == "dust":
            for k in p["nodes"]:
                self.nodes[k - 1].local.append(Dust(self.rng, t, TICK_S))
            self.log.append((t, "DUST", {"nodes": [self.nodes[k - 1].id for k in p["nodes"]]}))
        elif action == "haze":
            self.haze = (t, p["peak"], p["ramp_min"] * 60)
            self.log.append((t, "REGIONAL_HAZE", p))
        elif action == "tamper":
            self.nodes[p["node"] - 1].tilt = p["deg"]
            self.log.append((t, "TAMPER", {"node": self.nodes[p["node"] - 1].id}))

    def step(self):
        elapsed_min = (self.t - START_EPOCH) / 60
        while self.events and self.events[0][0] <= elapsed_min:
            _, a, p = self.events.pop(0)
            self._apply(a, p)
        amb = self.amb.at(self.t)
        u = max(0.5, 0.4 * (3.0 + self.wind_spd.step(TICK_S)))  # under-canopy wind m/s
        d = self.base_dir + self.wind_dir.step(TICK_S)
        meander = math.exp(self.meander.step(TICK_S))
        h = (self.t / 3600) % 24
        solar = max(0.0, math.sin(math.pi * (h - 3) / 14))  # UTC; daylight ~06–20 local
        for n in self.nodes:
            contrib = {}
            wf = sum(f.at(n.x, n.y, self.t, u, d, meander) for f in self.fires)
            if wf > 0:
                contrib["wildfire"] = wf
            # ground truth: smoke is "detectable" at a node once it carries >= 5 µg/m³
            # on 3 of the last 6 ticks (one minute) — single-tick puffs don't count
            n.smoke_hist = (n.smoke_hist + [wf >= 5])[-6:]
            if not self.smoke_seen and sum(n.smoke_hist) >= 3:
                self.smoke_seen = True
                self.log.append((self.t, "SMOKE_ARRIVES", {"node": n.id, "pm25_increment": round(wf, 1)}))
            if self.haze:
                t0, peak, ramp = self.haze
                contrib["haze"] = peak * min(1.0, max(0.0, (self.t - t0) / ramp)) * (0.9 + 0.2 * self.rng.random())
            for ev in n.local:
                m = ev.pm(self.t)
                if m > 0:
                    contrib[ev.kind] = contrib.get(ev.kind, 0) + m
            r = n.sen.read(amb, contrib, TICK_S)
            fan = 1.0 if n.edge.pm_fresh else 0.0
            n.battery += (0.00008 * solar - 0.000012 - 0.00004 * fan) * TICK_S / 10
            n.battery = max(3.0, min(4.15, n.battery))
            pl = n.edge.tick(self.t, r, battery_v=n.battery, tilt_deg=n.tilt)
            if pl is not None:
                self.uplinks += 1
                msg = {"device_id": n.id, "payload_hex": pl.hex(), "ts": self.t,
                       "rssi": round(n.rssi + self.rng.gauss(0, 2)), "snr": round(n.snr + self.rng.gauss(0, 1), 1),
                       "lat": n.lat, "lon": n.lon, "site": self.cfg["site"], "name": n.name}
                if self.sink:
                    self.sink(msg)
        self.t += TICK_S


def http_sink(base, path="/api/uplink"):
    def send(msg):
        req = urllib.request.Request(base.rstrip("/") + path, data=json.dumps(msg).encode(),
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
    return send


def load_model():
    with open(os.path.join(ROOT, "models", "forest.json")) as fh:
        return Forest.from_json(fh.read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://127.0.0.1:8080")
    ap.add_argument("--direct", action="store_true", help="in-process backend (no HTTP)")
    ap.add_argument("--db", default="data/sim.sqlite")
    ap.add_argument("--scenario", default="all", choices=sorted(SCENARIOS))
    ap.add_argument("--minutes", type=float, default=180)
    ap.add_argument("--speed", type=float, default=0, help="x real time; 0 = as fast as possible")
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--site", default="mugla", choices=sorted(SITES))
    a = ap.parse_args()
    model = load_model()
    engine = None
    if a.direct:
        from backend.server import Engine
        db = os.path.join(ROOT, a.db)
        if os.path.exists(db):
            os.remove(db)
        engine = Engine(db, os.path.join(ROOT, "models", "forest.json"))
        sink, esink = engine.ingest, engine.add_event
    else:
        sink, esink = http_sink(a.server), http_sink(a.server, "/api/event")
    sim = Sim(model, a.scenario, seed=a.seed, sink=sink, site=a.site, event_sink=esink)
    steps = int(a.minutes * 60 / TICK_S)
    for _ in range(steps):
        sim.step()
        if a.speed:
            time.sleep(TICK_S / a.speed)
    print(f"simulated {a.minutes:.0f} min, {len(sim.nodes)} nodes, {sim.uplinks} uplinks")
    for t, kind, p in sorted(sim.log, key=lambda e: e[0]):
        print(f"  T+{(t - START_EPOCH) / 60:6.1f} min  event  {kind:<14} {p}")
    if engine:
        for al in sorted(engine.alarms(), key=lambda x: x["ts"]):
            print(f"  T+{(al['ts'] - START_EPOCH) / 60:6.1f} min  ALARM  {al['type']:<14} {al['severity']:<8} "
                  f"{al['device'] or al['site']}  {al['details']}")


if __name__ == "__main__":
    main()
