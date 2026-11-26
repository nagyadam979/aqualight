#pragma once
// Compact status carried in the BLE scan response, readable without any
// connection. The scan response (31 B) holds the device name AD structure plus
// one manufacturer-specific AD structure, so the name may be at most 13
// characters and the payload exactly 12 bytes. Little-endian, format 1:
//   0      format (1)
//   1      flags: b0 clock valid, b1 sensor ok, b2 PWM ok, b3 storage ok,
//          b4-5 mode (0 off, 1 manual, 2 auto)
//   2-3    uptime seconds, uint16, wraps every 65536 s
//   4-5    temperature, int16, 0.01 °C; 0x8000 = no valid reading
//   6-7    relative humidity, uint16, 0.01 %; 0xFFFF = no valid reading
//   8      warm output %, 0-100
//   9      cool output %, 0-100 (0 on the single-channel board)
//   10     seconds since the last sensor sample, 0-254; 255 = never sampled
//   11     chip (die) temperature of the ESP32-C3, whole °C + 40 (-40..214);
//          255 = unavailable. Not ambient: it runs warmer than the air.
// Company ID 0xFFFF is the Bluetooth SIG value reserved for private/test use.
#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>

namespace blebroadcast {
constexpr uint16_t COMPANY_ID = 0xFFFF;
constexpr uint8_t FORMAT = 1;
constexpr size_t PAYLOAD_SIZE = 12, MANUFACTURER_SIZE = 2 + PAYLOAD_SIZE;
constexpr size_t SCAN_RESPONSE_LIMIT = 31;
// AD structure = length byte + type byte + data.
constexpr size_t MANUFACTURER_AD_SIZE = 2 + MANUFACTURER_SIZE;
constexpr size_t MAX_NAME_LENGTH = SCAN_RESPONSE_LIMIT - MANUFACTURER_AD_SIZE - 2;
static_assert(MAX_NAME_LENGTH == 13, "scan response budget changed");
constexpr uint8_t CLOCK_VALID = 1, SENSOR_OK = 2, PWM_OK = 4, STORAGE_OK = 8;
constexpr int16_t NO_TEMPERATURE = INT16_MIN;
constexpr uint16_t NO_HUMIDITY = 0xFFFF;
constexpr uint8_t NO_SAMPLE_AGE = 255, NO_CHIP_TEMPERATURE = 255;
constexpr int CHIP_TEMPERATURE_OFFSET = 40;

struct Snapshot {
  bool clockValid = false, sensorOk = false, pwmOk = false, storageOk = false;
  uint8_t mode = 0;  // 0 off, 1 manual, 2 auto
  uint32_t uptimeSeconds = 0;
  float temperature = 0, humidity = 0;  // Used only when sensorOk.
  float warm = 0, cool = 0;             // Output percent.
  bool sampled = false;
  uint32_t sampleAgeSeconds = 0;
  float chipTemperature = NAN;  // °C; non-finite when unavailable.
};

inline uint8_t percent(float value) {
  if (!std::isfinite(value)) return 0;
  return static_cast<uint8_t>(std::lround(std::min(100.0f, std::max(0.0f, value))));
}
inline void put16(uint8_t* p, uint16_t v) { p[0] = uint8_t(v); p[1] = uint8_t(v >> 8); }

// Writes MANUFACTURER_SIZE bytes: company ID then the payload.
inline void encode(const Snapshot& s, uint8_t out[MANUFACTURER_SIZE]) {
  put16(out, COMPANY_ID);
  uint8_t* p = out + 2;
  p[0] = FORMAT;
  p[1] = uint8_t((s.clockValid ? CLOCK_VALID : 0) | (s.sensorOk ? SENSOR_OK : 0) |
                 (s.pwmOk ? PWM_OK : 0) | (s.storageOk ? STORAGE_OK : 0) | (std::min<uint8_t>(s.mode, 3) << 4));
  put16(p + 2, uint16_t(s.uptimeSeconds));
  int16_t temperature = NO_TEMPERATURE;
  uint16_t humidity = NO_HUMIDITY;
  if (s.sensorOk && std::isfinite(s.temperature) && std::isfinite(s.humidity)) {
    temperature = int16_t(std::lround(std::min(327.67f, std::max(-327.67f, s.temperature)) * 100.0f));
    humidity = uint16_t(std::lround(std::min(100.0f, std::max(0.0f, s.humidity)) * 100.0f));
  }
  put16(p + 4, uint16_t(temperature));
  put16(p + 6, humidity);
  p[8] = percent(s.warm);
  p[9] = percent(s.cool);
  p[10] = s.sampled ? uint8_t(std::min<uint32_t>(s.sampleAgeSeconds, 254)) : NO_SAMPLE_AGE;
  p[11] = std::isfinite(s.chipTemperature)
      ? uint8_t(std::max<long>(0, std::min<long>(254, std::lround(s.chipTemperature) + CHIP_TEMPERATURE_OFFSET)))
      : NO_CHIP_TEMPERATURE;
}
}  // namespace blebroadcast
