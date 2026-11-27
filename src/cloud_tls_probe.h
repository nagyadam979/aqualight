#pragma once

#include <cstdint>

#if defined(LED_CLOUD_RADIO_PROBE) && LED_CLOUD_RADIO_PROBE && \
    (!defined(LED_BLE_ONLY) || !LED_BLE_ONLY) && \
    (!defined(LED_CHANNELS) || LED_CHANNELS == 2)
namespace cloudtlsprobe {

enum class Phase : uint8_t { Idle, Running, Verified, Failed };

struct Result {
  Phase phase = Phase::Idle;
  int32_t error = 0;
  uint32_t freeBefore = 0;
  uint32_t largestBefore = 0;
  uint32_t minFree = 0;
};

// Starts at most one attempt per boot. Keep the probe radio window open while
// the result is Running. A terminal result is published after socket cleanup.
bool start();
Result status();

}  // namespace cloudtlsprobe
#endif
