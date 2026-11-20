#!/usr/bin/env python3
"""Round-trip production state JSON through the host ESP-NOW protocol.

Snapshots and Arduino I/O are supplied by the host fixture. This exercises the
real serializers and framing, including fragmentation and byte-for-byte
reassembly, without sending over the radio.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
main = (SRC / "main.cpp").read_text()
cloud = (SRC / "cloud_update.cpp").read_text()
maintenance = (SRC / "maintenance.cpp").read_text()
board = (SRC / "board_link.cpp").read_text()


def region(source, begin, end):
    start = source.index(begin)
    return source[start:source.index(end, start)]


FIXTURE = r'''
#include <atomic>
#include <cassert>
#include <cstdio>
#include <ctime>
#include <string>
#include <type_traits>
#include "board_link.h"
#include "local_sampling.h"
#include "ota_contract.h"
#include "schedule.h"
#include "wifi_recovery.h"

// Model the Arduino String operations used by the serializers.
class String : public std::string {
 public:
  using std::string::string;
  using std::string::operator+=;
  bool reserve(size_t bytes) { std::string::reserve(bytes); return true; }
  template <class Int, std::enable_if_t<std::is_integral_v<Int>, int> = 0>
  String(Int value) { std::string::operator+=(std::to_string(value)); }
  String(float value, int digits) {
    char buf[48]; std::snprintf(buf, sizeof(buf), "%.*f", digits, value);
    std::string::operator+=(buf);
  }
  template <class Int, std::enable_if_t<std::is_integral_v<Int> && !std::is_same_v<Int, char>, int> = 0>
  String& operator+=(Int value) { std::string::operator+=(std::to_string(value)); return *this; }
};

#define portENTER_CRITICAL(mux) ((void)0)
#define portEXIT_CRITICAL(mux) ((void)0)
enum {
  ESP_RST_POWERON, ESP_RST_EXT, ESP_RST_SW, ESP_RST_PANIC, ESP_RST_INT_WDT,
  ESP_RST_TASK_WDT, ESP_RST_WDT, ESP_RST_DEEPSLEEP, ESP_RST_BROWNOUT,
  ESP_RST_SDIO, ESP_RST_USB, ESP_RST_JTAG
};
bool loaded = false;
int esp_reset_reason() { return loaded ? ESP_RST_INT_WDT : ESP_RST_POWERON; }
constexpr int MALLOC_CAP_8BIT = 1;
uint32_t heap_caps_get_largest_free_block(int) { return 50000; }
struct {
  uint32_t getFreeHeap() { return 85000; }
  uint32_t getMinFreeHeap() { return 75000; }
} ESP;
int64_t esp_timer_get_time() { return 3500000000000; }
uint32_t millis() { return loaded ? 3500000000 : 5; }

constexpr bool MASTER = LED_CHANNELS == 2;
constexpr int WARM_PIN = MASTER ? 0 : 4;
constexpr int COOL_PIN = MASTER ? 4 : -1;
constexpr int WL_CONNECTED = 1;
struct IP {
  String address;
  String toString() const { return address; }
};
struct {
  int status() { return loaded && MASTER ? WL_CONNECTED : 0; }
  IP localIP() { return {"192.168.100.250"}; }
  IP softAPIP() { return {"192.168.4.1"}; }
  int RSSI() { return -102; }
  int channel() { return 11; }
} WiFi;
String apSsid = "AquaLight-1234AB";
bool apActive = false, masterNetworkConnected = false;
bool staAttemptActive = false, wifiPending = false;
bool pwmOk = true, storageOk = true, settingsDirty = false;
uint32_t lastWifiAttempt = 0, staRetryDelay = 0, configRevision = 0, lastStatePublished = 0;
uint8_t radioChannel = 11;
uint32_t peerStateErrors = 0;
std::atomic<int> lastStaReason{-1}, lastStaRssi{0};
aqua::WifiRecovery wifiRecovery;
aqua::Settings settings = aqua::defaults();
aqua::Levels outputSnapshot() { return loaded ? aqua::Levels{100, MASTER ? 100.f : 0.f} : aqua::Levels{}; }
enum class TimeSource : uint8_t { None, Browser, Ntp, Rtc, Mesh, Ble };
std::atomic<TimeSource> timeSource{TimeSource::None};
bool readClock(time_t &epoch, tm &local) {
  if (!loaded) return false;
  epoch = 4102444799;
  local = *std::gmtime(&epoch);
  return true;
}
uint64_t controlTicks = 0, lastControlUs = 0, maxControlGapUs = 0, maxControlLatenessUs = 0;
uint64_t uptimeMs = 0;
aqua::TimingDiagnostics loopDiagnostics, httpDiagnostics;
std::atomic<uint32_t> droppedHistoryWindows{0};
namespace aqua::sampling {
SensorSnapshot sample;
SensorSnapshot snapshot() { return sample; }
}
namespace boardlink {
Protocol protocol;
bool initialized = true, ready = true;
bool available() { return ready; }
bool online(uint32_t now) { return protocol.online(now); }
uint32_t ageMs(uint32_t now) { return protocol.ageMs(now); }
Counters counters() { return protocol.counters(); }
}
namespace ledota {
bool configured = MASTER;
}
namespace maintenance {
bool otaReady = true, telnetReady = true, localInProgress = false, ownsOtaLock = false, pendingReboot = false;
}
'''

TEST = r'''
void loadState() {
  loaded = true;
  timeSource = MASTER ? TimeSource::Ntp : TimeSource::Mesh;
  settings.mode = aqua::Mode::Manual;
  settings.manualWarm = 100;
  settings.manualCool = 100;
  // Use four-digit minutes and three-digit duty percentages on every point.
  settings.warm.count = aqua::MAX_POINTS;
  for (size_t i = 0; i < aqua::MAX_POINTS; ++i)
    settings.warm.points[i] = {static_cast<uint16_t>(1440 - aqua::MAX_POINTS + i), 100};
  settings.cool = settings.warm;
  assert(aqua::valid(settings));

  auto &sample = aqua::sampling::sample;
  sample.sampled = true;
  sample.temperature = -40.f;
  sample.humidity = 100.f;
  sample.sampleAt = millis() - 5000;
  sample.okay = false;
  sample.probe = 1;
  sample.diagnostics.recordInit(false, 253, 2000, 1, "calibration_check", "uncalibrated", 0);
  sample.diagnostics.recordRead(false, 254, 2000, millis(), "calibration_busy_wait", "busy_timeout", INT32_MIN);
  constexpr uint32_t slots = 700000;
  sample.validSlots = slots - 40000;
  sample.failedSlots = 30000;
  sample.missedSlots = 10000;
  sample.diagnostics.initAttempts = 60000;
  sample.diagnostics.initFailures = 30000;
  sample.diagnostics.readAttempts = sample.validSlots + sample.failedSlots;
  sample.diagnostics.readFailures = 30000;
  sample.diagnostics.consecutiveFailures = 10;
  controlTicks = 35000000;
  lastControlUs = esp_timer_get_time() - 2000;
  maxControlGapUs = 1000000;
  maxControlLatenessUs = 900000;
  uptimeMs = millis();
  loopDiagnostics = {20, 8000, 5000};
  httpDiagnostics = {150, 6000, 1000};
  droppedHistoryWindows = 10000;
  configRevision = 12345678;
  if (MASTER) {
    // The Wi-Fi route permits any non-NUL SSID up to 32 bytes. Each byte
    // here is escaped to six bytes by production jsonString().
    std::memset(wifi.ssid, 1, sizeof(wifi.ssid) - 1);
    const std::string releaseId(64, 'a'), version(64, '9');
    assert(ledota::validIdentifier(releaseId));
    assert(ledota::validIdentifier(version, true));
    std::strcpy(ledota::state.releaseId, releaseId.c_str());
    std::strcpy(ledota::state.availableVersion, version.c_str());
    ledota::state.lastCheck = 4102444799;
    ledota::setState("error", "OTA versions must use numeric MAJOR.MINOR.PATCH");
  } else {
    apActive = masterNetworkConnected = true;
    ledota::setState("local_only");
  }
}

void roundTrip() {
  boardlink::Protocol peer;
  const uint32_t now = millis();
  assert(peer.begin(2, MASTER ? 1 : 2, !MASTER, now));
  boardlink::protocol = boardlink::Protocol();
  assert(boardlink::protocol.begin(1, LED_CHANNELS, MASTER, now));
  const String expected = buildState();
  assert(expected.length() <= boardlink::STATE_LIMIT);
  publishLocalState();
  assert(peerStateErrors == 0 && lastStatePublished == now);
  for (uint32_t elapsed = 0; elapsed < boardlink::ASSEMBLY_TIMEOUT_MS; elapsed += boardlink::FRAME_GAP_MS) {
    boardlink::Frame frame;
    if (boardlink::protocol.prepareFrame(now + elapsed, frame)) {
      peer.receive(frame.data, frame.length, now + elapsed);
      boardlink::protocol.sent(true);
    }
  }
  char received[boardlink::STATE_LIMIT + 1];
  size_t length = 0;
  assert(peer.receiveState(received, sizeof(received), &length));
  assert(length == expected.length() && expected == received);
  assert(peer.counters().rxStates == 1 && peer.counters().rxInvalid == 0);
  std::puts(received);
}

int main() {
  roundTrip();
  loadState();
  roundTrip();
}
'''


def main_test():
    ini = (ROOT / "platformio.ini").read_text()
    version = re.search(r'LED_CONTROL_VERSION=\\"([^"\\]+)\\"', ini).group(1)
    production = (
        'namespace ledota {\n' + region(cloud, "struct State {", "\nstd::atomic<bool> queued")
        + region(cloud, "void setState(", "\ncJSON *strictJson(")
        + region(cloud, "String stateJson()", "}  // namespace ledota") + '}\n'
        + 'namespace maintenance {\n'
        + region(maintenance, "String stateJson()", "\nbool rebootRequested()") + '}\n'
        + 'namespace boardlink {\n'
        + region(board, "bool publishState(", "\nuint32_t queueCommand(") + '}\n'
        + region(main, "struct WifiCredentials", "\nvoid stopPwm()")
        + region(main, "String jsonString(", "\nvoid sendJson(")
        + region(main, "void appendCurveJson(", "\nvoid sendState()")
        + region(main, "void publishLocalState()", "\nvoid handleMutation(")
    )
    with tempfile.TemporaryDirectory(prefix="aqualight-state-") as directory:
        binary = Path(directory) / "check"
        for profile, channels in (("aqualight", 2), ("aqualight1ch", 1)):
            subprocess.run([
                os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                f"-DLED_CHANNELS={channels}", "-DLED_BLE_ONLY=0", f"-DAQUA_SENSOR_HISTORY={int(channels == 2)}",
                f'-DLED_CONTROL_VERSION="{version}"', "-I", str(SRC), "-x", "c++", "-", "-o", str(binary),
            ], input=FIXTURE + production + TEST, text=True, check=True)
            default, loaded = subprocess.check_output([str(binary)]).splitlines()
            parsed_default, parsed_loaded = map(json.loads, (default, loaded))
            for parsed in (parsed_default, parsed_loaded):
                assert parsed["channels"] == channels
                assert parsed["mesh"]["role"] == ("master" if channels == 2 else "slave")
                assert ("history" in parsed["diagnostics"]) == (channels == 2)
            assert parsed_default["mode"] == "off"
            for curve in parsed_loaded["schedule"].values():
                assert len(curve) == 16 and curve[-1] == {"minute": 1439, "level": 100}
            assert parsed_loaded["configRevision"] == 12345678
            assert parsed_loaded["diagnostics"]["sensor"]["firstErrorText"] == "init_failed"
            assert parsed_loaded["diagnostics"]["sensor"]["lastErrorText"] == "invalid_sample"
            assert parsed_loaded["diagnostics"]["sensor"]["lastOp"] == "calibration_busy_wait"
            assert parsed_loaded["diagnostics"]["sensor"]["lastCause"] == "busy_timeout"
            assert parsed_loaded["diagnostics"]["sensor"]["lastEspErr"] == -2147483648
            assert parsed_loaded["network"]["ssid"] == ("\x01" * 32 if channels == 2 else "")
            assert parsed_loaded["update"]["state"] == ("error" if channels == 2 else "local_only")
            print(f"PASS {profile}: ESP-NOW state round-trip, {len(default)} B default / {len(loaded)} B loaded")


if __name__ == "__main__":
    main_test()
