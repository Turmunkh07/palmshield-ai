# 🌴 PalmShield AI

AI early fire detection for UAE palm farms and outdoor storage yards. Built for the MBZUAI Shark Tank
Hackathon (27 Nov 2026).

- **Pitch deck:** [pitch/PalmShield_AI_pitch.pdf](pitch/PalmShield_AI_pitch.pdf)
- **Demo video:** [demo/pitch_demo.mp4](demo/pitch_demo.mp4): a simulated 16-node palm farm where bakhoor,
  a diesel pickup, shisha/BBQ and a sandstorm raise no alarm, and a frond fire is caught 3.5 min after ignition.
- **Record it yourself:** `pip install playwright && python3 demo/record_demo.py --brand "PalmShield AI"`

> **Status:** working software prototype. The AI model is trained on physics-based *simulated* smoke; real-world
> validation is the next step. Not affiliated with ForestGuard or any other company named in the docs.

## How it works

An original, from-scratch implementation inspired by the *publicly described* ForestGuard system: solar tree-mounted
nodes that read **18 environmental variables** (a Sensirion SEN55's full readout), classify smoke on the
device (wildfire vs cigarette, vehicle exhaust, dust/pollen, fog, incense (bakhoor) and shisha/BBQ), and alert through LoRaWAN or a
satellite modem. A backend verifies alerts, rejects regional haze, locates the source, and forecasts fire
weather.

- **Research and the 18-variable derivation:** [docs/RESEARCH.md](docs/RESEARCH.md)
- **Hardware, BOM, power budget:** [docs/HARDWARE.md](docs/HARDWARE.md)

Pure Python 3.10+ standard library (no pip installs). The firmware core is portable C++17.

## Quick start

```bash
python3 -m ml.train                      # train the edge model on synthetic data (writes models/ + firmware header)
python3 -m unittest discover -s tests    # 13 tests incl. C++/Python parity and end-to-end scenarios
python3 -m backend.server --port 8080    # backend + dashboard at http://127.0.0.1:8080
python3 -m sim.simulate --scenario all --speed 60   # virtual 16-node forest streaming into it
```

Headless scenario run: `python3 -m sim.simulate --direct --scenario all` (also `wildfire`, `nuisance`,
`haze`, `tamper`).

## Layout

| Path | What |
|---|---|
| `fgopen/variables.py` | the 18 variables (single source of truth; SEN5x scaling) |
| `fgopen/payload.py` | 44-byte uplink v1 codec (fits LoRaWAN DR0 / satellite burst) |
| `fgopen/physics.py` | synthetic SEN55: lognormal aerosols, MOX gas model, adaptive VOC/NOx index |
| `fgopen/episodes.py` | labelled training episodes (wildfire growth, cigarette puffs, traffic, dust, fog) |
| `fgopen/features.py` | 17 features from the 18-variable stream (mirrored in C++) |
| `fgopen/forest.py` | dependency-free random forest, JSON + C-header export |
| `fgopen/edge.py` | device state machine: gas-first triggering, PM duty-cycling, burst uplinks |
| `fgopen/risk.py` | Chandler Burning Index fire-weather risk |
| `backend/server.py` | ingest (TTN v3 webhook or raw hex), verification, alarms, API, dashboard |
| `backend/ttn_decoder.js` | The Things Stack payload formatter |
| `firmware/` | PlatformIO project: `src/main.cpp` (ESP32-S3/SX1262/SEN55/MPU-6050), `lib/fgcore` |
| `sim/simulate.py` | Gaussian-plume forest simulator |
| `dashboard/index.html` | operator UI |

## Alarm rules

| Alarm | Severity | Rule |
|---|---|---|
| WILDFIRE | CRITICAL | edge + server P(wildfire) ≥ 0.5 on 2 consecutive fresh uplinks ≤ 180 s apart, held 60 s for site context |
| REGIONAL_SMOKE | WARNING | ≥ 50 % of site nodes bursting at once, uniform smoke (CV < 0.75), onsets within 15 min |
| SMOKE_THRESHOLD | MAJOR | VOC idx > 200 and PM2.5 > 100 on 2 consecutive samples, unless the classifier says nuisance |
| TAMPER | MAJOR | tilt > 15° from installed pose |
| FIRE_WEATHER | WARNING | site median CBI ≥ 90 (very high / extreme) |
| LOW_BATTERY / OFFLINE | MINOR | < 3.45 V / no uplink for 16 min |

Set `FG_WEBHOOK_URL` to forward every alarm as JSON (to an SMS or push bridge).

## Status and limits

- The model is trained on **synthetic** physics. Before field use, collect labelled SEN55 recordings
  (controlled burns at 50–200 m, smokers, diesel and petrol traffic, dust, fog, pine-terpene afternoons) and
  retrain. `ml/train.py` takes any list of labelled episodes.
- `firmware/src/main.cpp` targets the Sensirion SEN5x Arduino driver and RadioLib 7.x. It has **not been
  compiled for the ESP32 here** (no PlatformIO toolchain was available). The portable core
  (`lib/fgcore`) is compiled and parity-tested on the host.
- The satellite path is the same 44-byte payload sent through the modem's UART API; it is not implemented
  for a specific modem.
