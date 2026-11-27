"""Record the UAE palm-farm pitch demo to MP4.

    pip install playwright            # uses your installed Google Chrome; no browser download
    python3 demo/record_demo.py --out demo/pitch_demo.mp4 [--brand "Your startup"]

Starts a fresh backend, opens the dashboard in demo mode at 1280x720 (rendered
at 2x for crisp text), plays the scripted scenario (bakhoor, diesel pickup,
shisha/BBQ, sandstorm, frond fire) and captures frames, then encodes with ffmpeg.
The simulation runs fast through quiet periods and slows down around the fire.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from urllib.parse import urlencode

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fgopen.edge import TICK_S  # noqa: E402
from sim.simulate import START_EPOCH, Sim, http_sink, load_model  # noqa: E402

# (until sim minute, speed x real time)
PACE = [(70, 100.0), (82, 30.0)]
END_MIN = 82


def wait_http(url, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            urllib.request.urlopen(url, timeout=1).read()
            return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(f"server did not start: {url}")


def run_sim(base, seed, done):
    sim = Sim(load_model(), "uae_demo", seed=seed, sink=http_sink(base), site="uae_farm",
              event_sink=http_sink(base, "/api/event"))
    while True:
        m = (sim.t - START_EPOCH) / 60
        if m >= END_MIN:
            break
        speed = next(s for until, s in PACE if m < until)
        t0 = time.time()
        sim.step()
        time.sleep(max(0.0, TICK_S / speed - (time.time() - t0)))
    done.set()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "demo", "pitch_demo.mp4"))
    ap.add_argument("--brand", default="")
    ap.add_argument("--seed", type=int, default=12)
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--intro", type=float, default=3.0, help="seconds of idle farm before events")
    ap.add_argument("--outro", type=float, default=6.0, help="seconds to hold on the final frame")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright

    db = os.path.join(tempfile.mkdtemp(), "rec.sqlite")
    srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "backend", "server.py"), "--port", str(a.port), "--db", db],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{a.port}"
    frames = tempfile.mkdtemp()
    shots = []
    try:
        wait_http(base + "/api/variables")
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 720}, device_scale_factor=2)
            q = {"demo": "1", "poll": "700"}
            if a.brand:
                q["brand"] = a.brand
            page.goto(f"{base}/?{urlencode(q)}")
            page.wait_for_timeout(800)

            def grab():
                path = os.path.join(frames, f"f{len(shots):05d}.jpg")
                page.screenshot(path=path, type="jpeg", quality=92)
                shots.append((path, time.time()))

            t_end = time.time() + a.intro
            while time.time() < t_end:
                grab()
            done = threading.Event()
            th = threading.Thread(target=run_sim, args=(base, a.seed, done), daemon=True)
            th.start()
            while not done.is_set():
                grab()
            page.wait_for_timeout(1500)  # let the last poll land
            t_end = time.time() + a.outro
            while time.time() < t_end:
                grab()
            poster = os.path.splitext(a.out)[0] + "_final.png"
            page.screenshot(path=poster)
            browser.close()
        # encode with true frame timings
        lst = os.path.join(frames, "list.txt")
        with open(lst, "w") as fh:
            for i, (path, ts) in enumerate(shots):
                dur = (shots[i + 1][1] - ts) if i + 1 < len(shots) else 0.5
                fh.write(f"file '{path}'\nduration {dur:.4f}\n")
            fh.write(f"file '{shots[-1][0]}'\n")
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst,
                        "-vf", "scale=1920:1080:flags=lanczos,fps=30,format=yuv420p",
                        "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-movflags", "+faststart", a.out],
                        check=True)
        state = json.loads(urllib.request.urlopen(base + "/api/state").read())
        span = shots[-1][1] - shots[0][1]
        print(f"wrote {a.out} ({len(shots)} frames, {span:.0f} s) and {poster}")
        for al in sorted(state["alarms"], key=lambda x: x["ts"]):
            print(f"  alarm T+{(al['ts'] - START_EPOCH) / 60:5.1f} min {al['type']:<15} {al['device'] or al['site']}")
    finally:
        srv.terminate()
        shutil.rmtree(frames, ignore_errors=True)


if __name__ == "__main__":
    main()
