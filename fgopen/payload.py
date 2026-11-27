"""Binary uplink format v1 — 44 bytes, fits LoRaWAN EU868 DR0 (51 B) and a
satellite short-burst packet.

  off len field
  0   1   version (0x01)
  1   1   flags: bits0-2 edge class, b3 burst, b4 tamper, b5 low battery,
                 b6 sensor fault, b7 PM fresh (PM block measured this cycle)
  2   1   edge wildfire probability (0-255)
  3   1   tilt from installed orientation, degrees (0-180)
  4   2   battery mV (uint16 BE)
  6   2   sequence number (uint16 BE)
  8   36  18 × 16-bit sensor values, BE, SEN5x native scaling (see variables)

Missing values use the SEN5x sentinels 0xFFFF (unsigned) / 0x7FFF (signed).
"""

import math
import struct

from .variables import VARIABLES, CLASSES

VERSION = 1
SIZE = 44
_FMT = ">BBBBHH" + "".join("h" if v.signed else "H" for v in VARIABLES)
assert struct.calcsize(_FMT) == SIZE


def _rnd(x):
    """Round half away from zero (matches C lround in the firmware)."""
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def _to_int(v, x):
    if x is None:
        return 0x7FFF if v.signed else 0xFFFF
    i = _rnd(x * v.scale)
    if v.signed:
        return max(-32768, min(32766, i))
    return max(0, min(65534, i))


def encode(reading: dict, *, edge_class=0, wildfire_p=0.0, burst=False, tamper=False,
           low_batt=False, fault=False, pm_fresh=True, tilt_deg=0.0, battery_v=4.0, seq=0) -> bytes:
    flags = (edge_class & 7) | (burst << 3) | (tamper << 4) | (low_batt << 5) | (fault << 6) | (pm_fresh << 7)
    vals = [_to_int(v, reading.get(v.key)) for v in VARIABLES]
    return struct.pack(_FMT, VERSION, flags, max(0, min(255, _rnd(wildfire_p * 255))),
                       max(0, min(180, _rnd(tilt_deg))), max(0, min(65535, _rnd(battery_v * 1000))),
                       seq & 0xFFFF, *vals)


def decode(buf: bytes) -> dict:
    if len(buf) != SIZE:
        raise ValueError(f"payload must be {SIZE} bytes, got {len(buf)}")
    ver, flags, p, tilt, mv, seq, *vals = struct.unpack(_FMT, buf)
    if ver != VERSION:
        raise ValueError(f"unsupported payload version {ver}")
    reading = {}
    for v, raw in zip(VARIABLES, vals):
        sentinel = 0x7FFF if v.signed else 0xFFFF
        reading[v.key] = None if raw == sentinel else raw / v.scale
    cls = flags & 7
    return {
        "reading": reading,
        "edge_class": CLASSES[cls] if cls < len(CLASSES) else "unknown",
        "edge_wildfire_p": p / 255,
        "burst": bool(flags & 8),
        "tamper": bool(flags & 16),
        "low_battery": bool(flags & 32),
        "sensor_fault": bool(flags & 64),
        "pm_fresh": bool(flags & 128),
        "tilt_deg": tilt,
        "battery_v": mv / 1000,
        "seq": seq,
    }
