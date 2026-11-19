#!/usr/bin/env python3
"""Run the production PWM worker against a native clock and watchdog double."""

import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parent

HEADERS = {
    "sdkconfig.h": r"""
#define CONFIG_ESP_SYSTEM_PANIC_PRINT_REBOOT 1
#define CONFIG_ESP_TASK_WDT_INIT 1
#define CONFIG_ESP_TASK_WDT_PANIC 1
#define CONFIG_ESP_TASK_WDT_TIMEOUT_S 5
""",
    "esp_system.h": "[[noreturn]] void esp_restart();\n",
    "esp_timer.h": "#include <cstdint>\nint64_t esp_timer_get_time();\n",
    "esp_task_wdt.h": r"""
#pragma once
#include <cstdint>
enum { ESP_OK, ESP_FAIL };
using esp_task_wdt_user_handle_t = int *;
int esp_task_wdt_add_user(const char *, esp_task_wdt_user_handle_t *);
int esp_task_wdt_reset_user(esp_task_wdt_user_handle_t);
""",
    "freertos/FreeRTOS.h": r"""
#pragma once
#include <cstdint>
using TickType_t = uint32_t;
using portMUX_TYPE = int;
constexpr uint32_t configTICK_RATE_HZ = 1000;
constexpr TickType_t portMAX_DELAY = UINT32_MAX;
constexpr portMUX_TYPE portMUX_INITIALIZER_UNLOCKED = 0;
void portENTER_CRITICAL(portMUX_TYPE *);
void portEXIT_CRITICAL(portMUX_TYPE *);
""",
    "freertos/task.h": "#include <freertos/FreeRTOS.h>\nvoid vTaskDelay(TickType_t);\n",
}

CHECKS = r"""
#include "local_pwm.h"
#include <esp_task_wdt.h>
#include <freertos/task.h>
#include <cassert>
#include <cstring>
#include <vector>

using namespace aqua;
using namespace aqua::pwm;

struct WatchdogReset {};
struct SoftwareRestart {};
struct Finished {};
struct Write { uint64_t at; uint8_t channel; float level; };
struct Completion { Levels levels; uint64_t at; uint64_t late; };

struct Simulation {
  uint64_t now = 40007;
  uint64_t watchdogDeadline = 0;
  bool armed = false;
  bool failArm = false;
  bool failFeed = false;
  bool interruptsDeferred = false;
  bool stallSleeping = false;
  uint64_t sleepOverrun = 0;
  int criticalDepth = 0;
  int user = 0;
  int deadlineOffset = 0;
  unsigned stopAfter = 0;
  unsigned faults = 0;
  Snapshot input;
  Levels physical;
  std::vector<uint64_t> starts;
  std::vector<Write> writes;
  std::vector<Completion> completions;
  std::vector<uint64_t> feeds;
  void (*onSnapshot)() = nullptr;
  bool (*onWrite)(uint8_t) = nullptr;
} sim;

void advanceTo(uint64_t target) {
  assert(target >= sim.now);
  if (sim.armed && !sim.interruptsDeferred && target >= sim.watchdogDeadline) {
    if (sim.now < sim.watchdogDeadline) sim.now = sim.watchdogDeadline;
    sim.physical = {};
    throw WatchdogReset{};
  }
  sim.now = target;
}

int64_t esp_timer_get_time() { return sim.now; }
void portENTER_CRITICAL(portMUX_TYPE *) { ++sim.criticalDepth; }
void portEXIT_CRITICAL(portMUX_TYPE *) { assert(--sim.criticalDepth == 0); }
void vTaskDelay(TickType_t ticks) {
  assert(!sim.criticalDepth);
  if (ticks == portMAX_DELAY || sim.stallSleeping) {
    sim.interruptsDeferred = false;
    advanceTo(sim.now < sim.watchdogDeadline ? sim.watchdogDeadline : sim.now);
  } else {
    const uint64_t wakeAt = (sim.now / 1000 + ticks) * 1000 + sim.sleepOverrun;
    sim.sleepOverrun = 0;
    advanceTo(wakeAt);
  }
}
[[noreturn]] void esp_restart() { throw SoftwareRestart{}; }
int esp_task_wdt_add_user(const char *name, esp_task_wdt_user_handle_t *handle) {
  assert(!sim.armed && std::strcmp(name, "local PWM") == 0);
  if (sim.failArm) return ESP_FAIL;
  sim.armed = true;
  sim.watchdogDeadline = sim.now + WATCHDOG_US;
  *handle = &sim.user;
  return ESP_OK;
}
int esp_task_wdt_reset_user(esp_task_wdt_user_handle_t handle) {
  assert(sim.armed && handle == &sim.user && sim.criticalDepth == 1);
  assert(sim.now < sim.watchdogDeadline);
  if (sim.failFeed) return ESP_FAIL;
  sim.feeds.push_back(sim.now);
  sim.watchdogDeadline = sim.now + WATCHDOG_US;
  return ESP_OK;
}

Snapshot readSnapshot() {
  sim.starts.push_back(sim.now);
  if (sim.onSnapshot) sim.onSnapshot();
  return sim.input;
}
bool writeLevel(uint8_t channel, float level) {
  sim.writes.push_back({sim.now, channel, level});
  if (sim.onWrite && !sim.onWrite(channel)) return false;
  (channel == 0 ? sim.physical.warm : sim.physical.cool) = level;
  return true;
}
void completed(Levels levels, uint64_t at, uint64_t late) {
  assert(!sim.criticalDepth && sim.feeds.size() == sim.completions.size() + 1);
  assert(sim.feeds.back() == at && at == sim.now);
  sim.completions.push_back({levels, at, late});
  if (sim.completions.size() == sim.stopAfter) throw Finished{};
}
void fault() { ++sim.faults; sim.physical = {}; }

template<class Outcome> void run(uint8_t channels) {
  try { runWorker(channels, readSnapshot, writeLevel, completed, fault); }
  catch (const Outcome &) { return; }
  assert(false);
}

void expectLevels(Levels actual, float warm, float cool) {
  assert(actual.warm == warm && actual.cool == cool);
}

void prepareManual() {
  sim = {};
  sim.input.settings.mode = Mode::Manual;
  sim.input.settings.manualWarm = 100;
  sim.input.settings.manualCool = 30;
}

void modeChanges(uint8_t channels) {
  sim = {};
  sim.stopAfter = 9;
  sim.onSnapshot = [] {
    auto &input = sim.input;
    input.settings = defaults();
    input.settings.mode = Mode::Auto;
    input.secondOfDay = 17 * 3600;
    switch (sim.starts.size()) {
      case 1: break;  // Unknown time and permit at boot.
      case 2: input.clockValid = true; break;  // Still no permits.
      case 3: input.autoPermitted[0] = true; break;
      case 4: input.autoPermitted[1] = true; break;
      case 5: input.secondOfDay = 18 * 3600; break;  // First zero of the evening.
      case 6: input.secondOfDay = DAY_SECONDS + 17 * 3600; break;  // Invalid local time.
      case 7: input.clockValid = false; break;  // Time unavailable despite existing permits.
      case 8: input.settings.mode = Mode::Off; break;
      case 9:
        input.settings.mode = Mode::Manual;
        input.settings.manualWarm = 100;
        input.settings.manualCool = 30;
        input.clockValid = false;
        input.autoPermitted[0] = input.autoPermitted[1] = false;
        break;
    }
  };
  run<Finished>(channels);
  const float expected[][2] = {
    {0, 0}, {0, 0}, {50, 0}, {50, 50}, {0, 0}, {0, 0}, {0, 0}, {0, 0}, {100, 30}
  };
  assert(sim.writes.size() == sim.stopAfter * channels && sim.faults == 0);
  for (unsigned i = 0; i < sim.stopAfter; ++i) {
    const auto &done = sim.completions[i];
    const uint64_t slot = sim.starts[0] + i * CYCLE_US;
    assert(sim.starts[i] >= slot && sim.starts[i] - slot < 1000);
    assert(done.late == sim.starts[i] - slot);
    expectLevels(done.levels, expected[i][0], channels == 2 ? expected[i][1] : 0);
    for (uint8_t channel = 0; channel < channels; ++channel) {
      const auto &write = sim.writes[i * channels + channel];
      assert(write.channel == channel && write.level == expected[i][channel]);
    }
  }
}

void skipsMissedSlots(uint8_t channels) {
  prepareManual();
  sim.stopAfter = 3;
  sim.onSnapshot = [] { if (sim.starts.size() == 1) advanceTo(sim.now + 3 * CYCLE_US + 50000); };
  run<Finished>(channels);
  const uint64_t first = sim.starts[0];
  assert(sim.starts[1] >= first + 4 * CYCLE_US && sim.starts[1] < first + 4 * CYCLE_US + 1000);
  assert(sim.starts[2] >= first + 5 * CYCLE_US && sim.starts[2] < first + 5 * CYCLE_US + 1000);
  assert(sim.completions[0].at == first + 3 * CYCLE_US + 50000);

  prepareManual();
  sim.stopAfter = 2;
  sim.onSnapshot = [] { if (sim.starts.size() == 1) advanceTo(sim.now + CYCLE_US); };
  run<Finished>(channels);
  assert(sim.starts[1] == sim.starts[0] + CYCLE_US && sim.completions[1].late == 0);

  prepareManual();
  sim.stopAfter = 3;
  sim.sleepOverrun = 2 * CYCLE_US + 50000;
  run<Finished>(channels);
  assert(sim.completions[1].late == sim.starts[1] - sim.starts[0] - CYCLE_US);
  assert(sim.completions[1].late > 2 * CYCLE_US);
  assert(sim.starts[2] >= sim.starts[0] + 4 * CYCLE_US);
  assert(sim.completions[2].late < 1000);
}

void failureOrStall(uint8_t channels, uint8_t position, bool stalled) {
  prepareManual();
  sim.onWrite = stalled ? +[](uint8_t channel) {
    if (sim.starts.size() == 2 && channel == sim.user) advanceTo(sim.watchdogDeadline);
    return true;
  } : +[](uint8_t channel) { return sim.starts.size() != 2 || channel != sim.user; };
  sim.user = position;
  run<WatchdogReset>(channels);
  assert(sim.faults == (stalled ? 0 : 1));
  assert(sim.completions.size() == 1 && sim.starts.size() == 2);
  assert(sim.writes.size() == channels + position + 1 && sim.feeds.size() == 1);
  assert(sim.now == sim.feeds[0] + WATCHDOG_US);
  expectLevels(sim.physical, 0, 0);
}

void deadlineAtFinalWrite(uint8_t channels, int offset) {
  prepareManual();
  sim.user = channels - 1;
  sim.stopAfter = 2;
  sim.deadlineOffset = offset;
  sim.onWrite = [](uint8_t channel) {
    if (sim.starts.size() == 2 && channel == sim.user) {
      // At expiry we can reach the feed gate before delivery of the pending ISR.
      sim.interruptsDeferred = sim.deadlineOffset >= 0;
      advanceTo(static_cast<int64_t>(sim.watchdogDeadline) + sim.deadlineOffset);
    }
    return true;
  };
  if (offset < 0) {
    run<Finished>(channels);
    assert(sim.faults == 0 && sim.feeds.size() == 2 && sim.feeds[1] == sim.feeds[0] + WATCHDOG_US - 1);
  } else {
    // Model delivery of the pending watchdog when the defective worker parks.
    run<WatchdogReset>(channels);
    assert(sim.faults == 1 && sim.feeds.size() == 1);
  }
}

int main() {
  for (uint8_t channels : {1, 2}) {
    modeChanges(channels);
    skipsMissedSlots(channels);
    for (uint8_t channel = 0; channel < channels; ++channel) {
      failureOrStall(channels, channel, false);
      failureOrStall(channels, channel, true);
    }
    deadlineAtFinalWrite(channels, -1);
    deadlineAtFinalWrite(channels, 0);
    deadlineAtFinalWrite(channels, 1);
    prepareManual();
    sim.stallSleeping = true;
    run<WatchdogReset>(channels);
    assert(sim.starts.size() == 1 && sim.feeds.size() == 1 && sim.faults == 0);
    assert(sim.now == sim.feeds[0] + WATCHDOG_US);
    expectLevels(sim.physical, 0, 0);

    prepareManual();
    sim.failFeed = true;
    run<WatchdogReset>(channels);
    assert(sim.writes.size() == channels && sim.feeds.empty() && sim.completions.empty() && sim.faults == 1);

    prepareManual();
    sim.failArm = true;
    run<SoftwareRestart>(channels);
    assert(!sim.armed && sim.writes.empty() && sim.faults == 1);
  }
}
"""


def main():
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        for name, contents in HEADERS.items():
            target = work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(contents)
        checks = work / "checks.cpp"
        checks.write_text(CHECKS)
        binary = work / "test_local_pwm"
        subprocess.run([
            os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            "-I", str(work), "-I", str(ROOT / "src"),
            str(ROOT / "src/local_pwm.cpp"), str(checks), "-o", str(binary),
        ], check=True)
        subprocess.run([str(binary)], check=True)
    print("Local PWM worker tests passed for 1 and 2 channels.")


if __name__ == "__main__":
    main()
