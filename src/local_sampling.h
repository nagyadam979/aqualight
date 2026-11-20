#pragma once

#include <cmath>
#include <climits>
#include <cstdint>

#include "diagnostics.h"

namespace aqua::sampling {

struct SensorSnapshot {
  bool ready = false, okay = false, sampled = false;
  float temperature = NAN, humidity = NAN;
  uint32_t sampleAt = 0;
  uint8_t rawFrame[7] = {};
  bool rawFrameFresh = false;
  uint64_t rawFrameSlotId = 0;
  SensorDiagnostics diagnostics;
  int probe = -1;
  int16_t lastStatusByte = -1;
  int32_t lastBusResetErr = INT32_MIN;
  uint32_t lastBusResetMs = 0;
  bool sdaHigh = true, sclHigh = true;
  bool firstSdaHigh = false, firstSclHigh = false;
  bool lastSdaHigh = false, lastSclHigh = false;
  uint64_t validSlots = 0, failedSlots = 0, missedSlots = 0;
  // One-based ID of the latest accounted slot, zero until the first outcome.
  uint64_t slotId = 0;
  // Monotonic time when that outcome was accounted for.
  uint64_t completedUs = 0;
};

struct Pins {
  int sda;
  int scl;
  // Called once per attempted slot after publication. Must return without waiting.
  void (*onSlot)(const SensorSnapshot &) = nullptr;
};

void worker(void *argument);
SensorSnapshot snapshot();

}  // namespace aqua::sampling
