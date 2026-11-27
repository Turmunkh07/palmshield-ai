"""On-device logic (Python twin of firmware/src/main.cpp's state machine).

Power strategy (SEN55 fan + laser ~60 mA, gas-only mode ~7 mA):
  * The SEN55 normally runs in RHT/Gas-only mode, so the VOC/NOx index keeps
    learning the local baseline 24/7 while the fan is off.
  * Every PM_PERIOD_S the full measurement (fan on) runs for PM_ON_S.
  * A gas trigger (VOC/NOx index jump) switches PM on immediately: smoke gases
    usually arrive before visible particle loads, which makes this the
    ultra-early path.
  * The classifier only runs on ticks with fresh PM data.
Uplinks: every NORMAL_UPLINK_S in quiet air; every BURST_UPLINK_S while
anything is anomalous, until BURST_HOLD_S after the last anomaly.
"""

from .features import FeatureExtractor, ELEV_PM
from .payload import encode
from .variables import CLASS_INDEX

TICK_S = 10
PM_PERIOD_S = 300
PM_ON_S = 30
NORMAL_UPLINK_S = 300
BURST_UPLINK_S = 30
BURST_HOLD_S = 600
GAS_TRIGGER_VOC = 180
GAS_TRIGGER_NOX = 20
LOW_BATT_V = 3.45
TAMPER_DEG = 15


class EdgeNode:
    def __init__(self, model, device_id):
        self.model = model
        self.device_id = device_id
        self.fx = FeatureExtractor()
        self.pm_until = 0.0
        self.next_pm = 0.0
        self.last_pm = None
        self.last_uplink = -1e9
        self.burst_until = -1e9
        self.seq = 0
        self.probs = [1.0] + [0.0] * (len(model.classes) - 1)
        self.pm_fresh = False

    def tick(self, ts, reading, *, battery_v=4.0, tilt_deg=0.0):
        """reading: full 18-variable SEN55 read. Returns payload bytes or None."""
        gas_trigger = reading["voc_index"] >= GAS_TRIGGER_VOC or reading["nox_index"] >= GAS_TRIGGER_NOX
        if gas_trigger or ts >= self.next_pm:
            if ts >= self.pm_until:
                self.next_pm = ts + PM_PERIOD_S
            self.pm_until = max(self.pm_until, ts + PM_ON_S)
        pm_on = ts < self.pm_until or gas_trigger
        r = dict(reading)
        if not pm_on and self.last_pm is not None:  # fan off: hold last PM block
            for k in ("pm1p0", "pm2p5", "pm4p0", "pm10p0", "nc0p5", "nc1p0", "nc2p5", "nc4p0", "nc10p0", "tps"):
                r[k] = self.last_pm[k]
        self.pm_fresh = pm_on
        anomalous = gas_trigger
        if pm_on:
            self.last_pm = r
            f = self.fx.update(ts, r)
            self.probs = self.model.proba(f)
            top = max(range(len(self.probs)), key=lambda c: self.probs[c])
            anomalous |= f[0] >= ELEV_PM or top != CLASS_INDEX["background"]
            if anomalous:
                self.pm_until = max(self.pm_until, ts + PM_ON_S)  # keep fan on while anomalous
        if anomalous:
            self.burst_until = ts + BURST_HOLD_S
        burst = ts < self.burst_until
        period = BURST_UPLINK_S if burst else NORMAL_UPLINK_S
        if ts - self.last_uplink < period:
            return None
        self.last_uplink = ts
        self.seq += 1
        top = max(range(len(self.probs)), key=lambda c: self.probs[c])
        return encode(r, edge_class=top, wildfire_p=self.probs[CLASS_INDEX["wildfire"]], burst=burst,
                      tamper=tilt_deg > TAMPER_DEG, low_batt=battery_v < LOW_BATT_V,
                      pm_fresh=self.pm_fresh, tilt_deg=tilt_deg, battery_v=battery_v, seq=self.seq)
