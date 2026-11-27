# ForestGuard — public-source teardown

Compiled 2026-11-22 from public sources only (press, award entries, a public demo repository).
No private material was accessed. All text below is paraphrased; see sources at the end.

## Company snapshot

| | |
|---|---|
| Company | ForestGuard (Istanbul, Turkey; spun out of İstanbul Bilgi University) |
| Started | August 2021, after the 2021 Turkish wildfires |
| Traction (2023–24) | 200+ modules sold in 2023; ~250 active in Turkey; >2 million m² monitored; demos in France, Australia, England |
| Customers | forestry ministries, energy distribution companies (lines through forest), resort hotels, insurers, ESG buyers; pivot toward **industrial** sites in 2024 |
| Pricing (TechCrunch, Oct 2024) | ~$500/device purchase or ~$250/device/yr lease, plus ~$100/yr subscription |
| Funding | Sabancı ARF 2023 prize ($150k); raising a ~$1M seed (Oct 2024) |
| Recognition | James Dyson Award: 2022 national runner-up (Turkey), 2023 International Top 20; TechCrunch Disrupt 2024 Startup Battlefield |

## Product evolution

**v1 (2021–22) — "WoodWideWeb"**: LoRa mesh. Modules relay to a gateway that has internet. Stated specs:
one module per hectare, sensor range about 100 m, radio range up to 15 km, and a controlled burn detected at 70 m
in 5–15 min. Early boards had a screen and buttons, which were later removed. First field deployment was in
Bodrum, then Istanbul with local authorities.

**v2 (2023→) — "ForestGuard 2.0"**: direct sensor-to-satellite over **S-band** to **geostationary** satellites
(EchoStar per TechCrunch). The satellite relays to a ground station and on to ForestGuard servers, where a
server-side verification step runs before authorities are alerted. The move away from LoRa/GSM came after the
Feb 2023 earthquake knocked out cellular infrastructure. Stated specs:
- One module per 16 ha (TechCrunch also cites 1/ha for high-risk sites and up to 1 per 32 ha for low-risk ones).
- A fire detected from 150 m within the first 10 minutes. The design goal is reaction time under 15 minutes.
- Power: solar plus **Li-ion hybrid capacitors**, claimed at more than 100k cycles and "decades" of life; the
  public lifetime figure is 5 years and the spec sheet says 10+.
- An **internal gyro** for tamper and theft alerts.
- **OTA updates** of the onboard algorithms and location-specific thresholds.
- A **modular mainboard**, so the radio can be swapped for GSM, NB-IoT, Wi-Fi, LoRa or satellite.
- Housing made from plastic collected in forests: 3D-printed at first, later injection-moulded. Mounted about 3 m
  up a trunk with an elastic strap.

**Algorithms**: Edge AI on custom boards. The device learns the local "normal" air and flags deviations.
A trained classifier separates wildfire smoke from **cigarette smoke and vehicle exhaust**. It was built after a
2022 false alarm in southern Turkey triggered by a smoker. They also claim fire-weather prediction "before a
fire starts" and fire-spread prediction. Industrial case study: a paper-waste store got a warning about 4 h
before visible smoke and before thermal cameras.

## A public demo dashboard

A public repository contains a static ThingsBoard-style "AirGuard" dashboard for an industrial site, which
lines up with the industrial pivot and the paper-waste case study. It shows ten devices with IDs such as `fg-264` and `fg-206`
("fg" = ForestGuard), positioned on a site map. Its data is **simulated in the browser** (seeded from Open-Meteo
weather), so it is a demo or sales UI, not live telemetry. What it reveals:

| Observation | Implication |
|---|---|
| Fields: temperature, humidity, VOC, NOx, PM1, PM2.5, PM4, PM10 | This is exactly the **Sensirion SEN55** primary output (`0x03C4`). The dashboard's oddly named "PM3" is the SEN55's PM4.0 slot shifted by one. |
| `battery` ≈ 3.8–4.1 V | A single Li-ion-chemistry cell, consistent with Li-ion hybrid capacitors |
| `rssi`, `snr`, an `uplink()` function | A **LoRa(WAN)** link for the industrial product, not satellite |
| `STEP = 5 min` telemetry, faster uplinks during an incident | Normal 5-minute reporting with a burst mode on events |
| Alarm "Duman Alarmı" (smoke alarm), CRITICAL, raised when **VOC > 200 and PM2.5 > 100 on two consecutive samples**; status "Active Unacknowledged", Ack/Clear | The demo's alarm rule and lifecycle (ThingsBoard alarm model) |
| Site average "· 10 sensör" | 10 nodes on that site |

## The 18 variables

**Conclusion (high confidence):** the 18 variables are the complete readout of a Sensirion **SEN55**
environmental node. Its three read commands expose exactly 18 distinct values:

| # | Variable | Unit | SEN5x command |
|---|---|---|---|
| 1 | PM1.0 mass | µg/m³ | 0x03C4 |
| 2 | PM2.5 mass | µg/m³ | 0x03C4 |
| 3 | PM4.0 mass | µg/m³ | 0x03C4 |
| 4 | PM10 mass | µg/m³ | 0x03C4 |
| 5 | Number conc. 0.3–0.5 µm | #/cm³ | 0x0413 |
| 6 | Number conc. 0.3–1.0 µm | #/cm³ | 0x0413 |
| 7 | Number conc. 0.3–2.5 µm | #/cm³ | 0x0413 |
| 8 | Number conc. 0.3–4.0 µm | #/cm³ | 0x0413 |
| 9 | Number conc. 0.3–10 µm | #/cm³ | 0x0413 |
| 10 | Typical particle size | µm | 0x0413 |
| 11 | Relative humidity (compensated) | % | 0x03C4 |
| 12 | Temperature (compensated) | °C | 0x03C4 |
| 13 | VOC index (1–500, 100 = 24 h mean) | – | 0x03C4 |
| 14 | NOx index (1–500, 1 = baseline) | – | 0x03C4 |
| 15 | Raw humidity | % | 0x03D2 |
| 16 | Raw temperature | °C | 0x03D2 |
| 17 | Raw VOC signal (SRAW_VOC) | ticks | 0x03D2 |
| 18 | Raw NOx signal (SRAW_NOX) | ticks | 0x03D2 |

Why this fits every public description:
- **"Wide-spectrum sensors measuring gas, temperature, humidity"**: the SEN55 is one module with an optical
  PM counter, an SHT-class RH/T sensor and an SGP41 MOX gas sensor.
- **"A newly emerged sensor"**: the SEN55 launched in 2022, exactly when they built their own boards.
- **"Learns the local normal"**: the SEN55's VOC and NOx indices are self-adapting (VOC 100 = learned 24 h mean).
- **"Distinguishes cigarette vs exhaust vs fire"**: possible with these 18 values. NOx strongly flags diesel,
  the VOC-to-PM ratio and transience flag cigarettes, coarse particle size flags dust and fog, and sustained
  growth flags fire.
- The public demo dashboard shows the SEN55 primary fields one for one.

**Caveats and alternatives (lower confidence):**
- The 2022–23 award entries also mention **air pressure** and the early founders mention CO, CO₂ and methane.
  Pressure is not a SEN55 output. The early prototypes (2021–22) probably used a Bosch **BME680/688** (T, RH,
  pressure, gas resistance) and/or MQ-series or NDIR CO₂ sensors. If the "18" is counted on the forest unit
  rather than the industrial one, a plausible alternative is a BME688 + SEN55 mix, or SEN55 primary outputs (8)
  plus housekeeping (battery, RSSI, SNR, tilt × 3 axes …).
- The dashboard is a simulated demo, so field names reflect their UI, not necessarily the wire format.
- One question would settle it to settle it: "Are the 18 the SEN5x primary + PM-number + raw blocks?"

## What this repository recreates (original implementation)

The code here is written from scratch from the public behaviour above; no ForestGuard code, firmware or
designs were copied. It implements:
1. The 18-variable node (ESP32-S3 + SX1262 + SEN55 + MPU-6050), with gas-only learning plus PM duty-cycling.
2. Edge AI: a 17-feature random forest that separates wildfire / cigarette / vehicle exhaust / dust-pollen /
   fog / background, exported to C.
3. A 44-byte uplink that fits LoRaWAN DR0 or a satellite short burst; the TTN decoder is included.
4. Server-side verification: two consecutive confirmations, a site-wide regional-haze check, and fire-source
   localisation.
5. Alarm lifecycle (active/ack/clear), tamper, low battery, offline, plus the observed VOC>200 & PM2.5>100
   threshold rule, gated by the classifier.
6. Pre-ignition fire-weather risk (Chandler Burning Index) from each node's own T/RH.
7. A Gaussian-plume forest simulator to test it all end to end.

## Sources

- TechCrunch, 2024-10-28 — "ForestGuard is building the 'Internet of Trees' to detect fires even earlier": https://techcrunch.com/2024/10/28/forestguard-is-building-the-internet-of-trees-to-detect-fires-even-earlier
- James Dyson Award 2023, ForestGuard 2.0: https://www.jamesdysonaward.org/2023/project/forestguard-20
- James Dyson Award 2022, ForestGuard: https://www.jamesdysonaward.org/2022/project/forestguard
- What Design Can Do, "A smarter way to fight forest fires": https://whatdesigncando.com/stories/a-smarter-way-to-fight-forest-fires
- Secrid Talent Podium, ForestGuard: https://secrid.com/en-at/stories/secrid-talent-podium-forestguard/
- The Beat Asia: https://thebeat.asia/terra/sustainability/forestguard-sensor-system-detects-wildfires-and-drives-climate-change
- The Cool Down: https://www.thecooldown.com/green-tech/forestguard-fire-alarm-system-wildfires/
- Dezeen, 2023-11-06 (via secondary citations; page blocked automated access): https://www.dezeen.com/2023/11/06/forestguard-wildfire-detection-system-design/
- Sensirion SEN5x datasheet and the `arduino-i2c-sen5x` driver (for the command set and scaling)
