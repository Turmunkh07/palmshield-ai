"""The 18 sensor variables — single source of truth.

Derivation (see docs/RESEARCH.md): ForestGuard's public industrial dashboard
(github.com/suatbatu/airguard-mk, devices "fg-xxx") shows PM1/PM2.5/PM4/PM10,
VOC, NOx, temperature and humidity. That is exactly the primary output of a
Sensirion SEN55 module. A SEN55 exposes 18 distinct values across its three
read commands, which matches the founder's "18 variables" figure.

Each entry: key, unit, wire scale (raw_int / scale = value), signed, SEN5x
read command, description. Scales are the SEN5x datasheet scales so the radio
payload can carry the sensor's native integers unchanged.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Var:
    key: str
    unit: str
    scale: float
    signed: bool
    command: str
    description: str
    lo: float
    hi: float


VARIABLES: list[Var] = [
    # --- 0x03C4 Read Measured Values -----------------------------------------
    Var("pm1p0", "µg/m³", 10, False, "0x03C4", "Mass concentration PM1.0", 0, 1000),
    Var("pm2p5", "µg/m³", 10, False, "0x03C4", "Mass concentration PM2.5", 0, 1000),
    Var("pm4p0", "µg/m³", 10, False, "0x03C4", "Mass concentration PM4.0", 0, 1000),
    Var("pm10p0", "µg/m³", 10, False, "0x03C4", "Mass concentration PM10", 0, 1000),
    # --- 0x0413 Read Measured PM Values (number concentrations) --------------
    Var("nc0p5", "#/cm³", 10, False, "0x0413", "Number concentration 0.3–0.5 µm", 0, 3000),
    Var("nc1p0", "#/cm³", 10, False, "0x0413", "Number concentration 0.3–1.0 µm", 0, 3000),
    Var("nc2p5", "#/cm³", 10, False, "0x0413", "Number concentration 0.3–2.5 µm", 0, 3000),
    Var("nc4p0", "#/cm³", 10, False, "0x0413", "Number concentration 0.3–4.0 µm", 0, 3000),
    Var("nc10p0", "#/cm³", 10, False, "0x0413", "Number concentration 0.3–10 µm", 0, 3000),
    Var("tps", "µm", 1000, False, "0x0413", "Typical particle size", 0, 10),
    # --- 0x03C4 (environment + gas indices) ----------------------------------
    Var("rh", "%", 100, True, "0x03C4", "Relative humidity (compensated)", 0, 100),
    Var("temp", "°C", 200, True, "0x03C4", "Temperature (compensated)", -40, 85),
    Var("voc_index", "idx", 10, True, "0x03C4", "VOC index (100 = 24h learned mean)", 1, 500),
    Var("nox_index", "idx", 10, True, "0x03C4", "NOx index (1 = learned baseline)", 1, 500),
    # --- 0x03D2 Read Measured Raw Values -------------------------------------
    Var("raw_rh", "%", 100, True, "0x03D2", "Raw humidity (uncompensated)", 0, 100),
    Var("raw_temp", "°C", 200, True, "0x03D2", "Raw temperature (uncompensated)", -40, 85),
    Var("raw_voc", "ticks", 1, False, "0x03D2", "SRAW_VOC (log MOX resistance)", 0, 65534),
    Var("raw_nox", "ticks", 1, False, "0x03D2", "SRAW_NOX (log MOX resistance)", 0, 65534),
]

assert len(VARIABLES) == 18
KEYS = [v.key for v in VARIABLES]
BY_KEY = {v.key: v for v in VARIABLES}

# Device housekeeping carried alongside the 18 sensor variables (not counted).
HOUSEKEEPING = ["battery_v", "tilt_deg", "rssi", "snr"]

CLASSES = ["background", "wildfire", "cigarette", "vehicle_exhaust", "dust_pollen", "fog",
           "incense", "charcoal_bbq"]  # 8 classes = the payload's 3-bit class field
CLASS_INDEX = {c: i for i, c in enumerate(CLASSES)}
