#include "local_sampling.h"

#include <driver/gpio.h>
#include <driver/i2c_master.h>
#include <esp_err.h>
#include <esp_log.h>
#include <esp_rom_sys.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include <algorithm>
#include <cstring>

namespace aqua::sampling {
namespace {

constexpr uint64_t SlotUs = 5000000;
constexpr uint8_t Address = 0x38;
constexpr uint8_t BusyBit = 0x80;
constexpr uint8_t CalibratedBit = 0x08;
constexpr uint8_t InitFailed = 253;
constexpr uint8_t InvalidSample = 254;
constexpr int TransferTimeoutMs = 50;

// Control setting matching the former Wire transport: 100 kHz, IDF's default
// SCL wait, and a 50 ms transfer timeout. Reserve 220 ms before a transfer
// for admission; this is a guard estimate, not a hard wall-clock bound.
constexpr uint64_t TransferUs = 220000;
constexpr uint64_t ReleaseUs = 110000;
// Five nominal transfers; extra busy polls share the same absolute budget.
// Cold-start/reset/command/conversion waits (231 ms), GPIO and driver setup,
// and a separately reserved bus release are also included.
constexpr uint64_t AttemptUs = 1450000;

portMUX_TYPE snapshotMux = portMUX_INITIALIZER_UNLOCKED;
SensorSnapshot published;

uint64_t nowUs() { return esp_timer_get_time(); }
uint32_t toMs(uint64_t us) { return static_cast<uint32_t>(us / 1000); }

bool fits(uint64_t now, uint64_t deadline, uint64_t duration) {
  return now < deadline && duration < deadline - now;
}

void waitUntil(uint64_t target) {
  for (uint64_t now = nowUs(); now < target; now = nowUs()) {
    constexpr uint32_t TickUs = 1000000 / configTICK_RATE_HZ;
    const auto ticks = static_cast<TickType_t>((target - now) / TickUs);
    vTaskDelay(ticks > 0 ? ticks : 1);
  }
}

void publish(const SensorSnapshot &state) {
  portENTER_CRITICAL(&snapshotMux);
  published = state;
  portEXIT_CRITICAL(&snapshotMux);
}

struct Lines {
  bool sda;
  bool scl;
};

// This worker exclusively owns I2C0. Transfers are short, synchronous and
// send STOP. There are no background completions to leak into another slot.
class Aht20 {
 public:
  explicit Aht20(const Pins &pins)
      : sda(static_cast<gpio_num_t>(pins.sda)), scl(static_cast<gpio_num_t>(pins.scl)) {}

  Lines lines() const { return {gpio_get_level(sda) != 0, gpio_get_level(scl) != 0}; }

  bool initialize(uint64_t deadline) {
    failure_ = {};
    if (!bus) {
      i2c_master_bus_config_t config = {};
      config.i2c_port = I2C_NUM_0;
      config.sda_io_num = sda;
      config.scl_io_num = scl;
      config.clk_source = I2C_CLK_SRC_DEFAULT;
      config.glitch_ignore_cnt = 7;
      config.flags.enable_internal_pullup = true;
      const esp_err_t error = i2c_new_master_bus(&config, &bus);
      if (error != ESP_OK) return fail("bus_create", "i2c", error);
    }
    if (!device) {
      i2c_device_config_t config = {};
      config.dev_addr_length = I2C_ADDR_BIT_LEN_7;
      config.device_address = Address;
      // Match the former Wire transport settings. Zero selects the IDF's
      // default SCL wait on this target.
      config.scl_speed_hz = 100000;
      config.scl_wait_us = 0;
      const esp_err_t error = i2c_master_bus_add_device(bus, &config, &device);
      if (error != ESP_OK) return fail("device_add", "i2c", error);
    }

    // Preserve the sensor's power-up/reset/calibration sequence. Only the
    // first initialization needs the power-up delay.
    if (!poweredUp) {
      if (!wait(100, deadline, "power_wait")) return false;
      poweredUp = true;
    }
    const uint8_t reset[] = {0xba};
    const uint8_t calibrate[] = {0xbe, 0x08, 0x00};
    uint8_t status = 0;
    if (!write(reset, sizeof(reset), deadline, "soft_reset") || !wait(30, deadline, "reset_wait") ||
        !write(calibrate, sizeof(calibrate), deadline, "calibrate") || !wait(10, deadline, "calibration_wait") ||
        // Use a direct status read, as supported by the Adafruit AHTX0 driver.
        // The previous AHTxx driver instead wrote its 0x71 status command first.
        !receive(&status, 1, deadline, "status_read")) return false;
    lastStatusByte_ = status;
    if (status == 0xff) return fail("status_check", "invalid_status");
    while (status & BusyBit) {
      if (!waitBusy(deadline) || !receive(&status, 1, deadline, "status_read")) return false;
      lastStatusByte_ = status;
      if (status == 0xff) return fail("status_check", "invalid_status");
    }
    if (!(status & CalibratedBit)) return fail("calibration_check", "uncalibrated");
    return wait(10, deadline, "settle_wait");
  }

  uint8_t read(float &temperature, float &humidity, uint64_t deadline, uint8_t rawFrame[7]) const {
    failure_ = {};
    lastFrameReceived_ = false;
    const uint8_t trigger[] = {0xac, 0x33, 0x00};
    uint8_t data[7];
    if (!write(trigger, sizeof(trigger), deadline, "read_trigger")) return 2;
    if (!wait(81, deadline, "conversion_wait") || !receive(data, sizeof(data), deadline, "read_data")) return 3;
    std::memcpy(rawFrame, data, sizeof(data));
    lastFrameReceived_ = true;
    lastStatusByte_ = data[0];
    if (data[0] & BusyBit) { fail("busy_check", "busy"); return 1; }

    uint8_t crc = 0xff;
    for (unsigned byte = 0; byte < 6; ++byte) {
      crc ^= data[byte];
      for (unsigned bit = 0; bit < 8; ++bit) {
        crc = (crc & 0x80) ? (crc << 1) ^ 0x31 : crc << 1;
      }
    }
    if (crc != data[6]) { fail("crc_check", "crc_error"); return 4; }
    if (!(data[0] & CalibratedBit)) { fail("calibration_check", "uncalibrated"); return 3; }

    const uint32_t rawHumidity = (uint32_t(data[1]) << 12) | (uint32_t(data[2]) << 4) | (data[3] >> 4);
    const uint32_t rawTemperature = (uint32_t(data[3] & 0x0f) << 16) | (uint32_t(data[4]) << 8) | data[5];
    temperature = rawTemperature * (200.0f / 1048576) - 50;
    humidity = rawHumidity * (100.0f / 1048576);
    return 0;
  }

  const char *errorOperation() const { return failure_.operation; }
  const char *errorCause() const { return failure_.cause; }
  int32_t errorCode() const { return failure_.espError; }
  int16_t lastStatusByte() const { return lastStatusByte_; }
  bool lastFrameReceived() const { return lastFrameReceived_; }

  struct ResetResult { int32_t error = INT32_MIN; uint32_t durationMs = 0; };

  ResetResult release() {
    const uint64_t start = nowUs();
    const uint64_t deadline = start + ReleaseUs;
    const Lines initialLines = lines();
    const bool transportFailure = std::strcmp(failure_.cause, "i2c") == 0;

    // Keep the existing FSM reset for local/protocol failures on an idle bus.
    // Transport errors and low lines instead need the GPIO recovery sequence:
    // the C3 hardware bus-clear generates clocks but no explicit STOP.
    if (!transportFailure && initialLines.sda && initialLines.scl) {
      const esp_err_t error = bus ? i2c_master_bus_reset(bus) : ESP_ERR_INVALID_STATE;
      return {error, toMs(nowUs() - start)};
    }

    if (!bus) return {ESP_ERR_INVALID_STATE, toMs(nowUs() - start)};
    if (device) {
      const esp_err_t error = i2c_master_bus_rm_device(device);
      if (error != ESP_OK) return {error, toMs(nowUs() - start)};
      device = nullptr;
    }
    const esp_err_t deleteError = i2c_del_master_bus(bus);
    if (deleteError != ESP_OK) return {deleteError, toMs(nowUs() - start)};
    bus = nullptr;

    // Teardown is required to quiesce the peripheral, but may itself consume
    // the release budget. Never start GPIO clocks after the absolute deadline.
    const esp_err_t error = nowUs() < deadline ? recoverGpioBus(deadline) : ESP_ERR_TIMEOUT;
    return {error, toMs(nowUs() - start)};
  }

 private:
  struct Failure { const char *operation = "", *cause = ""; int32_t espError = 0; };

  static constexpr uint32_t GpioHalfPeriodUs = 5;
  static constexpr uint32_t SclStretchLimitUs = 5000;

  bool waitForSclHigh(uint64_t deadline) const {
    const uint64_t localDeadline = std::min(deadline, nowUs() + SclStretchLimitUs);
    while (nowUs() < localDeadline) {
      if (gpio_get_level(scl)) return true;
      esp_rom_delay_us(GpioHalfPeriodUs);
    }
    return gpio_get_level(scl) != 0 && nowUs() < deadline;
  }

  esp_err_t recoverGpioBus(uint64_t deadline) const {
    // Preload released levels before enabling open-drain output. Never drive
    // either bus line high, and touch no GPIO other than SDA/SCL.
    esp_err_t error = gpio_set_level(sda, 1);
    if (error == ESP_OK) error = gpio_set_level(scl, 1);
    if (error == ESP_OK) error = gpio_set_direction(sda, GPIO_MODE_INPUT_OUTPUT_OD);
    if (error == ESP_OK) error = gpio_set_direction(scl, GPIO_MODE_INPUT_OUTPUT_OD);
    if (error == ESP_OK) error = gpio_set_pull_mode(sda, GPIO_PULLUP_ONLY);
    if (error == ESP_OK) error = gpio_set_pull_mode(scl, GPIO_PULLUP_ONLY);
    if (error != ESP_OK) {
      gpio_set_level(sda, 1);
      gpio_set_level(scl, 1);
      return error;
    }

    auto releaseLines = [this]() {
      gpio_set_level(sda, 1);
      gpio_set_level(scl, 1);
    };
    if (nowUs() >= deadline) {
      releaseLines();
      return ESP_ERR_TIMEOUT;
    }

    Lines state = lines();
    if (!state.sda) {
      bool sdaReleased = false;
      for (unsigned pulse = 0; pulse < 9 && nowUs() < deadline; ++pulse) {
        const uint64_t pulsesRemaining = 9 - pulse;
        const uint64_t worstCaseRemaining =
            pulsesRemaining * (SclStretchLimitUs + 2 * GpioHalfPeriodUs) +
            SclStretchLimitUs + 3 * GpioHalfPeriodUs;
        if (!fits(nowUs(), deadline, worstCaseRemaining)) {
          releaseLines();
          return ESP_ERR_TIMEOUT;
        }
        gpio_set_level(scl, 0);
        gpio_set_level(sda, 1);
        esp_rom_delay_us(GpioHalfPeriodUs);
        if (nowUs() >= deadline) {
          releaseLines();
          return ESP_ERR_TIMEOUT;
        }
        gpio_set_level(scl, 1);
        if (!waitForSclHigh(deadline)) {
          releaseLines();
          return ESP_ERR_TIMEOUT;
        }
        esp_rom_delay_us(GpioHalfPeriodUs);
        if (nowUs() >= deadline) {
          releaseLines();
          return ESP_ERR_TIMEOUT;
        }
        state = lines();
        if (state.sda) {
          sdaReleased = true;
          break;
        }
      }
      if (!sdaReleased) {
        releaseLines();
        return nowUs() >= deadline ? ESP_ERR_TIMEOUT : ESP_ERR_INVALID_STATE;
      }
    } else if (!state.scl && !waitForSclHigh(deadline)) {
      releaseLines();
      return ESP_ERR_TIMEOUT;
    }

    // STOP: hold both low while SCL is low, release SCL and wait for the
    // actual high level, then release SDA. This also covers an all-high bus
    // without sending unnecessary recovery clocks.
    if (!fits(nowUs(), deadline, SclStretchLimitUs + 3 * GpioHalfPeriodUs)) {
      releaseLines();
      return ESP_ERR_TIMEOUT;
    }
    gpio_set_level(scl, 0);
    gpio_set_level(sda, 0);
    esp_rom_delay_us(GpioHalfPeriodUs);
    if (nowUs() >= deadline) {
      releaseLines();
      return ESP_ERR_TIMEOUT;
    }
    gpio_set_level(scl, 1);
    if (!waitForSclHigh(deadline)) {
      releaseLines();
      return ESP_ERR_TIMEOUT;
    }
    esp_rom_delay_us(GpioHalfPeriodUs);
    if (nowUs() >= deadline) {
      releaseLines();
      return ESP_ERR_TIMEOUT;
    }
    gpio_set_level(sda, 1);
    esp_rom_delay_us(GpioHalfPeriodUs);
    state = lines();
    releaseLines();
    if (nowUs() >= deadline) return ESP_ERR_TIMEOUT;
    return state.sda && state.scl ? ESP_OK : ESP_ERR_INVALID_STATE;
  }

  bool fail(const char *operation, const char *cause, int32_t espError = 0) const {
    failure_ = {operation, cause, espError};
    return false;
  }

  bool wait(uint32_t ms, uint64_t deadline, const char *operation) const {
    const auto now = nowUs();
    const uint64_t duration = uint64_t(ms) * 1000;
    if (!fits(now, deadline, duration)) return fail(operation, "deadline", ESP_ERR_TIMEOUT);
    waitUntil(now + duration);
    return nowUs() < deadline || fail(operation, "deadline", ESP_ERR_TIMEOUT);
  }

  bool waitBusy(uint64_t deadline) const {
    const auto now = nowUs();
    constexpr uint64_t PollUs = 10000;
    if (!fits(now, deadline, PollUs + TransferUs))
      return fail("calibration_busy_wait", "busy_timeout", ESP_ERR_TIMEOUT);
    waitUntil(now + PollUs);
    return nowUs() < deadline || fail("calibration_busy_wait", "busy_timeout", ESP_ERR_TIMEOUT);
  }

  bool write(const uint8_t *data, size_t size, uint64_t deadline, const char *operation) const {
    if (!fits(nowUs(), deadline, TransferUs)) return fail(operation, "deadline", ESP_ERR_TIMEOUT);
    const esp_err_t error = i2c_master_transmit(device, data, size, TransferTimeoutMs);
    if (error != ESP_OK) return fail(operation, "i2c", error);
    return nowUs() < deadline || fail(operation, "deadline", ESP_ERR_TIMEOUT);
  }

  bool receive(uint8_t *data, size_t size, uint64_t deadline, const char *operation) const {
    if (!fits(nowUs(), deadline, TransferUs)) return fail(operation, "deadline", ESP_ERR_TIMEOUT);
    const esp_err_t error = i2c_master_receive(device, data, size, TransferTimeoutMs);
    if (error != ESP_OK) return fail(operation, "i2c", error);
    return nowUs() < deadline || fail(operation, "deadline", ESP_ERR_TIMEOUT);
  }

  const gpio_num_t sda, scl;
  i2c_master_bus_handle_t bus = nullptr;
  i2c_master_dev_handle_t device = nullptr;
  bool poweredUp = false;
  mutable Failure failure_;
  mutable int16_t lastStatusByte_ = -1;
  mutable bool lastFrameReceived_ = false;
};

void captureErrorLines(SensorSnapshot &state, Lines lines) {
  state.lastSdaHigh = lines.sda;
  state.lastSclHigh = lines.scl;
  if (!state.diagnostics.haveError) {
    state.firstSdaHigh = lines.sda;
    state.firstSclHigh = lines.scl;
  }
}

bool attempt(Aht20 &sensor, SensorSnapshot &state, uint64_t deadline) {
  // A previously captured frame remains in RAM with its original slot ID,
  // but a new attempt makes it stale until a complete 7-byte receive arrives.
  state.rawFrameFresh = false;
  if (!state.ready) {
    const auto start = nowUs();
    state.ready = sensor.initialize(deadline);
    const auto end = nowUs();
    state.probe = -1;
    if (!state.ready) {
      captureErrorLines(state, sensor.lines());
      // Do not probe after a failed transfer. The pinned IDF C3 driver can
      // retain receive state, while probe installs a shorter command array
      // without clearing it; its ISR can then write through an invalid pointer.
      // Keep the probe result unknown and retain the original failure/lines.
    }
    state.lastStatusByte = sensor.lastStatusByte();
    state.diagnostics.recordInit(state.ready, state.ready ? 0 : InitFailed,
                                  toMs(end - start), toMs(nowUs()), sensor.errorOperation(),
                                  sensor.errorCause(), sensor.errorCode());
    if (!state.ready) {
      const auto released = sensor.release();
      state.lastBusResetErr = released.error;
      state.lastBusResetMs = released.durationMs;
      return false;
    }
  }

  const auto start = nowUs();
  float temperature = NAN, humidity = NAN;
  uint8_t status = sensor.read(temperature, humidity, deadline, state.rawFrame);
  const auto end = nowUs();
  if (sensor.lastFrameReceived()) {
    state.rawFrameFresh = true;
    state.rawFrameSlotId = state.slotId + 1;
  }
  state.lastStatusByte = sensor.lastStatusByte();
  const bool late = status == 0 && end >= deadline;
  if (late) status = 3;
  if (status == 0 && (!std::isfinite(temperature) || !std::isfinite(humidity) ||
      temperature < -40 || temperature > 85 || humidity < 0 || humidity > 100)) {
    status = InvalidSample;
    // Numeric range failure is local validation, not an I2C transport error.
  }
  const bool good = (status == 0);
  const Lines errorLines = good ? Lines{} : sensor.lines();
  const bool crcOnly = status == 4 && sensor.lastFrameReceived() &&
      std::strcmp(sensor.errorCause(), "crc_error") == 0 && sensor.errorCode() == ESP_OK &&
      errorLines.sda && errorLines.scl;
  if (!good) captureErrorLines(state, errorLines);
  state.diagnostics.recordRead(good, status, toMs(end - start), toMs(end),
                               good ? "" : late ? "read_complete" : status == InvalidSample ? "sample_range" : sensor.errorOperation(),
                               good ? "" : late ? "deadline" : status == InvalidSample ? "invalid_sample" : sensor.errorCause(),
                               good || status == InvalidSample ? 0 : late ? ESP_ERR_TIMEOUT : sensor.errorCode());
  // A complete CRC-bad frame is a data-integrity failure, not an I2C
  // transport failure. Keep the initialized sensor and request a new sample
  // directly; only do this when both bus lines are idle after the receive.
  state.ready = good || crcOnly;
  if (!good) {
    if (!crcOnly) {
      const auto released = sensor.release();
      state.lastBusResetErr = released.error;
      state.lastBusResetMs = released.durationMs;
    }
    return false;
  }
  state.sampleAt = toMs(end);
  state.temperature = temperature;
  state.humidity = humidity;
  state.sampled = true;
  return true;
}

void accountMisses(SensorSnapshot &state, uint64_t misses, uint64_t observedAt) {
  state.okay = false;
  state.temperature = state.humidity = NAN;
  state.rawFrameFresh = false;
  state.missedSlots += misses;
  state.slotId += misses;
  state.completedUs = observedAt;
  publish(state);
}

}  // namespace

SensorSnapshot snapshot() {
  portENTER_CRITICAL(&snapshotMux);
  const auto state = published;
  portEXIT_CRITICAL(&snapshotMux);
  return state;
}

void worker(void *argument) {
  const auto &pins = *static_cast<const Pins *>(argument);
  // Keep driver fault reporting off the shared serial console. The worker
  // exposes the failure, duration, probe and line levels in its RAM snapshot.
  esp_log_level_set("i2c.master", ESP_LOG_NONE);
  uint64_t due = nowUs();
  Aht20 sensor(pins);
  SensorSnapshot state;

  for (;;) {
    waitUntil(due);
    auto started = nowUs();

    // Account for elapsed slots in one step, then consider the current one.
    const auto skipped = (started - due) / SlotUs;
    if (skipped) {
      accountMisses(state, skipped, started);
      due += skipped * SlotUs;
      started = nowUs();
    }
    const auto next = due + SlotUs;
    if (!fits(started, next, AttemptUs)) {
      accountMisses(state, 1, started);
      due = next;
      continue;
    }

    state.okay = attempt(sensor, state, started + AttemptUs - ReleaseUs);
    if (!state.okay) {
      const auto retry = nowUs();
      if (fits(retry, next, AttemptUs)) {
        state.okay = attempt(sensor, state, retry + AttemptUs - ReleaseUs);
      }
    }

    if (state.okay) {
      ++state.validSlots;
    } else {
      state.temperature = state.humidity = NAN;
      ++state.failedSlots;
    }
    const auto lines = sensor.lines();
    state.sdaHigh = lines.sda;
    state.sclHigh = lines.scl;
    ++state.slotId;
    state.completedUs = nowUs();
    publish(state);
    if (pins.onSlot) pins.onSlot(state);
    due = next;
  }
}

}  // namespace aqua::sampling
