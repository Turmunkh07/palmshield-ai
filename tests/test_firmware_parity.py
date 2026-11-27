"""Compile the firmware core with the host C++ compiler and check it computes
the same features, class probabilities and payload bytes as the Python code."""

import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fgopen import payload  # noqa: E402
from fgopen.episodes import episode  # noqa: E402
from fgopen.features import FeatureExtractor  # noqa: E402
from fgopen.forest import Forest  # noqa: E402
from fgopen.variables import KEYS  # noqa: E402

CXX = shutil.which("c++") or shutil.which("clang++") or shutil.which("g++")


@unittest.skipUnless(CXX, "no C++ compiler on PATH")
class TestFirmwareParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.exe = os.path.join(cls.tmp, "host_parity")
        fw = os.path.join(ROOT, "firmware")
        subprocess.run([CXX, "-std=c++17", "-O2", "-Wall", "-Werror", "-Wno-unused-result",
                        os.path.join(fw, "test", "host_parity.cpp"),
                        os.path.join(fw, "lib", "fgcore", "fg_core.cpp"), "-o", cls.exe], check=True)
        with open(os.path.join(ROOT, "models", "forest.json")) as fh:
            cls.model = Forest.from_json(fh.read())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_parity(self):
        rng = random.Random(21)
        rows = []
        for kind in ("wildfire", "cigarette", "vehicle_exhaust", "dust_pollen", "fog", "background",
                     "incense", "charcoal_bbq"):
            rows += [(t, r) for t, r, _ in episode(rng, kind, duration_s=2400, dt=rng.choice([10.0, 30.0]))]
        # one continuous stream (exercises baseline + window logic across events)
        t0 = rows[0][0]
        stream = [(t0 + 10 * i, r) for i, (_, r) in enumerate(rows)]
        inp = "\n".join(f"{t!r} " + " ".join(repr(r[k]) for k in KEYS) for t, r in stream)
        out = subprocess.run([self.exe], input=inp, capture_output=True, text=True, check=True).stdout.split("\n")
        fx = FeatureExtractor()
        mismatched_cls = 0
        for i, (t, r) in enumerate(stream):
            f_py = fx.update(t, r)
            p_py = self.model.proba(f_py)
            f_c = [float(x) for x in out[3 * i].split()[1:]]
            p_c = [float(x) for x in out[3 * i + 1].split()[1:]]
            b_c = out[3 * i + 2].split()[1]
            for a, b in zip(f_py, f_c):
                self.assertAlmostEqual(a, b, delta=1e-9 * max(1.0, abs(a)), msg=f"row {i}")
            for a, b in zip(p_py, p_c):
                self.assertAlmostEqual(a, b, delta=1e-5, msg=f"row {i}")
            top_py = max(range(len(p_py)), key=lambda c: p_py[c])
            top_c = max(range(len(p_c)), key=lambda c: p_c[c])
            mismatched_cls += top_py != top_c
            b_py = payload.encode(r, edge_class=top_c, wildfire_p=p_c[1], burst=True, pm_fresh=True,
                                  tilt_deg=2.0, battery_v=3.987, seq=(i + 1) & 0xFFFF).hex()
            self.assertEqual(b_py, b_c, msg=f"payload row {i}")
        self.assertEqual(mismatched_cls, 0)
        self.assertGreater(len(stream), 1000)


if __name__ == "__main__":
    unittest.main()
