// The Things Stack v3 uplink payload formatter for the 44-byte v1 payload.
// Paste into Applications -> Payload formatters -> Uplink -> Custom JavaScript.
var VARS = [
  ["pm1p0", 10, false], ["pm2p5", 10, false], ["pm4p0", 10, false], ["pm10p0", 10, false],
  ["nc0p5", 10, false], ["nc1p0", 10, false], ["nc2p5", 10, false], ["nc4p0", 10, false],
  ["nc10p0", 10, false], ["tps", 1000, false], ["rh", 100, true], ["temp", 200, true],
  ["voc_index", 10, true], ["nox_index", 10, true], ["raw_rh", 100, true], ["raw_temp", 200, true],
  ["raw_voc", 1, false], ["raw_nox", 1, false]
];
var CLASSES = ["background", "wildfire", "cigarette", "vehicle_exhaust", "dust_pollen", "fog",
  "incense", "charcoal_bbq"];

function decodeUplink(input) {
  var b = input.bytes;
  if (b.length !== 44 || b[0] !== 1) return { errors: ["expected 44-byte v1 payload"] };
  var u16 = function (o) { return (b[o] << 8) | b[o + 1]; };
  var data = {
    edge_class: CLASSES[b[1] & 7] || "unknown",
    burst: !!(b[1] & 8), tamper: !!(b[1] & 16), low_battery: !!(b[1] & 32),
    sensor_fault: !!(b[1] & 64), pm_fresh: !!(b[1] & 128),
    edge_wildfire_p: b[2] / 255, tilt_deg: b[3], battery_v: u16(4) / 1000, seq: u16(6)
  };
  for (var i = 0; i < 18; i++) {
    var raw = u16(8 + 2 * i), v = VARS[i];
    if (v[2]) { if (raw === 0x7fff) { data[v[0]] = null; continue; } if (raw > 0x7fff) raw -= 0x10000; }
    else if (raw === 0xffff) { data[v[0]] = null; continue; }
    data[v[0]] = raw / v[1];
  }
  return { data: data };
}
