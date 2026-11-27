"""Full system: simulated forest -> edge logic -> 44-byte payloads -> backend
verification -> alarms. Also exercises the HTTP API once."""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend.server import Engine, make_handler  # noqa: E402
from sim.simulate import START_EPOCH, Sim, load_model  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

MODEL = os.path.join(ROOT, "models", "forest.json")


def run(scenario, minutes, seed=11):
    tmp = tempfile.mkdtemp()
    eng = Engine(os.path.join(tmp, "t.sqlite"), MODEL)
    eng.notifier.send = lambda alarm: None  # quiet
    sim = Sim(load_model(), scenario, seed=seed, sink=eng.ingest)
    for _ in range(int(minutes * 6)):
        sim.step()
    return eng, sim


def of_type(eng, typ):
    return [a for a in eng.alarms() if a["type"] == typ]


class TestScenarios(unittest.TestCase):
    def test_wildfire_detected_fast(self):
        for seed in (11, 12, 13, 14, 15):
            eng, sim = run("wildfire", 90, seed)
            ign = next(t for t, k, _ in sim.log if k == "IGNITION")
            fires = of_type(eng, "WILDFIRE")
            self.assertTrue(fires, f"seed {seed}: no wildfire alarm")
            smoke = next(t for t, k, _ in sim.log if k == "SMOKE_ARRIVES")
            first = min(a["ts"] for a in fires)
            # detector speed: confirmed within 3 min of smoke first reaching a node
            self.assertLess((first - smoke) / 60, 3, f"seed {seed}")
            # end to end: ForestGuard's stated reaction-time goal is under 15 min
            self.assertLess((first - ign) / 60, 15, f"seed {seed}")
            est = eng.state()["site"]["fire_estimate"]
            self.assertIsNotNone(est, f"seed {seed}: no source estimate")
            ig = next(p for _, k, p in sim.log if k == "IGNITION")
            dy = (est["lat"] - ig["lat"]) * 111_320
            dx = (est["lon"] - ig["lon"]) * 111_320 * 0.8
            # nodes are 400 m apart: estimate should land within one grid cell
            self.assertLess((dx * dx + dy * dy) ** 0.5, 450, f"seed {seed}")
            eng.close()

    def test_nuisance_sources_do_not_raise_wildfire(self):
        for seed in (11, 12, 13, 14, 15):
            eng, _ = run("nuisance", 150, seed)
            self.assertEqual(of_type(eng, "WILDFIRE"), [], f"seed {seed}")

    def test_regional_haze_is_downgraded(self):
        eng, _ = run("haze", 90)
        self.assertEqual(of_type(eng, "WILDFIRE"), [])
        self.assertEqual(len(of_type(eng, "REGIONAL_SMOKE")), 1)

    def test_tamper(self):
        eng, _ = run("tamper", 40)
        t = of_type(eng, "TAMPER")
        self.assertEqual([a["device"] for a in t], ["fgo-14"])


class TestUAEDemo(unittest.TestCase):
    def test_uae_palm_farm(self):
        """Bakhoor, diesel, shisha/BBQ and a sandstorm stay silent; the frond fire alarms fast."""
        for seed in (11, 12, 13, 14, 15):
            tmp = tempfile.mkdtemp()
            eng = Engine(os.path.join(tmp, "u.sqlite"), MODEL)
            eng.notifier.send = lambda alarm: None
            events = []
            sim = Sim(load_model(), "uae_demo", seed=seed, sink=eng.ingest, site="uae_farm", event_sink=events.append)
            for _ in range(int(90 * 6)):
                sim.step()
            ign = next(t for t, k, _ in sim.log if k == "IGNITION")
            smoky = [a for a in eng.alarms() if a["type"] in ("WILDFIRE", "SMOKE_THRESHOLD")]
            self.assertEqual([a for a in smoky if a["ts"] < ign], [], f"seed {seed}: nuisance alarm")
            fires = [a for a in smoky if a["type"] == "WILDFIRE"]
            self.assertTrue(fires, f"seed {seed}: fire missed")
            self.assertLess((min(a["ts"] for a in fires) - ign) / 60, 6, f"seed {seed}")
            self.assertEqual(len(events), 5)
            eng.close()


class TestFarmReal(unittest.TestCase):
    def test_realistic_farm_day(self):
        """06:00-23:30 farm day: generator, shamal dust and a majlis BBQ stay silent; open burning
        of waste alarms; the night feed-store fire raises its own WILDFIRE alarm within 6 min."""
        smoky_types = ("WILDFIRE", "SMOKE_THRESHOLD")
        for seed in (11, 12, 13, 14, 15):
            tmp = tempfile.mkdtemp()
            eng = Engine(os.path.join(tmp, "r.sqlite"), MODEL)
            eng.notifier.send = lambda alarm: None
            events = []
            sim = Sim(load_model(), "farm_real", seed=seed, sink=eng.ingest, site="uae_farm",
                      event_sink=events.append)
            for _ in range(int(1050 * 6)):
                sim.step()
            self.assertEqual([e["kind"] for e in events],
                             ["vehicle_exhaust", "dust_pollen", "wildfire", "charcoal_bbq", "wildfire"])
            self.assertTrue(all(e.get("source") for e in events))
            # events at 06:30, 09:00, 13:30, 19:30 and 23:00 farm-local time (UTC+4)
            self.assertEqual([(e["ts"] + 4 * 3600) % 86400 // 60 for e in events],
                             [6 * 60 + 30, 9 * 60, 13 * 60 + 30, 19 * 60 + 30, 23 * 60])
            ends = [e["ts"] for e in events[1:]] + [float("inf")]
            smoky = [a for a in eng.alarms() if a["type"] in smoky_types]

            def during(i, typ=smoky_types):
                return [a for a in smoky if events[i]["ts"] <= a["ts"] < ends[i] and a["type"] in typ]

            for i in (0, 1, 3):
                self.assertEqual(during(i), [], f"seed {seed}: nuisance alarm on {events[i]['kind']}")
            self.assertTrue(during(2), f"seed {seed}: open burning missed")
            fires = during(4, ("WILDFIRE",))
            self.assertTrue(fires, f"seed {seed}: night fire missed")
            self.assertLess((min(a["ts"] for a in fires) - events[4]["ts"]) / 60, 6, f"seed {seed}")
            eng.close()


class TestHTTP(unittest.TestCase):
    def test_api(self):
        tmp = tempfile.mkdtemp()
        eng = Engine(os.path.join(tmp, "h.sqlite"), MODEL)
        eng.notifier.send = lambda alarm: None
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(eng))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def post(path, obj):
            req = urllib.request.Request(base + path, data=json.dumps(obj).encode(),
                                         headers={"Content-Type": "application/json"})
            return json.loads(urllib.request.urlopen(req).read())

        from sim.simulate import http_sink
        sim = Sim(load_model(), "tamper", sink=http_sink(base))
        for _ in range(6 * 40):
            sim.step()
        st = json.loads(urllib.request.urlopen(base + "/api/state").read())
        self.assertEqual(len(st["devices"]), 16)
        al = [a for a in st["alarms"] if a["type"] == "TAMPER"][0]
        self.assertTrue(post(f"/api/alarms/{al['id']}/ack", {})["ok"])
        self.assertTrue(post(f"/api/alarms/{al['id']}/clear", {})["ok"])
        tel = json.loads(urllib.request.urlopen(base + "/api/telemetry?device=fgo-01&limit=5").read())
        self.assertEqual(len(tel), 5)
        self.assertEqual(len(tel[0]["reading"]), 18)
        # TTN v3 webhook format
        import base64
        from fgopen.payload import encode
        r = tel[-1]["reading"]
        ttn = {"end_device_ids": {"device_id": "ttn-node"}, "received_at": "2026-08-01T09:00:00Z",
               "uplink_message": {"frm_payload": base64.b64encode(encode(r)).decode(),
                                  "rx_metadata": [{"rssi": -101, "snr": 3.5}]}}
        self.assertTrue(post("/api/uplink", ttn)["ok"])
        html = urllib.request.urlopen(base + "/").read().decode()
        self.assertIn("<html", html.lower())
        httpd.shutdown()
        self.assertGreater(START_EPOCH, 0)


if __name__ == "__main__":
    unittest.main()
