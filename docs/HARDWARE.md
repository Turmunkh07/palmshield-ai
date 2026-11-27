# Node hardware

## Block diagram

```
          ┌──────────── solar panel (2 W, 6 V) ───────────┐
          │                                               ▼
   ┌──────┴──────┐   ┌──────────────┐   I²C   ┌───────────────────────┐
   │ charger/    │──▶│ ESP32-S3     │◀──────▶│ Sensirion SEN55        │  18 variables
   │ LIC 3.8 V   │   │ (Edge AI,    │        │  PM (laser+fan), RH/T, │
   │ hybrid cap  │   │  light sleep)│◀──┐    │  SGP41 VOC/NOx         │
   └─────────────┘   └──────┬───────┘   └───▶│ MPU-6050 (tamper/tilt) │
                            │ SPI          └───────────────────────┘
                     ┌──────┴───────┐
                     │ SX1262 LoRa  │  — or a satellite modem on UART (modular radio slot)
                     └──────────────┘
```

## BOM (rough single-unit prices, 2026; verify with suppliers)

| Part | Example | ~USD |
|---|---|---|
| MCU + LoRa | Heltec WiFi LoRa 32 V3 (ESP32-S3 + SX1262) | 18 |
| Environmental node | Sensirion SEN55-SDN-T | 30 |
| IMU | MPU-6050 / LSM6DSO breakout | 2 |
| Storage | Li-ion hybrid capacitor, 3.8 V (non-flammable) | 15 |
| Solar | 2 W 6 V panel + MPPT/charger | 10 |
| Enclosure | louvered, recycled-plastic print, mesh-protected SEN55 inlet | 6 |
| Strap, antenna, misc | | 6 |
| **Total** | | **≈ 87** |

## Power budget (design estimate)

| Load | Current | Duty | Average |
|---|---|---|---|
| SEN55 RHT/gas-only mode | ~6.5 mA @ 5 V | 90 % | 5.9 mA |
| SEN55 full measurement (fan + laser) | ~63 mA @ 5 V | 10 % (30 s / 5 min) | 6.3 mA |
| ESP32-S3 light sleep + 10 s wakes | ~1 mA avg | | 1 mA |
| SX1262 TX, 44 B @ SF9, every 5 min | 120 mA × 0.2 s | | 0.08 mA |
| **Total** | | | **≈ 70 mW ≈ 1.7 Wh/day** |

Under a canopy a 2 W panel may average only 1–2 Wh/day. On shaded sites, lengthen `pm_period_s`
(downlink fPort 10) to 15 min. The gas-only path still triggers PM instantly on a VOC/NOx jump, so early
detection is kept. Burst mode costs extra power, but only during events.

## Why SEN55 + gas-first triggering

Smouldering combustion releases VOCs, CO and H₂ before particle loads at a sensor 100–150 m away become
large. The SGP41 inside the SEN55 reacts to these within seconds and runs 24/7 at low power, so the node
"smells" first and then spins the fan to confirm with the particle-size signature. This is the
ultra-early path.

## Mounting

About 3 m up the trunk on the leeward side of prevailing winds, with an elastic strap so the tree can
grow. Point the SEN55 inlet downward with a drip shield. Calibrate the install orientation on first boot;
a tilt of more than 15° raises a tamper alarm.
