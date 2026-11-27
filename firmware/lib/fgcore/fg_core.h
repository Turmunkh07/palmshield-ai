// ForestGuard-Open portable core: features, forest inference, payload.
// No Arduino dependencies — compiled on the host by tests/test_firmware_parity.py.
#pragma once
#include <stddef.h>
#include <stdint.h>

#define FG_N_VARS 18
#define FG_N_FEATURES 17
#define FG_PAYLOAD_SIZE 44
#define FG_MAX_WIN 64

// Order matches fgopen/variables.py VARIABLES.
enum FgVar {
  V_PM1P0, V_PM2P5, V_PM4P0, V_PM10P0,
  V_NC0P5, V_NC1P0, V_NC2P5, V_NC4P0, V_NC10P0, V_TPS,
  V_RH, V_TEMP, V_VOC_INDEX, V_NOX_INDEX,
  V_RAW_RH, V_RAW_TEMP, V_RAW_VOC, V_RAW_NOX
};

struct FgReading {
  double v[FG_N_VARS];
  bool valid[FG_N_VARS];
};

struct FgFeatureExtractor {
  bool has_base = false;
  double base[4] = {0, 0, 0, 0};  // pm2p5, raw_voc, raw_nox, temp
  double win_ts[FG_MAX_WIN + 1], win_d[FG_MAX_WIN + 1], win_pm[FG_MAX_WIN + 1];
  int win_n = 0;
  double last_ts = 0;
  bool elev_active = false;
  double elev_start = 0, last_elev_ts = 0;
  bool has_last_elev = false;

  void update(double ts, const FgReading &r, double out[FG_N_FEATURES]);
};

// Random-forest class probabilities (FG_N_CLASSES from fg_model.h).
void fg_forest_proba(const double x[FG_N_FEATURES], float *probs_out);
int fg_n_classes();

struct FgUplinkMeta {
  uint8_t edge_class;
  float wildfire_p;
  bool burst, tamper, low_batt, fault, pm_fresh;
  float tilt_deg, battery_v;
  uint16_t seq;
};

// Encode the 44-byte v1 payload. Returns bytes written.
size_t fg_encode(const FgReading &r, const FgUplinkMeta &m, uint8_t out[FG_PAYLOAD_SIZE]);
