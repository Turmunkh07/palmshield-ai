import os
import random
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fgopen import payload  # noqa: E402
from fgopen.episodes import episode  # noqa: E402
from fgopen.risk import chandler_burning_index, risk_level  # noqa: E402
from fgopen.variables import KEYS, VARIABLES  # noqa: E402


class TestVariables(unittest.TestCase):
    def test_eighteen(self):
        self.assertEqual(len(VARIABLES), 18)
        self.assertEqual(len(set(KEYS)), 18)


class TestPayload(unittest.TestCase):
    def test_roundtrip(self):
        rng = random.Random(3)
        for _, r, _ in list(episode(rng, "wildfire", duration_s=3600))[::20]:
            b = payload.encode(r, edge_class=1, wildfire_p=0.73, burst=True, tamper=True, tilt_deg=21,
                               battery_v=3.912, seq=4242)
            self.assertEqual(len(b), 44)
            d = payload.decode(b)
            for v in VARIABLES:
                self.assertAlmostEqual(d["reading"][v.key], r[v.key], delta=0.51 / v.scale)
            self.assertEqual(d["edge_class"], "wildfire")
            self.assertTrue(d["burst"] and d["tamper"] and not d["low_battery"])
            self.assertEqual((d["tilt_deg"], d["seq"]), (21, 4242))
            self.assertAlmostEqual(d["battery_v"], 3.912, places=3)

    def test_missing_values(self):
        d = payload.decode(payload.encode({}))
        self.assertTrue(all(v is None for v in d["reading"].values()))

    def test_rejects_bad_length(self):
        with self.assertRaises(ValueError):
            payload.decode(b"\x01" * 10)


class TestRisk(unittest.TestCase):
    def test_cbi(self):
        self.assertEqual(risk_level(chandler_burning_index(35, 15)), "extreme")
        self.assertEqual(risk_level(chandler_burning_index(20, 60)), "low")


class TestPhysics(unittest.TestCase):
    def test_cumulative_bins(self):
        rng = random.Random(5)
        for kind in ("wildfire", "dust_pollen", "fog", "cigarette"):
            for _, r, _ in episode(rng, kind, duration_s=3000):
                self.assertTrue(r["pm1p0"] <= r["pm2p5"] <= r["pm4p0"] <= r["pm10p0"])
                self.assertTrue(r["nc0p5"] <= r["nc1p0"] <= r["nc2p5"] <= r["nc4p0"] <= r["nc10p0"])
                self.assertTrue(1 <= r["voc_index"] <= 500 and 1 <= r["nox_index"] <= 500)


if __name__ == "__main__":
    unittest.main()
