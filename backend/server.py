"""ForestGuard-Open backend — standard library only.

    python3 -m backend.server --port 8080 [--db data/fg.sqlite]

Endpoints
  POST /api/uplink               TTN v3 webhook JSON, or {"device_id","payload_hex",
                                 "ts","rssi","snr","lat","lon","site","name"}
                                 (satellite / custom gateway)
  POST /api/devices              register {"id","name","lat","lon","site"}
  GET  /api/state                devices + active alarms + site risk + fire estimate
  GET  /api/telemetry?device=ID&limit=N
  GET  /api/variables            the 18-variable schema
  POST /api/alarms/<id>/ack      operator acknowledges
  POST /api/alarms/<id>/clear    operator clears
  GET  /                         dashboard
"""

import argparse
import base64
import json
import math
import os
import sqlite3
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fgopen.features import ELEV_PM, FeatureExtractor  # noqa: E402
from fgopen.forest import Forest  # noqa: E402
from fgopen.payload import decode  # noqa: E402
from fgopen.risk import chandler_burning_index, risk_level, weighted_centroid  # noqa: E402
from fgopen.variables import CLASS_INDEX, VARIABLES  # noqa: E402

WILDFIRE_P = 0.5            # combined edge+server probability
CONFIRM_WINDOW_S = 180      # two positive fresh-PM uplinks within this window
REGIONAL_FRACTION = 0.5     # share of site devices elevated at once -> regional haze
HOLD_S = 60                 # wait for the rest of the site before confirming
NUISANCE = {"cigarette", "vehicle_exhaust", "dust_pollen", "fog", "incense", "charcoal_bbq"}
SHORT_NUISANCE = {"cigarette", "vehicle_exhaust"}  # sources that never last 10+ minutes
REGIONAL_SPREAD_S = 900     # ...whose elevations began within this spread
OFFLINE_S = 3 * 300 + 60
SMOKE_CLEAR_S = 20 * 60     # fire/smoke alarms on a node auto-clear after this long back in clean air
SEVERITY = {"WILDFIRE": "CRITICAL", "SMOKE_THRESHOLD": "MAJOR", "TAMPER": "MAJOR",
            "REGIONAL_SMOKE": "WARNING", "FIRE_WEATHER": "WARNING", "LOW_BATTERY": "MINOR",
            "OFFLINE": "MINOR"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, name TEXT, site TEXT, lat REAL, lon REAL,
                                   created REAL);
CREATE TABLE IF NOT EXISTS telemetry(device TEXT, ts REAL, data TEXT);
CREATE INDEX IF NOT EXISTS tel_dev_ts ON telemetry(device, ts);
CREATE TABLE IF NOT EXISTS alarms(id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT, site TEXT,
    type TEXT, severity TEXT, status TEXT, ts REAL, updated REAL, details TEXT);
"""


class Notifier:
    """Console + log file; optional webhook (FG_WEBHOOK_URL) for SMS/app push bridges."""

    def __init__(self, log_path):
        self.log_path = log_path
        self.webhook = os.environ.get("FG_WEBHOOK_URL")
        self.sent = []

    def send(self, alarm):
        msg = (f"[{alarm['severity']}] {alarm['type']} device={alarm['device']} site={alarm['site']} "
               f"{json.dumps(alarm['details'])}")
        self.sent.append(alarm)
        print("NOTIFY", msg, flush=True)
        with open(self.log_path, "a") as fh:
            fh.write(f"{datetime.now(timezone.utc).isoformat()} {msg}\n")
        if self.webhook:
            try:
                req = urllib.request.Request(self.webhook, data=json.dumps(alarm).encode(),
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=5).read()
            except Exception as e:  # never let a notification failure drop an alarm
                print("webhook failed:", e, flush=True)


class Engine:
    def __init__(self, db_path, model_path):
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()
        with open(model_path) as fh:
            self.model = Forest.from_json(fh.read())
        self.notifier = Notifier(os.path.join(os.path.dirname(os.path.abspath(db_path)), "notifications.log"))
        self.fx = {}       # device -> server-side FeatureExtractor
        self.latest = {}   # device -> latest record
        self.hist = {}     # device -> recent records (confirmation)
        self.pending = {}  # device -> (ts, site, details) wildfire awaiting site context
        self.events = []   # ground-truth annotations posted by the simulator (demo captions)
        self.last_burst = {}  # device -> ts of its last burst-mode (anomalous) uplink
        self.now = 0.0     # latest ingest timestamp (works with simulated clocks)

    # ---- devices --------------------------------------------------------
    def register(self, d):
        with self.lock:
            self.db.execute("INSERT INTO devices(id,name,site,lat,lon,created) VALUES(?,?,?,?,?,?) "
                            "ON CONFLICT(id) DO UPDATE SET name=coalesce(excluded.name,name), "
                            "site=coalesce(excluded.site,site), lat=coalesce(excluded.lat,lat), "
                            "lon=coalesce(excluded.lon,lon)",
                            (d["id"], d.get("name"), d.get("site"), d.get("lat"), d.get("lon"), time.time()))
            self.db.commit()

    def device(self, dev_id):
        row = self.db.execute("SELECT id,name,site,lat,lon FROM devices WHERE id=?", (dev_id,)).fetchone()
        if not row:
            return None
        return dict(zip(("id", "name", "site", "lat", "lon"), row))

    # ---- ingest ---------------------------------------------------------
    def parse_uplink(self, body):
        if "uplink_message" in body:  # The Things Stack v3 webhook
            um = body["uplink_message"]
            raw = base64.b64decode(um["frm_payload"])
            meta = (um.get("rx_metadata") or [{}])[0]
            ts = body.get("received_at") or um.get("received_at")
            ts = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() if ts else time.time()
            ids = body["end_device_ids"]
            loc = (um.get("locations") or {}).get("user") or {}
            return {"device_id": ids["device_id"], "raw": raw, "ts": ts, "rssi": meta.get("rssi"),
                    "snr": meta.get("snr"), "lat": loc.get("latitude"), "lon": loc.get("longitude"),
                    "site": body.get("site"), "name": None}
        return {"device_id": body["device_id"], "raw": bytes.fromhex(body["payload_hex"]),
                "ts": float(body.get("ts", time.time())), "rssi": body.get("rssi"), "snr": body.get("snr"),
                "lat": body.get("lat"), "lon": body.get("lon"), "site": body.get("site"), "name": body.get("name")}

    def ingest(self, body):
        u = self.parse_uplink(body)
        p = decode(u["raw"])
        with self.lock:
            dev = u["device_id"]
            if self.device(dev) is None or any(u[k] is not None for k in ("lat", "lon", "site", "name")):
                self.register({"id": dev, "name": u["name"], "site": u["site"] or "default",
                               "lat": u["lat"], "lon": u["lon"]})
            info = self.device(dev)
            ts = u["ts"]
            self.now = max(self.now, ts)
            r = p["reading"]
            rec = {"ts": ts, **p, "rssi": u["rssi"], "snr": u["snr"]}
            complete = all(r[k] is not None for k in r)
            if p["pm_fresh"] and complete:
                fx = self.fx.setdefault(dev, FeatureExtractor())
                f = fx.update(ts, r)
                probs = self.model.proba(f)
                rec["server_probs"] = dict(zip(self.model.classes, (round(x, 4) for x in probs)))
                rec["d_pm25"] = round(f[0], 2)
                rec["elev_min"] = round(f[16], 1)
                rec["wildfire_p"] = round(0.5 * p["edge_wildfire_p"] + 0.5 * probs[CLASS_INDEX["wildfire"]], 4)
            else:
                prev = self.latest.get(dev, {})
                rec["server_probs"] = prev.get("server_probs")
                rec["d_pm25"] = prev.get("d_pm25", 0.0)
                rec["elev_min"] = prev.get("elev_min", 0.0)
                rec["wildfire_p"] = None
            if complete:
                cbi = chandler_burning_index(r["temp"], r["rh"])
                rec["cbi"], rec["risk"] = round(cbi, 1), risk_level(cbi)
            self.db.execute("INSERT INTO telemetry(device,ts,data) VALUES(?,?,?)", (dev, ts, json.dumps(rec)))
            self.db.commit()
            self.latest[dev] = rec
            h = self.hist.setdefault(dev, [])
            h.append(rec)
            del h[:-20]
            self.evaluate(info, rec)
            return rec

    # ---- alarm rules ----------------------------------------------------
    def evaluate(self, info, rec):
        dev, site = info["id"], info["site"]
        r = rec["reading"]
        fresh = [x for x in self.hist[dev] if x.get("wildfire_p") is not None]
        if len(fresh) >= 2:
            a, b = fresh[-1], fresh[-2]
            if (a is rec and a["ts"] - b["ts"] <= CONFIRM_WINDOW_S
                    and a["wildfire_p"] >= WILDFIRE_P and b["wildfire_p"] >= WILDFIRE_P):
                # hold briefly so every bursting node on the site reports before we
                # decide "local fire" vs "regional haze" (quiet nodes report every 5 min)
                self.pending.setdefault(dev, (rec["ts"], site, {
                    "wildfire_p": a["wildfire_p"], "pm2p5": r["pm2p5"], "voc_index": r["voc_index"],
                    "nox_index": r["nox_index"], "edge_class": a["edge_class"]}))
        # threshold rule seen on the public industrial dashboard, gated by the
        # classifier so diesel/cigarette/dust plumes do not trip it
        if len(self.hist[dev]) >= 2:
            a, b = self.hist[dev][-1]["reading"], self.hist[dev][-2]["reading"]
            if all(x["voc_index"] is not None and x["pm2p5"] is not None and x["voc_index"] > 200
                   and x["pm2p5"] > 100 for x in (a, b)):
                sp = rec.get("server_probs") or {}
                top = max(sp, key=sp.get) if sp else None
                # the classifier vetoes nuisance smoke; for short-lived sources the veto
                # expires after 10 min (heavy smoke that long is never a smoker or a passing
                # truck), while long-burning bakhoor, shisha/BBQ, dust and fog stay vetoed
                long_enough = (rec.get("elev_min") or 0) >= 10
                if top not in NUISANCE or (top in SHORT_NUISANCE and long_enough):
                    self.raise_alarm(dev, site, "SMOKE_THRESHOLD",
                                     {"voc_index": a["voc_index"], "pm2p5": a["pm2p5"], "classifier": top})
        if rec["tamper"]:
            self.raise_alarm(dev, site, "TAMPER", {"tilt_deg": rec["tilt_deg"]})
        if rec["low_battery"]:
            self.raise_alarm(dev, site, "LOW_BATTERY", {"battery_v": rec["battery_v"]})
        elif rec["battery_v"] > 3.6:
            self.auto_clear(dev, "LOW_BATTERY")
        self.auto_clear(dev, "OFFLINE")
        # smoke gone: once a node has reported clean air (no burst) for SMOKE_CLEAR_S, its
        # fire/smoke alarms clear, so a later fire nearby raises a fresh alarm of its own
        if rec["burst"]:
            self.last_burst[dev] = rec["ts"]
        elif dev not in self.pending and rec["ts"] - self.last_burst.get(dev, rec["ts"]) >= SMOKE_CLEAR_S:
            self.auto_clear(dev, "WILDFIRE")
            self.auto_clear(dev, "SMOKE_THRESHOLD")
        self.resolve_pending()
        self.site_rules(site)

    def resolve_pending(self):
        for dev, (t0, site, details) in list(self.pending.items()):
            if self.now - t0 < HOLD_S:
                continue
            del self.pending[dev]
            regional, med = self.regional(site)
            mine = self.latest[dev].get("d_pm25") or 0
            if regional and mine < max(20.0, 3 * med):
                self.raise_alarm(None, site, "REGIONAL_SMOKE", {
                    "note": "uniform, near-simultaneous elevation across the site: smoke from a distant fire",
                    "site_median_d_pm25": round(med, 1)})
            else:
                if regional:
                    details = {**details, "note": "local excess above regional haze", "site_median_d_pm25": round(med, 1)}
                self.raise_alarm(dev, site, "WILDFIRE", details)

    def site_devices(self, site):
        return [r[0] for r in self.db.execute("SELECT id FROM devices WHERE site=?", (site,))]

    def regional(self, site):
        """(is_regional, site median d_pm25). Regional haze = many nodes elevated
        at once, uniformly, with elevations that began close together. A local
        fire's plume is narrow (tens of metres at 400 m) so it hits few nodes."""
        recent = [self.latest[d] for d in self.site_devices(site)
                  if d in self.latest and self.now - self.latest[d]["ts"] < 900]
        ds = sorted(max(0.0, x.get("d_pm25") or 0) for x in recent)
        med = ds[len(ds) // 2] if ds else 0.0
        if len(recent) < 4:
            return False, med
        # "active" = node is in burst mode right now (its edge logic sees an anomaly)
        active = [x for x in recent if x["burst"] and self.now - x["ts"] < 120]
        if len(active) < 4 or len(active) / len(recent) < REGIONAL_FRACTION:
            return False, med
        vals = [max(0.0, x.get("d_pm25") or 0) for x in active]
        mean = sum(vals) / len(vals)
        if mean < 1.0:
            return False, med
        cv = (sum((v - mean) ** 2 for v in vals) / len(vals)) ** 0.5 / mean
        starts = [x["ts"] - 60 * (x.get("elev_min") or 0) for x in active if x.get("elev_min")]
        spread_ok = len(starts) < 2 or max(starts) - min(starts) <= REGIONAL_SPREAD_S
        return cv < 0.75 and spread_ok, med

    def site_rules(self, site):
        devs = self.site_devices(site)
        recs = [self.latest[d] for d in devs if d in self.latest and "cbi" in self.latest[d]]
        if recs:
            cbis = sorted(x["cbi"] for x in recs)
            med = cbis[len(cbis) // 2]
            if med >= 90:
                self.raise_alarm(None, site, "FIRE_WEATHER", {"cbi": med, "risk": risk_level(med)})
            elif med < 75:
                self.auto_clear(None, "FIRE_WEATHER", site)
        recent = [self.latest[d] for d in devs if d in self.latest and self.now - self.latest[d]["ts"] < 900]
        if recent and sum(1 for x in recent if x["burst"]) / len(recent) < 0.25:
            self.auto_clear(None, "REGIONAL_SMOKE", site)
        for d in devs:
            if d in self.latest and self.now - self.latest[d]["ts"] > OFFLINE_S:
                self.raise_alarm(d, site, "OFFLINE", {"last_seen": self.latest[d]["ts"]})

    def raise_alarm(self, dev, site, typ, details):
        q = "SELECT id FROM alarms WHERE type=? AND site=? AND status LIKE 'ACTIVE%' AND "
        q += "device IS ?" if dev is None else "device=?"
        if self.db.execute(q, (typ, site, dev)).fetchone():
            return None
        cur = self.db.execute("INSERT INTO alarms(device,site,type,severity,status,ts,updated,details) "
                              "VALUES(?,?,?,?,?,?,?,?)",
                              (dev, site, typ, SEVERITY[typ], "ACTIVE_UNACK", self.now, self.now, json.dumps(details)))
        self.db.commit()
        alarm = {"id": cur.lastrowid, "device": dev, "site": site, "type": typ, "severity": SEVERITY[typ],
                 "ts": self.now, "details": details}
        self.notifier.send(alarm)
        return alarm

    def auto_clear(self, dev, typ, site=None):
        if dev is None:
            self.db.execute("UPDATE alarms SET status='CLEARED', updated=? WHERE type=? AND site=? AND device IS NULL "
                            "AND status LIKE 'ACTIVE%'", (self.now, typ, site))
        else:
            self.db.execute("UPDATE alarms SET status='CLEARED', updated=? WHERE type=? AND device=? "
                            "AND status LIKE 'ACTIVE%'", (self.now, typ, dev))
        self.db.commit()

    def operator(self, alarm_id, action):
        with self.lock:
            row = self.db.execute("SELECT status FROM alarms WHERE id=?", (alarm_id,)).fetchone()
            if not row:
                return False
            new = {"ack": "ACTIVE_ACK", "clear": "CLEARED"}[action]
            if action == "ack" and not row[0].startswith("ACTIVE"):
                return False
            self.db.execute("UPDATE alarms SET status=?, updated=? WHERE id=?", (new, time.time(), alarm_id))
            self.db.commit()
            return True

    def close(self):
        self.db.close()

    # ---- read API -------------------------------------------------------
    def alarms(self, limit=100):
        cols = ("id", "device", "site", "type", "severity", "status", "ts", "updated", "details")
        rows = self.db.execute(f"SELECT {','.join(cols)} FROM alarms ORDER BY id DESC LIMIT ?", (limit,))
        out = []
        for row in rows:
            a = dict(zip(cols, row))
            a["details"] = json.loads(a["details"])
            out.append(a)
        return out

    def state(self):
        with self.lock:
            devs = []
            for row in self.db.execute("SELECT id,name,site,lat,lon FROM devices ORDER BY id"):
                d = dict(zip(("id", "name", "site", "lat", "lon"), row))
                d["latest"] = self.latest.get(d["id"])
                d["online"] = bool(d["latest"]) and self.now - d["latest"]["ts"] <= OFFLINE_S
                devs.append(d)
            # source estimate: nodes with active wildfire alarms, weighted by arrival
            # order (2-min decay). Smoke reaches the nearest node first; how much
            # smoke a node sees depends on the plume centreline, not distance, so
            # magnitude is deliberately not used.
            burning = {a["device"]: a["ts"] for a in self.alarms()
                       if a["type"] == "WILDFIRE" and a["status"].startswith("ACTIVE")}
            t_first = min(burning.values()) if burning else 0
            pts = []
            for d in devs:
                if d["id"] in burning and d["lat"] is not None:
                    pts.append((d["lat"], d["lon"], math.exp(-(burning[d["id"]] - t_first) / 120)))
            cbis = sorted(d["latest"]["cbi"] for d in devs if d["latest"] and "cbi" in d["latest"])
            med = cbis[len(cbis) // 2] if cbis else None
            est = weighted_centroid(pts)
            return {"now": self.now, "devices": devs, "alarms": self.alarms(), "events": self.events,
                    "site": {"cbi": med, "risk": risk_level(med) if med is not None else None,
                             "fire_estimate": {"lat": est[0], "lon": est[1], "n": len(pts)} if est else None}}

    def add_event(self, ev):
        with self.lock:
            self.events.append(ev)
            del self.events[:-50]

    def telemetry(self, dev, limit=500):
        rows = self.db.execute("SELECT data FROM telemetry WHERE device=? ORDER BY ts DESC LIMIT ?", (dev, limit))
        return [json.loads(r[0]) for r in rows][::-1]


def make_handler(engine):
    dash = os.path.join(ROOT, "dashboard", "index.html")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj=None, ctype="application/json", raw=None):
            body = raw if raw is not None else json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path in ("/", "/index.html"):
                with open(dash, "rb") as fh:
                    return self._send(200, raw=fh.read(), ctype="text/html; charset=utf-8")
            if u.path == "/api/state":
                return self._send(200, engine.state())
            if u.path == "/api/telemetry":
                return self._send(200, engine.telemetry(q["device"][0], int(q.get("limit", ["500"])[0])))
            if u.path == "/api/variables":
                return self._send(200, [v.__dict__ for v in VARIABLES])
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            u = urlparse(self.path)
            try:
                if u.path == "/api/uplink":
                    rec = engine.ingest(self._body())
                    return self._send(200, {"ok": True, "wildfire_p": rec.get("wildfire_p")})
                if u.path == "/api/event":
                    engine.add_event(self._body())
                    return self._send(200, {"ok": True})
                if u.path == "/api/devices":
                    engine.register(self._body())
                    return self._send(200, {"ok": True})
                parts = u.path.strip("/").split("/")
                if len(parts) == 4 and parts[:2] == ["api", "alarms"] and parts[3] in ("ack", "clear"):
                    ok = engine.operator(int(parts[2]), parts[3])
                    return self._send(200 if ok else 404, {"ok": ok})
            except (KeyError, ValueError, json.JSONDecodeError) as e:
                return self._send(400, {"error": str(e)})
            return self._send(404, {"error": "not found"})

    return H


def serve(port=8080, db="data/fg.sqlite", model=None, host="127.0.0.1"):
    engine = Engine(os.path.join(ROOT, db) if not os.path.isabs(db) else db,
                    model or os.path.join(ROOT, "models", "forest.json"))
    httpd = ThreadingHTTPServer((host, port), make_handler(engine))
    return engine, httpd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--db", default="data/fg.sqlite")
    a = ap.parse_args()
    _, httpd = serve(a.port, a.db, host=a.host)
    print(f"ForestGuard-Open backend on http://{a.host}:{a.port}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
