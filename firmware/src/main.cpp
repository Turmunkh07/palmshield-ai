// ForestGuard-Open node firmware.
// Target: ESP32-S3 + SX1262 (e.g. Heltec WiFi LoRa 32 V3) + Sensirion SEN55 + MPU-6050.
// Logic mirrors fgopen/edge.py; features/forest/payload live in lib/fgcore.
//
// Power: SEN55 runs in RHT/Gas-only mode (fan off, ~7 mA) so the VOC/NOx
// index keeps learning 24/7. The PM block (fan + laser) is switched on every
// PM_PERIOD_S for PM_ON_S, and immediately when the gas indices jump.
#include <Arduino.h>
#include <RadioLib.h>
#include <SensirionI2CSen5x.h>
#include <Wire.h>
#include <esp_sleep.h>
#include <math.h>

#include "config.h"  // copy config.h.example -> config.h (LoRaWAN keys, pins)
#include "fg_core.h"

// ---- tunables (can be changed over the air, downlink fPort 10) ------------
struct Cfg {
  uint16_t tick_s = 10, pm_period_s = 300, pm_on_s = 30;
  uint16_t normal_uplink_s = 300, burst_uplink_s = 30, burst_hold_s = 600;
  uint16_t gas_trig_voc = 180, gas_trig_nox = 20;
  uint8_t tamper_deg = 15;
} cfg;

static const float LOW_BATT_V = 3.45f;
static const float ELEV_PM = 5.0f;

SensirionI2CSen5x sen5x;
SX1262 radio = new Module(LORA_NSS, LORA_DIO1, LORA_RST, LORA_BUSY);
LoRaWANNode node(&radio, &LORAWAN_REGION);
FgFeatureExtractor fx;

RTC_DATA_ATTR float ref_g[3] = {0, 0, 0};  // gravity vector at install
bool pm_mode = false;
double now_s = 0, pm_until = 0, next_pm = 0, last_uplink = -1e9, burst_until = -1e9;
uint16_t seq = 0;
float probs[8] = {1, 0, 0, 0, 0, 0, 0, 0};
FgReading last_pm_block;
bool have_pm_block = false;

// ---- peripherals -----------------------------------------------------------
static void imu_init() {
  Wire.beginTransmission(0x68); Wire.write(0x6B); Wire.write(0); Wire.endTransmission();
}

static bool imu_gravity(float g[3]) {
  Wire.beginTransmission(0x68); Wire.write(0x3B);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom(0x68, 6) != 6) return false;
  for (int i = 0; i < 3; i++) { int16_t v = (Wire.read() << 8) | Wire.read(); g[i] = v / 16384.0f; }
  return true;
}

static float tilt_deg() {
  float g[3];
  if (!imu_gravity(g)) return 0;
  float n1 = sqrtf(g[0] * g[0] + g[1] * g[1] + g[2] * g[2]);
  float n0 = sqrtf(ref_g[0] * ref_g[0] + ref_g[1] * ref_g[1] + ref_g[2] * ref_g[2]);
  if (n0 < 0.5f) { memcpy(ref_g, g, sizeof g); return 0; }  // first boot = installed pose
  float c = (g[0] * ref_g[0] + g[1] * ref_g[1] + g[2] * ref_g[2]) / (n0 * n1);
  return acosf(fmaxf(-1, fminf(1, c))) * 57.2958f;
}

static float battery_v() {
#ifdef VBAT_CTRL
  pinMode(VBAT_CTRL, OUTPUT); digitalWrite(VBAT_CTRL, VBAT_CTRL_ON); delay(5);
#endif
  float v = analogReadMilliVolts(VBAT_ADC) * VBAT_DIVIDER / 1000.0f;
#ifdef VBAT_CTRL
  digitalWrite(VBAT_CTRL, !VBAT_CTRL_ON);
#endif
  return v;
}

static void set_pm_mode(bool on) {
  if (on == pm_mode) return;
  sen5x.stopMeasurement();
  if (on) sen5x.startMeasurement(); else sen5x.startMeasurementWithoutPm();
  pm_mode = on;
  if (on) delay(1100);  // first PM sample after fan spin-up
}

static inline void put(FgReading &r, int i, float v) { r.valid[i] = !isnan(v); r.v[i] = isnan(v) ? 0 : v; }

// Read all 18 SEN55 variables. Returns false on bus error.
static bool read_sen55(FgReading &r) {
  float pm1, pm25, pm4, pm10, rh, t, voc, nox, nc05, nc1, nc25, nc4, nc10, tps;
  if (sen5x.readMeasuredValues(pm1, pm25, pm4, pm10, rh, t, voc, nox)) return false;
  put(r, V_RH, rh); put(r, V_TEMP, t); put(r, V_VOC_INDEX, voc); put(r, V_NOX_INDEX, nox);
  if (pm_mode && !sen5x.readMeasuredPmValues(pm1, pm25, pm4, pm10, nc05, nc1, nc25, nc4, nc10, tps)) {
    put(r, V_PM1P0, pm1); put(r, V_PM2P5, pm25); put(r, V_PM4P0, pm4); put(r, V_PM10P0, pm10);
    put(r, V_NC0P5, nc05); put(r, V_NC1P0, nc1); put(r, V_NC2P5, nc25); put(r, V_NC4P0, nc4);
    put(r, V_NC10P0, nc10); put(r, V_TPS, tps);
  } else {
    for (int i = V_PM1P0; i <= V_TPS; i++) r.valid[i] = false;
  }
  int16_t raw_rh, raw_t; uint16_t raw_voc, raw_nox;
  if (!sen5x.readMeasuredRawValues(raw_rh, raw_t, raw_voc, raw_nox)) {
    put(r, V_RAW_RH, raw_rh / 100.0f); put(r, V_RAW_TEMP, raw_t / 200.0f);
    put(r, V_RAW_VOC, raw_voc); put(r, V_RAW_NOX, raw_nox);
  }
  return true;
}

// ---- LoRaWAN ---------------------------------------------------------------
static void lorawan_join() {
  node.beginOTAA(JOIN_EUI, DEV_EUI, (uint8_t *)NWK_KEY, (uint8_t *)APP_KEY);
  for (int attempt = 0; attempt < 10; attempt++) {
    int16_t st = node.activateOTAA();
    if (st == RADIOLIB_LORAWAN_NEW_SESSION) return;
    Serial.printf("join failed (%d), retry\n", st);
    delay(15000 * (attempt + 1));
  }
}

static void handle_downlink(uint8_t port, const uint8_t *d, size_t n) {
  // fPort 10: little-endian Cfg overwrite (location-specific tuning, OTA)
  if (port == 10 && n == sizeof(Cfg)) memcpy(&cfg, d, sizeof(Cfg));
}

static void uplink(const uint8_t *pl, size_t n) {
  uint8_t down[64]; size_t down_n = sizeof down;
  LoRaWANEvent_t evUp, evDown;
  int16_t st = node.sendReceive((uint8_t *)pl, n, 1, down, &down_n, false, &evUp, &evDown);
  if (st > 0 && down_n) handle_downlink(evDown.fPort, down, down_n);
  else if (st < 0) Serial.printf("uplink error %d\n", st);
}

// ---- main loop -------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  Wire.begin(I2C_SDA, I2C_SCL);
  sen5x.begin(Wire);
  sen5x.deviceReset();
  sen5x.setTemperatureOffsetSimple(SEN55_TEMP_OFFSET);  // enclosure self-heating
  sen5x.startMeasurementWithoutPm();
  imu_init();
  radio.begin();
  lorawan_join();
}

void loop() {
  FgReading r;
  if (!read_sen55(r)) { delay(1000); return; }
  bool gas_trigger = (r.valid[V_VOC_INDEX] && r.v[V_VOC_INDEX] >= cfg.gas_trig_voc) ||
                     (r.valid[V_NOX_INDEX] && r.v[V_NOX_INDEX] >= cfg.gas_trig_nox);
  if (gas_trigger || now_s >= next_pm) {
    if (now_s >= pm_until) next_pm = now_s + cfg.pm_period_s;
    if (pm_until < now_s + cfg.pm_on_s) pm_until = now_s + cfg.pm_on_s;
  }
  bool pm_on = now_s < pm_until || gas_trigger;
  if (pm_on && !pm_mode) { set_pm_mode(true); read_sen55(r); }
  if (!pm_on && pm_mode) set_pm_mode(false);

  bool fresh = pm_on && r.valid[V_PM2P5];
  if (!fresh && have_pm_block)  // fan off: carry the last PM block
    for (int i = V_PM1P0; i <= V_TPS; i++) { r.v[i] = last_pm_block.v[i]; r.valid[i] = last_pm_block.valid[i]; }

  bool all_valid = true;
  for (int i = 0; i < FG_N_VARS; i++) all_valid &= r.valid[i];
  bool anomalous = gas_trigger;
  if (fresh && all_valid) {
    last_pm_block = r; have_pm_block = true;
    double f[FG_N_FEATURES];
    fx.update(now_s, r, f);
    fg_forest_proba(f, probs);
    int top = 0;
    for (int c = 1; c < fg_n_classes(); c++) if (probs[c] > probs[top]) top = c;
    anomalous |= f[0] >= ELEV_PM || top != 0;
    if (anomalous && pm_until < now_s + cfg.pm_on_s) pm_until = now_s + cfg.pm_on_s;
  }
  if (anomalous) burst_until = now_s + cfg.burst_hold_s;
  bool burst = now_s < burst_until;
  double period = burst ? cfg.burst_uplink_s : cfg.normal_uplink_s;
  if (now_s - last_uplink >= period) {
    last_uplink = now_s;
    int top = 0;
    for (int c = 1; c < fg_n_classes(); c++) if (probs[c] > probs[top]) top = c;
    float tilt = tilt_deg(), vb = battery_v();
    FgUplinkMeta m = {(uint8_t)top, probs[1], burst, tilt > cfg.tamper_deg, vb < LOW_BATT_V,
                      !all_valid, fresh, tilt, vb, ++seq};
    uint8_t pl[FG_PAYLOAD_SIZE];
    fg_encode(r, m, pl);
    uplink(pl, sizeof pl);
  }
  // light sleep keeps RAM (baselines, LoRaWAN session) and the SEN55 running
  esp_sleep_enable_timer_wakeup((uint64_t)cfg.tick_s * 1000000ULL);
  esp_light_sleep_start();
  now_s += cfg.tick_s;
}
