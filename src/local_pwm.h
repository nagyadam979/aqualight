#pragma once

#include "schedule.h"

namespace aqua::pwm {

constexpr uint64_t CYCLE_US = 100000;
constexpr uint32_t WATCHDOG_MS = 5000;  // Keep the pinned SDK default for WP1.
constexpr uint64_t WATCHDOG_US = WATCHDOG_MS * 1000ULL;

struct Snapshot {
  Settings settings;
  bool clockValid = false;
  uint32_t secondOfDay = 0;
  bool autoPermitted[2] = {};
};

// The PWM task owns both the hardware writes and the watchdog subscription.
// completed receives the time of the last successful write and the start delay.
[[noreturn]] void runWorker(uint8_t channels, Snapshot (*snapshot)(),
                            bool (*writeLevel)(uint8_t, float),
                            void (*completed)(Levels, uint64_t, uint64_t),
                            void (*fault)());

}  // namespace aqua::pwm
