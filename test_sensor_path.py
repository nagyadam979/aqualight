#!/usr/bin/env python3
"""Run the production AHT20 worker against monotonic time and native I2C doubles."""
from pathlib import Path
import os
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent

PLATFORM = r'''
#pragma once
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <cstring>

using gpio_num_t = int;
using esp_err_t = int;
constexpr int ESP_OK = 0, ESP_ERR_NOT_FOUND = 0x105, ESP_FAIL = -1,
              ESP_ERR_INVALID_STATE = 0x103, ESP_ERR_TIMEOUT = 0x107;
constexpr int I2C_NUM_0 = 0, I2C_CLK_SRC_DEFAULT = 1, I2C_ADDR_BIT_LEN_7 = 7;
constexpr int GPIO_MODE_INPUT_OUTPUT_OD = 1;
constexpr int GPIO_PULLUP_ONLY = 1;
struct i2c_master_bus_config_t {
  int i2c_port, sda_io_num, scl_io_num, clk_source, glitch_ignore_cnt;
  struct { bool enable_internal_pullup; } flags;
};
struct i2c_device_config_t {
  int dev_addr_length, device_address, scl_speed_hz, scl_wait_us;
};
using i2c_master_bus_handle_t = int *;
using i2c_master_dev_handle_t = int *;
int gpio_get_level(gpio_num_t);
esp_err_t gpio_set_direction(gpio_num_t, int);
esp_err_t gpio_set_pull_mode(gpio_num_t, int);
esp_err_t gpio_set_level(gpio_num_t, int);
esp_err_t i2c_new_master_bus(const i2c_master_bus_config_t *, i2c_master_bus_handle_t *);
esp_err_t i2c_master_bus_add_device(i2c_master_bus_handle_t, const i2c_device_config_t *, i2c_master_dev_handle_t *);
esp_err_t i2c_master_bus_rm_device(i2c_master_dev_handle_t);
esp_err_t i2c_del_master_bus(i2c_master_bus_handle_t);
esp_err_t i2c_master_transmit(i2c_master_dev_handle_t, const uint8_t *, size_t, int);
esp_err_t i2c_master_receive(i2c_master_dev_handle_t, uint8_t *, size_t, int);
esp_err_t i2c_master_probe(i2c_master_bus_handle_t, uint16_t, int);
esp_err_t i2c_master_bus_reset(i2c_master_bus_handle_t);
constexpr int ESP_LOG_NONE = 0;
inline void esp_log_level_set(const char *tag, int level) {
  assert(std::strcmp(tag, "i2c.master") == 0 && level == ESP_LOG_NONE);
}
int64_t esp_timer_get_time();
void esp_rom_delay_us(uint32_t);
using TickType_t = uint32_t;
constexpr uint32_t configTICK_RATE_HZ = 1000;
void vTaskDelay(TickType_t ticks);
using portMUX_TYPE = bool;
#define portMUX_INITIALIZER_UNLOCKED false
inline void portENTER_CRITICAL(bool *locked) { assert(!*locked); *locked = true; }
inline void portEXIT_CRITICAL(bool *locked) { assert(*locked); *locked = false; }
'''

CHECKS = r'''
#include "platform.h"
#include "local_sampling.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <initializer_list>
#include <map>
#include <string>
#include <utility>
#include <vector>

using aqua::sampling::Pins;
using aqua::sampling::SensorSnapshot;

struct Call {
  char kind;
  std::vector<uint8_t> bytes;
  int result = ESP_OK;
  uint64_t duration = 1000;
  int sda = 1, scl = 1;
};
struct Observed {
  char kind;
  uint64_t started;
};
struct Scenario {
  uint64_t now = 0;
  std::vector<Call> calls;
  std::map<uint64_t, uint64_t> wakeAt;
  std::vector<Observed> observed;
  std::vector<SensorSnapshot> snapshots;
  std::vector<SensorSnapshot> beforeTriggers;
  unsigned index = 0, stopAfter = 1;
  int sda = 1, scl = 1, bus = 0, device = 0, sclPin = 3;
  bool gpioActive = false, gpioSdaDriveLow = false, gpioSclDriveLow = false;
  int externalSda = 1, externalScl = 1, releaseSdaAfterPulses = 1, sclRiseCount = 0;
  std::vector<std::pair<int, int>> gpioLevels, gpioDirections;
  std::vector<std::pair<int, int>> gpioPullModes;
} fake;

void add(char kind, std::initializer_list<uint8_t> bytes = {}, int result = ESP_OK,
         uint64_t duration = 1000, int sda = 1, int scl = 1) {
  fake.calls.push_back({kind, bytes, result, duration, sda, scl});
}
const Call &take(char kind) {
  assert(fake.index < fake.calls.size());
  fake.observed.push_back({kind, fake.now});
  const auto &call = fake.calls[fake.index++];
  assert(call.kind == kind);
  fake.now += call.duration;
  if (kind != 'D' && kind != 'B') {
    fake.sda = call.sda;
    fake.scl = call.scl;
  }
  return call;
}
void coldStart() { add('O'); add('A'); }
void init(uint8_t status = 0x18) {
  add('W', {0xba});
  add('W', {0xbe, 0x08, 0x00});
  add('R', {status});
}
void initBusyThenReady() {
  add('W', {0xba});
  add('W', {0xbe, 0x08, 0x00});
  add('R', {0x98});
  add('R', {0x18});
}
void initBusyPolls(unsigned count, uint8_t status = 0x98) {
  add('W', {0xba});
  add('W', {0xbe, 0x08, 0x00});
  for (unsigned i = 0; i < count; ++i) add('R', {status});
}
std::vector<uint8_t> measurementFrame(uint8_t status = 0x18, uint32_t rawT = 0x60000,
                                     uint32_t rawH = 0xa0000, bool badCrc = false) {
  std::vector<uint8_t> bytes{
    status, uint8_t(rawH >> 12), uint8_t(rawH >> 4),
    uint8_t((rawH << 4) | (rawT >> 16)), uint8_t(rawT >> 8), uint8_t(rawT),
  };
  uint8_t crc = 0xff;
  for (uint8_t byte : bytes) {
    crc ^= byte;
    for (int bit = 0; bit < 8; ++bit) {
      const bool topBit = crc >= 128;
      crc *= 2;
      if (topBit) crc ^= 0x31;
    }
  }
  bytes.push_back(crc ^ badCrc);
  return bytes;
}
void reading(uint8_t status = 0x18, uint32_t rawT = 0x60000, uint32_t rawH = 0xa0000,
             bool badCrc = false, uint64_t readDuration = 1000, int sda = 1, int scl = 1) {
  const auto bytes = measurementFrame(status, rawT, rawH, badCrc);
  add('W', {0xac, 0x33, 0x00});
  fake.calls.push_back({'R', bytes, ESP_OK, readDuration, sda, scl});
}
void badInit() {
  add('W', {0xba}, ESP_FAIL, 1000, 0, 1);
  add('D'); add('B');
}

int64_t esp_timer_get_time() { return fake.now; }
void esp_rom_delay_us(uint32_t us) { fake.now += us; }
void vTaskDelay(TickType_t ticks) {
  assert(ticks > 0);
  fake.now += uint64_t(ticks) * 1000;
  auto scripted = fake.wakeAt.find(fake.now);
  if (scripted != fake.wakeAt.end()) {
    assert(scripted->second >= fake.now);
    fake.now = scripted->second;
  }
}
int gpio_get_level(gpio_num_t pin) {
  assert(pin == 1 || pin == fake.sclPin);
  return pin == 1 ? fake.sda : fake.scl;
}
esp_err_t gpio_set_direction(gpio_num_t pin, int mode) {
  assert((pin == 1 || pin == fake.sclPin) && mode == GPIO_MODE_INPUT_OUTPUT_OD);
  fake.gpioDirections.push_back({pin, mode});
  if (!fake.gpioActive) {
    fake.externalSda = fake.sda;
    fake.externalScl = fake.scl;
    fake.gpioSdaDriveLow = fake.gpioSclDriveLow = false;
    fake.sclRiseCount = 0;
    fake.gpioActive = true;
  }
  return ESP_OK;
}
esp_err_t gpio_set_pull_mode(gpio_num_t pin, int mode) {
  assert(fake.gpioActive && (pin == 1 || pin == fake.sclPin) && mode == GPIO_PULLUP_ONLY);
  fake.gpioPullModes.push_back({pin, mode});
  return ESP_OK;
}
esp_err_t gpio_set_level(gpio_num_t pin, int level) {
  assert((pin == 1 || pin == fake.sclPin) && (level == 0 || level == 1));
  fake.gpioLevels.push_back({pin, level});
  if (!fake.gpioActive) return ESP_OK;
  if (pin == 1) {
    fake.gpioSdaDriveLow = level == 0;
    fake.sda = fake.gpioSdaDriveLow ? 0 : fake.externalSda;
  } else {
    const int before = fake.scl;
    fake.gpioSclDriveLow = level == 0;
    fake.scl = fake.gpioSclDriveLow ? 0 : fake.externalScl;
    if (before == 0 && fake.scl == 1) {
      ++fake.sclRiseCount;
      if (fake.releaseSdaAfterPulses > 0 && fake.sclRiseCount >= fake.releaseSdaAfterPulses) {
        fake.externalSda = 1;
        if (!fake.gpioSdaDriveLow) fake.sda = 1;
      }
    }
  }
  return ESP_OK;
}
esp_err_t i2c_new_master_bus(const i2c_master_bus_config_t *c, i2c_master_bus_handle_t *bus) {
  assert(c->i2c_port == I2C_NUM_0 && c->sda_io_num == 1 && c->scl_io_num == fake.sclPin);
  assert(c->clk_source == I2C_CLK_SRC_DEFAULT && c->flags.enable_internal_pullup);
  fake.gpioActive = false;
  *bus = &fake.bus;
  return take('O').result;
}
esp_err_t i2c_master_bus_add_device(i2c_master_bus_handle_t bus, const i2c_device_config_t *c,
                                    i2c_master_dev_handle_t *device) {
  assert(bus == &fake.bus && c->dev_addr_length == I2C_ADDR_BIT_LEN_7);
  assert(c->device_address == 0x38 && c->scl_speed_hz == 100000 && c->scl_wait_us == 0);
  *device = &fake.device;
  return take('A').result;
}
esp_err_t i2c_master_transmit(i2c_master_dev_handle_t device, const uint8_t *data, size_t n, int timeout) {
  assert(device == &fake.device && timeout == 50);
  if (data[0] == 0xac) fake.beforeTriggers.push_back(aqua::sampling::snapshot());
  const auto &call = take('W');
  assert(call.bytes.size() == n && std::equal(call.bytes.begin(), call.bytes.end(), data));
  return call.result;
}
esp_err_t i2c_master_receive(i2c_master_dev_handle_t device, uint8_t *data, size_t n, int timeout) {
  assert(device == &fake.device && timeout == 50);
  const auto &call = take('R');
  if (call.result == ESP_OK) {
    assert(call.bytes.size() == n);
    std::copy(call.bytes.begin(), call.bytes.end(), data);
  } else {
    // A failed receive may already have modified part of the caller's buffer.
    std::copy_n(call.bytes.begin(), std::min(call.bytes.size(), n), data);
  }
  return call.result;
}
esp_err_t i2c_master_probe(i2c_master_bus_handle_t bus, uint16_t addr, int timeout) {
  assert(bus == &fake.bus && addr == 0x38 && timeout == 50);
  // Pinned IDF C3 probe can crash in its ISR after a failed receive. No
  // diagnostic outcome may call it, including an init failure after a read.
  assert(false && "unsafe diagnostic I2C probe");
  return ESP_FAIL;
}
esp_err_t i2c_master_bus_reset(i2c_master_bus_handle_t bus) {
  assert(bus == &fake.bus);
  return take('X').result;
}
esp_err_t i2c_master_bus_rm_device(i2c_master_dev_handle_t device) {
  assert(device == &fake.device);
  return take('D').result;
}
esp_err_t i2c_del_master_bus(i2c_master_bus_handle_t bus) {
  assert(bus == &fake.bus);
  return take('B').result;
}

struct Stop {};
void onSlot(const SensorSnapshot &sample) {
  const auto latest = aqua::sampling::snapshot();
  assert(latest.slotId == sample.slotId && latest.completedUs == sample.completedUs);
  assert(latest.okay == sample.okay);
  assert(sample.slotId == sample.validSlots + sample.failedSlots + sample.missedSlots);
  fake.snapshots.push_back(sample);
  if (fake.snapshots.size() == fake.stopAfter) throw Stop();
}
void run(unsigned slots = 1) {
  fake.stopAfter = slots;
  Pins pins{1, fake.sclPin, onSlot};
  try { aqua::sampling::worker(&pins); }
  catch (const Stop &) {}
  assert(fake.index == fake.calls.size());
  for (const auto &call : fake.calls)
    assert(!(call.kind == 'W' && call.bytes.size() == 1 && call.bytes[0] == 0x71));
  assert(fake.snapshots.size() == slots);
}

void checkGood(const SensorSnapshot &sample, uint64_t id, uint64_t completion) {
  assert(sample.okay && sample.ready && sample.sampled);
  assert(sample.slotId == id && sample.completedUs == completion);
  assert(sample.sampleAt == uint32_t(completion / 1000));
  assert(sample.temperature == 25.0f && sample.humidity == 62.5f);
  assert(sample.rawFrameFresh && sample.rawFrameSlotId == id);
  const auto expectedFrame = measurementFrame();
  assert(std::equal(sample.rawFrame, sample.rawFrame + 7, expectedFrame.begin()));
}

int main() {
  assert(aqua::sampling::snapshot().slotId == 0 && !aqua::sampling::snapshot().sampled);
  coldStart(); init(); reading(); reading();
  run(2);
  // Install, power up, reset, calibrate, read status, then trigger one paired conversion.
  const uint64_t timings[] = {0, 1000, 102000, 133000, 144000, 155000, 237000, 5000000, 5082000};
  assert(fake.observed.size() == 9);
  for (unsigned i = 0; i < 9; ++i) assert(fake.observed[i].started == timings[i]);
  checkGood(fake.snapshots[0], 1, 238000);
  checkGood(fake.snapshots[1], 2, 5083000);
  assert(fake.snapshots[0].lastStatusByte == 0x18 && fake.snapshots[0].lastBusResetErr == INT32_MIN);

  // A CRC-bad frame with an idle bus retries the measurement directly. A
  // valid retry makes the slot good without bus clear or sensor reset.
  fake = {};
  const auto corruptFrame = measurementFrame(0x1c, 0x60000, 0xa0000, true);
  coldStart(); init(); reading(0x1c, 0x60000, 0xa0000, true); reading();
  run();
  const auto crcFailure = fake.snapshots[0];
  const auto retriedGoodFrame = measurementFrame();
  assert(crcFailure.okay && crcFailure.ready && crcFailure.sampled);
  assert(crcFailure.validSlots == 1 && crcFailure.failedSlots == 0);
  assert(crcFailure.diagnostics.firstErrorStatus == 4 && crcFailure.diagnostics.readFailures == 1);
  assert(crcFailure.rawFrameFresh && crcFailure.rawFrameSlotId == 1);
  assert(std::equal(crcFailure.rawFrame, crcFailure.rawFrame + 7, retriedGoodFrame.begin()));
  assert(std::count_if(fake.calls.begin(), fake.calls.end(), [](const Call &call) { return call.kind == 'X'; }) == 0);

  // Two CRC-bad frames retain the second full frame and make no bus clear or
  // soft-reset/init between measurements.
  fake = {};
  const auto secondCorruptFrame = measurementFrame(0x3c, 0x50000, 0x70000, true);
  coldStart(); init(); reading(0x1c, 0x60000, 0xa0000, true);
  reading(0x3c, 0x50000, 0x70000, true);
  run();
  const auto twoCrcFailures = fake.snapshots[0];
  assert(!twoCrcFailures.okay && twoCrcFailures.ready);
  assert(twoCrcFailures.failedSlots == 1);
  assert(twoCrcFailures.diagnostics.lastErrorStatus == 4);
  assert(twoCrcFailures.rawFrameFresh && twoCrcFailures.rawFrameSlotId == 1);
  assert(std::equal(twoCrcFailures.rawFrame, twoCrcFailures.rawFrame + 7, secondCorruptFrame.begin()));
  assert(std::count_if(fake.calls.begin(), fake.calls.end(), [](const Call &call) { return call.kind == 'X'; }) == 0);
  unsigned crcWarmResets = 0, crcWarmCalibrates = 0, crcTriggers = 0;
  for (size_t i = 0; i < fake.calls.size(); ++i) {
    if (i > 4 && fake.calls[i].kind == 'W' && fake.calls[i].bytes == std::vector<uint8_t>{0xba}) ++crcWarmResets;
    if (i > 4 && fake.calls[i].kind == 'W' && fake.calls[i].bytes == std::vector<uint8_t>{0xbe, 0x08, 0x00}) ++crcWarmCalibrates;
    if (fake.calls[i].kind == 'W' && fake.calls[i].bytes == std::vector<uint8_t>{0xac, 0x33, 0x00}) ++crcTriggers;
  }
  assert(crcWarmResets == 0 && crcWarmCalibrates == 0 && crcTriggers == 2);

  // A complete CRC-bad receive remains fresh even when recovery after a low
  // line fails. Exercise SDA-low and SCL-low independently.
  for (int lowLine = 0; lowLine < 2; ++lowLine) {
    fake = {};
    const int sda = lowLine == 0 ? 0 : 1;
    const int scl = lowLine == 0 ? 1 : 0;
    const auto retainedFrame = measurementFrame(0x3c, 0x50000, 0x70000, true);
    coldStart(); init();
    reading(0x1c, 0x60000, 0xa0000, true, 1000, sda, scl);
    add('D', {}, ESP_ERR_INVALID_STATE);
    init();
    reading(0x3c, 0x50000, 0x70000, true, 1000, sda, scl);
    add('D', {}, ESP_ERR_INVALID_STATE);
    run();
    const auto retainedCrcFrame = fake.snapshots[0];
    assert(!retainedCrcFrame.okay && !retainedCrcFrame.ready);
    assert(retainedCrcFrame.diagnostics.lastErrorStatus == 4);
    assert(retainedCrcFrame.lastBusResetErr == ESP_ERR_INVALID_STATE);
    assert(retainedCrcFrame.rawFrameFresh && retainedCrcFrame.rawFrameSlotId == 1);
    assert(std::equal(retainedCrcFrame.rawFrame, retainedCrcFrame.rawFrame + 7, retainedFrame.begin()));
    assert(fake.gpioDirections.empty() && fake.gpioLevels.empty());
  }

  // If SCL never rises within its bound, recovery releases both pins and
  // records the timeout before the fresh retry rebuilds the I2C handles.
  fake = {};
  coldStart(); init(); reading(0x1c, 0x60000, 0xa0000, true, 1000, 1, 0);
  add('D'); add('B'); coldStart(); init(); reading();
  run();
  assert(fake.snapshots[0].okay && fake.snapshots[0].validSlots == 1);
  assert(fake.snapshots[0].lastBusResetErr == ESP_ERR_TIMEOUT);
  assert(fake.sclRiseCount == 0 && fake.gpioDirections.size() == 2 && fake.gpioPullModes.size() == 2);

  // An all-high bus after a transport failure gets only the explicit STOP,
  // with no nine-clock clear.
  fake = {};
  coldStart(); init();
  add('W', {0xac, 0x33, 0x00}); add('R', {0x1c}, ESP_FAIL);
  add('D'); add('B'); coldStart(); init(); reading();
  run();
  assert(fake.snapshots[0].okay && fake.snapshots[0].lastBusResetErr == ESP_OK);
  assert(fake.sclRiseCount == 1 && fake.gpioDirections.size() == 2);
  assert(std::count_if(fake.calls.begin(), fake.calls.end(), [](const Call &call) { return call.kind == 'X'; }) == 0);

  // A transport error with SDA held low is cleared after successful driver
  // teardown; STOP follows the third SCL pulse that releases SDA.
  fake = {};
  fake.releaseSdaAfterPulses = 3;
  coldStart(); init();
  add('W', {0xac, 0x33, 0x00}); add('R', {0x1c}, ESP_FAIL, 1000, 0, 1);
  add('D'); add('B'); coldStart(); init(); reading();
  run();
  assert(fake.snapshots[0].okay && fake.snapshots[0].lastBusResetErr == ESP_OK);
  assert(fake.sclRiseCount == 4 && fake.gpioDirections.size() == 2 && fake.gpioPullModes.size() == 2);
  assert(fake.gpioDirections[0] == std::make_pair(1, GPIO_MODE_INPUT_OUTPUT_OD));
  assert(fake.gpioDirections[1] == std::make_pair(fake.sclPin, GPIO_MODE_INPUT_OUTPUT_OD));
  assert(fake.gpioPullModes[0] == std::make_pair(1, GPIO_PULLUP_ONLY));
  assert(fake.gpioPullModes[1] == std::make_pair(fake.sclPin, GPIO_PULLUP_ONLY));
  assert(std::count_if(fake.calls.begin(), fake.calls.end(), [](const Call &call) { return call.kind == 'O'; }) == 2);
  assert(std::count_if(fake.calls.begin(), fake.calls.end(), [](const Call &call) { return call.kind == 'A'; }) == 2);
  const std::vector<std::pair<int, int>> stopTail{
    {fake.sclPin, 0}, {1, 0}, {fake.sclPin, 1}, {1, 1}, {1, 1}, {fake.sclPin, 1}
  };
  assert(fake.gpioLevels.size() >= stopTail.size());
  assert(std::equal(stopTail.begin(), stopTail.end(), fake.gpioLevels.end() - stopTail.size()));
  assert(!fake.gpioSdaDriveLow && !fake.gpioSclDriveLow);

  // SDA still held after nine pulses aborts before STOP and leaves both pins
  // released; the next attempt reconstructs the handles and can read again.
  fake = {};
  fake.releaseSdaAfterPulses = 0;
  coldStart(); init();
  add('W', {0xac, 0x33, 0x00}); add('R', {0x1c}, ESP_FAIL, 1000, 0, 1);
  add('D'); add('B'); coldStart(); init(); reading();
  run();
  assert(fake.snapshots[0].okay && fake.snapshots[0].lastBusResetErr == ESP_ERR_INVALID_STATE);
  assert(fake.sclRiseCount == 9 && !fake.gpioSdaDriveLow && !fake.gpioSclDriveLow);
  assert(std::count(fake.gpioLevels.begin(), fake.gpioLevels.end(), std::make_pair(1, 0)) == 0);

  // A failed device removal aborts before GPIO ownership changes; existing
  // handles remain usable for the warm retry.
  fake = {};
  coldStart(); init();
  add('W', {0xac, 0x33, 0x00}); add('R', {0x1c}, ESP_FAIL, 1000, 0, 1);
  add('D', {}, ESP_ERR_INVALID_STATE); init(); reading();
  run();
  assert(fake.snapshots[0].okay && fake.snapshots[0].lastBusResetErr == ESP_ERR_INVALID_STATE);
  assert(fake.gpioDirections.empty() && fake.gpioPullModes.empty());

  // If device removal succeeds but bus deletion fails, keep the bus handle and
  // attach only a new device on retry. Do not hand pins to GPIO.
  fake = {};
  coldStart(); init();
  add('W', {0xac, 0x33, 0x00}); add('R', {0x1c}, ESP_FAIL, 1000, 0, 1);
  add('D'); add('B', {}, ESP_ERR_INVALID_STATE); add('A'); init(); reading();
  run();
  assert(fake.snapshots[0].okay && fake.snapshots[0].lastBusResetErr == ESP_ERR_INVALID_STATE);
  assert(std::count_if(fake.calls.begin(), fake.calls.end(), [](const Call &call) { return call.kind == 'O'; }) == 1);
  assert(std::count_if(fake.calls.begin(), fake.calls.end(), [](const Call &call) { return call.kind == 'A'; }) == 2);
  assert(fake.gpioDirections.empty() && fake.gpioPullModes.empty());

  // Teardown can exhaust the absolute 110 ms release budget. In that case no
  // GPIO clock/STOP sequence is started, and the fixed sampling grid remains.
  fake = {};
  coldStart(); init();
  add('W', {0xac, 0x33, 0x00}); add('R', {0x1c}, ESP_FAIL, 1000, 0, 1);
  add('D', {}, ESP_OK, 1000); add('B', {}, ESP_OK, 109000); coldStart(); init(); reading();
  run();
  assert(fake.snapshots[0].okay && fake.snapshots[0].lastBusResetErr == ESP_ERR_TIMEOUT);
  assert(fake.gpioDirections.empty() && fake.gpioPullModes.empty());
  assert(fake.snapshots[0].slotId == 1 && fake.snapshots[0].completedUs < 5000000);
  assert(std::count_if(fake.calls.begin(), fake.calls.end(), [](const Call &call) {
    return call.kind == 'W' && call.bytes == std::vector<uint8_t>{0xba};
  }) == 2);

  // A receive that fails after writing a partial prefix must not replace the
  // previous frame; its old slot ID remains available with freshness cleared.
  fake = {};
  coldStart(); init(); reading();
  add('W', {0xac, 0x33, 0x00}); add('R', {0x1c, 0xaa}, ESP_FAIL);
  add('D'); add('B'); coldStart(); badInit();
  run(2);
  const auto partialRead = fake.snapshots[1];
  assert(!partialRead.rawFrameFresh && partialRead.rawFrameSlotId == 1);
  const auto previousFrame = measurementFrame();
  assert(std::equal(partialRead.rawFrame, partialRead.rawFrame + 7, previousFrame.begin()));

  // A busy+calibrated status must be polled clear before the one measurement trigger.
  fake = {};
  coldStart(); initBusyThenReady(); reading();
  run();
  checkGood(fake.snapshots[0], 1, 249000);
  unsigned statusReads = 0, triggers = 0;
  for (const auto &call : fake.calls) {
    if (call.kind == 'R' && call.bytes.size() == 1) ++statusReads;
    if (call.kind == 'W' && call.bytes == std::vector<uint8_t>{0xac, 0x33, 0x00}) ++triggers;
  }
  assert(statusReads == 2 && triggers == 1);
  assert(fake.snapshots[0].lastStatusByte == 0x18);

  // The 220 ms transfer admission guard and 10 ms poll interval bound the
  // status polls within each unchanged attempt deadline.
  fake = {};
  coldStart(); initBusyPolls(89); add('X', {}, ESP_ERR_NOT_FOUND);
  initBusyPolls(98); add('X', {}, ESP_ERR_NOT_FOUND);
  run();
  unsigned stuckTriggers = 0, stuckStatusReads = 0;
  for (const auto &call : fake.calls) {
    if (call.kind == 'W' && call.bytes == std::vector<uint8_t>{0xac, 0x33, 0x00}) ++stuckTriggers;
    if (call.kind == 'R' && call.bytes.size() == 1) ++stuckStatusReads;
  }
  const auto stuckBusy = fake.snapshots[0];
  assert(!stuckBusy.okay && stuckBusy.diagnostics.initFailures == 2 && !stuckBusy.diagnostics.readAttempts);
  assert(std::string(stuckBusy.diagnostics.lastErrorOp) == "calibration_busy_wait");
  assert(std::string(stuckBusy.diagnostics.lastErrorCause) == "busy_timeout");
  assert(stuckBusy.lastStatusByte == 0x98 && stuckTriggers == 0);
  assert(stuckBusy.lastBusResetErr == ESP_ERR_NOT_FOUND && stuckBusy.lastBusResetMs == 1);
  assert(stuckStatusReads == 187);

  // Bus release flips line levels; diagnostics retain the original failure.
  fake = {};
  coldStart(); badInit(); coldStart(); badInit(); coldStart(); init(); reading();
  run(2);
  const auto failedInit = fake.snapshots[0];
  assert(!failedInit.ready && !failedInit.okay && !failedInit.sampled);
  assert(failedInit.failedSlots == 1 && failedInit.diagnostics.initFailures == 2);
  assert(failedInit.diagnostics.readAttempts == 0 && failedInit.probe == -1);
  assert(failedInit.diagnostics.lastStatus == 253 && failedInit.diagnostics.lastInitMs == 3);
  assert(std::string(failedInit.diagnostics.firstErrorPhase) == "init");
  assert(std::string(failedInit.diagnostics.lastErrorOp) == "soft_reset");
  assert(std::string(failedInit.diagnostics.lastErrorCause) == "i2c");
  assert(failedInit.diagnostics.lastErrorEspErr == ESP_FAIL);
  assert(!failedInit.firstSdaHigh && failedInit.firstSclHigh);
  assert(!failedInit.lastSdaHigh && failedInit.lastSclHigh);
  assert(failedInit.sdaHigh && failedInit.sclHigh);
  checkGood(fake.snapshots[1], 2, 5138050);
  assert(fake.snapshots[1].probe == -1 && fake.snapshots[1].diagnostics.consecutiveFailures == 0);

  // A subsequent init failure uses its own status and preserves the first CRC error and line pair.
  fake = {};
  coldStart(); init(); reading(0x18, 0x60000, 0xa0000, true, 1000, 1, 0);
  add('D'); add('B'); coldStart(); badInit(); coldStart(); init(); reading();
  run(2);
  const auto failedRead = fake.snapshots[0];
  assert(!failedRead.okay && !failedRead.ready && !failedRead.sampled);
  assert(std::isnan(failedRead.temperature) && std::isnan(failedRead.humidity));
  assert(failedRead.diagnostics.firstErrorStatus == 4 && failedRead.diagnostics.lastErrorStatus == 253);
  assert(failedRead.diagnostics.firstErrorAt == 238 && failedRead.diagnostics.lastErrorAt == 248);
  assert(std::string(failedRead.diagnostics.firstErrorPhase) == "read");
  assert(std::string(failedRead.diagnostics.lastErrorPhase) == "init");
  assert(failedRead.firstSdaHigh && !failedRead.firstSclHigh);
  assert(!failedRead.lastSdaHigh && failedRead.lastSclHigh);
  assert(fake.snapshots[1].diagnostics.firstErrorStatus == 4 && fake.snapshots[1].diagnostics.lastErrorStatus == 253);

  // Reproduce the crash sequence: failed receive, bus release, failed reset,
  // then recovery on the next slot. Never replace the failed transaction with
  // a diagnostic probe; the original read failure must remain visible.
  fake = {};
  coldStart(); init();
  add('W', {0xac, 0x33, 0x00});
  add('R', {}, ESP_FAIL, 1000, 0, 1); add('D'); add('B'); coldStart(); badInit();
  coldStart(); init(); reading();
  run(2);
  assert(!fake.snapshots[0].okay && fake.snapshots[0].probe == -1);
  assert(fake.snapshots[0].diagnostics.firstErrorStatus == 3);
  assert(fake.snapshots[0].diagnostics.lastErrorStatus == 253);
  assert(!fake.snapshots[0].firstSdaHigh && fake.snapshots[0].firstSclHigh);
  checkGood(fake.snapshots[1], 2, 5138050);

  // One retry is allowed and successful retry yields one valid slot, even after a bad reading.
  fake = {};
  coldStart(); init(); reading(0x98); add('X'); init(); reading();
  run();
  checkGood(fake.snapshots[0], 1, 375000);
  assert(fake.snapshots[0].validSlots == 1 && fake.snapshots[0].failedSlots == 0);
  assert(fake.snapshots[0].diagnostics.firstErrorStatus == 1 && fake.snapshots[0].diagnostics.readFailures == 1);
  assert(fake.snapshots[0].diagnostics.consecutiveFailures == 0);

  // Reject CRC-valid but physically invalid values and readings without calibration.
  fake = {};
  coldStart(); init(); reading(0x18, 0x04000); add('X'); init(); reading(0x10); add('X');
  run();
  const auto invalid = fake.snapshots[0];
  assert(!invalid.okay && invalid.failedSlots == 1 && invalid.diagnostics.readFailures == 2);
  assert(invalid.diagnostics.firstErrorStatus == 254 && invalid.diagnostics.lastErrorStatus == 3);
  assert(std::string(aqua::sensorStatusText(invalid.diagnostics.firstErrorStatus)) == "invalid_sample");
  assert(std::count_if(fake.calls.begin(), fake.calls.end(), [](const Call &call) { return call.kind == 'X'; }) == 2);

  // Preserve a low-level receive error and local busy/calibration causes separately.
  fake = {};
  coldStart();
  add('W', {0xba}); add('W', {0xbe, 0x08, 0x00}); add('R', {}, ESP_FAIL); add('D'); add('B');
  coldStart();
  add('W', {0xba}); add('W', {0xbe, 0x08, 0x00}); add('R', {}, ESP_FAIL); add('D'); add('B');
  run();
  assert(std::string(fake.snapshots[0].diagnostics.lastErrorOp) == "status_read");
  assert(std::string(fake.snapshots[0].diagnostics.lastErrorCause) == "i2c");
  assert(fake.snapshots[0].diagnostics.lastErrorEspErr == ESP_FAIL);

  fake = {};
  coldStart(); init(0x10); add('X'); init(0x10); add('X');
  run();
  assert(std::string(fake.snapshots[0].diagnostics.lastErrorOp) == "calibration_check");
  assert(std::string(fake.snapshots[0].diagnostics.lastErrorCause) == "uncalibrated");
  assert(fake.snapshots[0].diagnostics.lastErrorEspErr == 0);
  assert(std::string(fake.snapshots[0].diagnostics.lastErrorCause) == "uncalibrated");

  fake = {};
  coldStart(); init(); reading(0x98); add('X'); init(); reading();
  run();
  assert(std::string(fake.snapshots[0].diagnostics.lastErrorOp) == "busy_check");
  assert(std::string(fake.snapshots[0].diagnostics.lastErrorCause) == "busy");
  assert(fake.snapshots[0].diagnostics.lastErrorEspErr == 0);

  // Local attempt deadline failure is distinguishable from driver I2C errors.
  fake = {};
  coldStart(); add('W', {0xba}, ESP_OK, 3600000); add('X');
  run();
  assert(fake.snapshots[0].diagnostics.lastErrorStatus == 253);
  assert(std::string(fake.snapshots[0].diagnostics.lastErrorOp) == "soft_reset");
  assert(std::string(fake.snapshots[0].diagnostics.lastErrorCause) == "deadline");
  assert(fake.snapshots[0].diagnostics.lastErrorEspErr == ESP_ERR_TIMEOUT);

  // Retry admission includes release time. Exact equality excludes the retry.
  for (const uint64_t slack : {0ULL, 1ULL}) {
    fake = {};
    fake.wakeAt[5000000] = 8450000 - slack;
    coldStart(); init(); reading();
    add('W', {0xac, 0x33, 0x00}, ESP_FAIL, 60000); add('D', {}, ESP_OK, 1000); add('B', {}, ESP_OK, 38985);
    if (slack) { coldStart(); init(); reading(); }
    run(2);
    assert(fake.snapshots[1].okay == (slack == 1));
    assert(fake.snapshots[1].slotId == 2);
    assert(fake.snapshots[1].diagnostics.firstErrorStatus == 2);
    assert(fake.snapshots[1].failedSlots == (slack ? 0 : 1));
  }

  // No catch-up measurements. Observe accounted misses while the next read is in progress.
  fake = {};
  fake.wakeAt[5000000] = 16000000;
  coldStart(); init(); reading(); reading(); reading();
  run(3);
  checkGood(fake.snapshots[1], 4, 16083000);
  checkGood(fake.snapshots[2], 5, 20083000);
  const auto missed = fake.beforeTriggers[1];
  assert(missed.slotId == 3 && missed.validSlots == 1 && missed.missedSlots == 2);
  assert(!missed.okay && missed.sampled && missed.sampleAt == fake.snapshots[0].sampleAt);
  assert(std::isnan(missed.temperature) && std::isnan(missed.humidity));
  assert(missed.diagnostics.readAttempts == 1);

  // A late dispatch in the current slot with no first-attempt budget is also a miss.
  fake = {};
  fake.wakeAt[5000000] = 8550000;
  coldStart(); init(); reading(); reading();
  run(2);
  checkGood(fake.snapshots[1], 3, 10083000);
  assert(fake.snapshots[1].missedSlots == 1);

  // Drop a completion past the attempt deadline, then resume on the original grid.
  fake = {};
  coldStart(); init(); reading(0x18, 0x60000, 0xa0000, false, 3748000); add('X');
  init(); reading();
  run(2);
  assert(!fake.snapshots[0].okay && fake.snapshots[0].failedSlots == 1);
  assert(fake.snapshots[0].diagnostics.lastStatus == 3);
  checkGood(fake.snapshots[1], 2, 5136000);

  // Sample age retains the compatibility millis representation through rollover.
  fake = {};
  fake.now = uint64_t(UINT32_MAX - 300) * 1000;
  const auto origin = fake.now;
  coldStart(); init(); reading(); reading();
  run(2);
  checkGood(fake.snapshots[0], 1, origin + 238000);
  checkGood(fake.snapshots[1], 2, origin + 5083000);
  assert(fake.snapshots[1].sampleAt - fake.snapshots[0].sampleAt == 4845);
  // Both board pinouts sustain a full ten-minute window without other services.
  for (const int scl : {0, 3}) {
    fake = {};
    fake.sclPin = scl;
    coldStart(); init();
    for (unsigned i = 0; i < 120; ++i) reading();
    run(120);
    checkGood(fake.snapshots[0], 1, 238000);
    for (unsigned i = 1; i < 120; ++i) {
      checkGood(fake.snapshots[i], i + 1, uint64_t(i) * 5000000 + 83000);
    }
    assert(fake.snapshots.back().validSlots == 120 && fake.snapshots.back().failedSlots == 0);
    assert(fake.snapshots.back().missedSlots == 0 && fake.snapshots.back().diagnostics.initAttempts == 1);
  }
  fake = {};
  for (unsigned i = 0; i < 120; ++i) {
    coldStart();
    badInit();
    coldStart();
    badInit();
  }
  run(120);
  const auto unavailable = fake.snapshots.back();
  assert(unavailable.completedUs == 119 * 5000000ULL + 11000);
  assert(unavailable.failedSlots == 120 && unavailable.validSlots == 0 && unavailable.missedSlots == 0);
  assert(unavailable.diagnostics.initFailures == 240 && !unavailable.sampled);
  std::puts("PASS production sensor worker: AHT20 timing/CRC, status read without 0x71 payload, I2C/deadline/busy/calibration diagnostics, fixed grid, release/retry deadlines, missed slots, millis wrap");
}
'''

with tempfile.TemporaryDirectory(prefix="aqualight-sensor-path-") as directory:
    temp = Path(directory)
    (temp / "platform.h").write_text(PLATFORM)
    for name in ("driver/gpio.h", "driver/i2c_master.h", "esp_err.h", "esp_log.h", "esp_timer.h", "esp_rom_sys.h",
                 "freertos/FreeRTOS.h", "freertos/task.h"):
        stub = temp / name
        stub.parent.mkdir(parents=True, exist_ok=True)
        stub.write_text('#include "platform.h"\n')
    cpp, binary = temp / "check.cpp", temp / "check"
    cpp.write_text(CHECKS)
    subprocess.run([
        os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
        "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
        "-I", str(ROOT / "src"), "-I", str(temp),
        str(ROOT / "src/local_sampling.cpp"), str(cpp), "-o", str(binary),
    ], check=True)
    subprocess.run([str(binary)], check=True)
