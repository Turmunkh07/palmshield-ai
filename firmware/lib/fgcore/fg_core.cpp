// Mirrors fgopen/features.py, fgopen/forest.py (inference) and fgopen/payload.py.
#include "fg_core.h"

#include <math.h>

#include "fg_model.h"

static const double WINDOW_S = 360.0;
static const double BASE_TAU_S = 7200.0;
static const double ELEV_PM = 5.0;
static const double ELEV_GAP_S = 240.0;

void FgFeatureExtractor::update(double ts, const FgReading &r, double f[FG_N_FEATURES]) {
  const double *v = r.v;
  double pm25 = v[V_PM2P5];
  if (!has_base) {
    base[0] = pm25; base[1] = v[V_RAW_VOC]; base[2] = v[V_RAW_NOX]; base[3] = v[V_TEMP];
    last_ts = ts;
    has_base = true;
  }
  double dt = ts - last_ts;
  if (dt < 0) dt = 0;
  last_ts = ts;
  double d_pm25 = pm25 - base[0];
  bool quiet = d_pm25 < ELEV_PM && v[V_VOC_INDEX] < 150 && v[V_NOX_INDEX] < 20;
  if (quiet) {
    double a = dt > 0 ? 1 - exp(-dt / BASE_TAU_S) : 0.0;
    base[0] += a * (pm25 - base[0]);
    base[1] += a * (v[V_RAW_VOC] - base[1]);
    base[2] += a * (v[V_RAW_NOX] - base[2]);
    base[3] += a * (v[V_TEMP] - base[3]);
  }
  if (d_pm25 >= ELEV_PM) {
    if (!elev_active || ts - last_elev_ts > ELEV_GAP_S) { elev_start = ts; elev_active = true; }
    last_elev_ts = ts;
    has_last_elev = true;
  } else if (has_last_elev && ts - last_elev_ts > ELEV_GAP_S) {
    elev_active = false;
  }
  double elev_min = elev_active ? fmin(60.0, (ts - elev_start) / 60) : 0.0;

  // append, then drop from the front (same order as the Python list)
  win_ts[win_n] = ts; win_d[win_n] = d_pm25; win_pm[win_n] = pm25;
  win_n++;
  int drop = 0;
  while (drop < win_n && (ts - win_ts[drop] > WINDOW_S || win_n - drop > FG_MAX_WIN)) drop++;
  if (drop) {
    for (int i = drop; i < win_n; i++) { win_ts[i - drop] = win_ts[i]; win_d[i - drop] = win_d[i]; win_pm[i - drop] = win_pm[i]; }
    win_n -= drop;
  }
  int n = win_n;
  int pc = 0;
  for (int i = 0; i < n; i++) if (win_d[i] >= ELEV_PM) pc++;
  double persist = (double)pc / n;
  int third = n / 3 > 1 ? n / 3 : 1;
  double early = 0, late = 0;
  for (int i = 0; i < third; i++) early += win_d[i];
  for (int i = n - third; i < n; i++) late += win_d[i];
  early /= third; late /= third;
  double span_min = (win_ts[n - 1] - win_ts[0]) / 60;
  if (span_min < 1.0) span_min = 1.0;
  double slope = (late - early) / span_min;
  double mean = 0;
  for (int i = 0; i < n; i++) mean += win_pm[i];
  mean /= n;
  double var = 0;
  for (int i = 0; i < n; i++) var += (win_pm[i] - mean) * (win_pm[i] - mean);
  var /= n;
  double cv = sqrt(var) / (mean + 1.0);

  f[0] = d_pm25;
  f[1] = log1p(pm25 > 0 ? pm25 : 0.0);
  f[2] = v[V_PM1P0] / (pm25 + 0.5);
  f[3] = v[V_PM10P0] / (pm25 + 0.5);
  f[4] = v[V_TPS];
  f[5] = v[V_NC0P5] / (v[V_NC10P0] + 0.1);
  f[6] = v[V_VOC_INDEX];
  f[7] = v[V_NOX_INDEX];
  f[8] = (base[1] - v[V_RAW_VOC]) / 1000.0;
  f[9] = (v[V_RAW_NOX] - base[2]) / 1000.0;
  f[10] = v[V_TEMP] - base[3];
  f[11] = v[V_RH];
  f[12] = persist;
  f[13] = slope;
  f[14] = cv;
  f[15] = (v[V_VOC_INDEX] - 100.0) / ((d_pm25 > 0 ? d_pm25 : 0.0) + 5.0);
  f[16] = elev_min;
}

int fg_n_classes() { return FG_N_CLASSES; }

void fg_forest_proba(const double x[FG_N_FEATURES], float *probs) {
  double acc[FG_N_CLASSES] = {0};
  for (int t = 0; t < FG_N_TREES; t++) {
    int i = FG_ROOT[t];
    while (FG_FEAT[i] >= 0) i = (x[FG_FEAT[i]] <= (double)FG_THR[i]) ? FG_LEFT[i] : FG_RIGHT[i];
    const float *p = &FG_LEAF_P[FG_LEAF[i] * FG_N_CLASSES];
    for (int c = 0; c < FG_N_CLASSES; c++) acc[c] += p[c];
  }
  for (int c = 0; c < FG_N_CLASSES; c++) probs[c] = (float)(acc[c] / FG_N_TREES);
}

// SEN5x native scales, in VARIABLES order; signed flags likewise.
static const float SCALE[FG_N_VARS] = {10, 10, 10, 10, 10, 10, 10, 10, 10, 1000,
                                       100, 200, 10, 10, 100, 200, 1, 1};
static const bool SIGNED[FG_N_VARS] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 0, 0};

static inline void put16(uint8_t *p, uint16_t v) { p[0] = v >> 8; p[1] = v & 0xFF; }
static inline long clampl(long v, long lo, long hi) { return v < lo ? lo : (v > hi ? hi : v); }

size_t fg_encode(const FgReading &r, const FgUplinkMeta &m, uint8_t out[FG_PAYLOAD_SIZE]) {
  out[0] = 1;
  out[1] = (m.edge_class & 7) | (m.burst << 3) | (m.tamper << 4) | (m.low_batt << 5) | (m.fault << 6) |
           (m.pm_fresh << 7);
  out[2] = (uint8_t)clampl(lround(m.wildfire_p * 255), 0, 255);
  out[3] = (uint8_t)clampl(lround(m.tilt_deg), 0, 180);
  put16(out + 4, (uint16_t)clampl(lround(m.battery_v * 1000), 0, 65535));
  put16(out + 6, m.seq);
  for (int i = 0; i < FG_N_VARS; i++) {
    uint16_t w;
    if (!r.valid[i]) {
      w = SIGNED[i] ? 0x7FFF : 0xFFFF;
    } else if (SIGNED[i]) {
      w = (uint16_t)(int16_t)clampl(lround(r.v[i] * SCALE[i]), -32768, 32766);
    } else {
      w = (uint16_t)clampl(lround(r.v[i] * SCALE[i]), 0, 65534);
    }
    put16(out + 8 + 2 * i, w);
  }
  return FG_PAYLOAD_SIZE;
}
