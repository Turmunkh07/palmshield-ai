// Host-side harness: reads "ts v0 ... v17" lines on stdin, prints features,
// class probabilities and the encoded payload so Python can compare.
#include <stdio.h>

#include "../lib/fgcore/fg_core.h"

int main() {
  FgFeatureExtractor fx;
  FgReading r;
  double ts;
  float probs[16];
  double f[FG_N_FEATURES];
  uint16_t seq = 0;
  while (scanf("%lf", &ts) == 1) {
    for (int i = 0; i < FG_N_VARS; i++) {
      scanf("%lf", &r.v[i]);
      r.valid[i] = true;
    }
    fx.update(ts, r, f);
    fg_forest_proba(f, probs);
    int top = 0;
    for (int c = 1; c < fg_n_classes(); c++) if (probs[c] > probs[top]) top = c;
    FgUplinkMeta m = {(uint8_t)top, probs[1], true, false, false, false, true, 2.0f, 3.987f, ++seq};
    uint8_t pl[FG_PAYLOAD_SIZE];
    fg_encode(r, m, pl);
    printf("F");
    for (int i = 0; i < FG_N_FEATURES; i++) printf(" %.17g", f[i]);
    printf("\nP");
    for (int c = 0; c < fg_n_classes(); c++) printf(" %.9g", probs[c]);
    printf("\nB ");
    for (int i = 0; i < FG_PAYLOAD_SIZE; i++) printf("%02x", pl[i]);
    printf("\n");
  }
  return 0;
}
