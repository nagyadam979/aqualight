#!/usr/bin/env python3
"""Exercise the production AHT20 serial trace gate with a bounded Serial double."""
from pathlib import Path
import os
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
MAIN = (ROOT / "src/main.cpp").read_text()
START = MAIN.index("void traceSensorFailure(uint32_t now) {")
END = MAIN.index("\n#endif", START)
TRACE = MAIN[START:END]

CHECKS = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include "local_sampling.h"

struct FakeSerial {
  bool connected = false;
  int writable = 512;
  unsigned writes = 0;
  std::string output;
  explicit operator bool() const { return connected; }
  int availableForWrite() const { return writable; }
  size_t write(const uint8_t *data, size_t length) {
    ++writes;
    output.append(reinterpret_cast<const char *>(data), length);
    return length;
  }
} Serial;

namespace aqua::sampling {
SensorSnapshot current;
SensorSnapshot snapshot() { return current; }
}

'''
TEST = r'''
int main() {
  using aqua::sampling::current;
  current.failedSlots = 1;
  current.slotId = 11;
  current.okay = false;
  current.diagnostics.lastErrorOp = "calibration_busy_wait";
  current.diagnostics.lastErrorEspErr = 0x107;
  current.lastStatusByte = 0x98;
  current.lastBusResetErr = 259;
  current.lastBusResetMs = 12;

  // Offline and a full TX buffer never write; the same failed slot is not retried.
  traceSensorFailure(100);
  assert(Serial.writes == 0);
  Serial.connected = true;
  traceSensorFailure(101);
  assert(Serial.writes == 0);
  current.failedSlots = 2;
  Serial.writable = 1;
  traceSensorFailure(102);
  assert(Serial.writes == 0);
  Serial.writable = 512;
  traceSensorFailure(103);
  assert(Serial.writes == 0);

  // One new failed slot emits one bounded line with the latest snapshot details.
  current.failedSlots = 3;
  current.slotId = 13;
  traceSensorFailure(104);
  assert(Serial.writes == 1);
  assert(Serial.output.find("[AHT20] ms=104 slot=13") != std::string::npos);
  assert(Serial.output.find("op=calibration_busy_wait err=263 st=0x98 reset=259/12ms") != std::string::npos);
  traceSensorFailure(105);
  assert(Serial.writes == 1);

  current.failedSlots = 4;
  current.slotId = 14;
  current.lastBusResetErr = INT32_MIN;
  traceSensorFailure(106);
  assert(Serial.writes == 2 && Serial.output.find("reset=none") != std::string::npos);

  // A newer good sample suppresses a delayed trace for an earlier failure.
  current.failedSlots = 5;
  current.okay = true;
  current.slotId = 15;
  traceSensorFailure(107);
  assert(Serial.writes == 2);
  // CRC evidence is emitted only for a complete frame from the current attempt/slot.
  current.okay = false;
  current.failedSlots = 6;
  current.slotId = 16;
  current.diagnostics.lastErrorCause = "crc_error";
  current.rawFrameFresh = true;
  current.rawFrameSlotId = 16;
  const uint8_t frame[7] = {0x1c, 0x70, 0x00, 0x06, 0x00, 0x00, 0x42};
  std::memcpy(current.rawFrame, frame, sizeof(frame));
  Serial.output.clear();
  traceSensorFailure(108);
  assert(Serial.writes == 3 && Serial.output.find(" raw=1C700006000042") != std::string::npos);
  current.failedSlots = 7;
  current.slotId = 17;
  Serial.output.clear();
  traceSensorFailure(109);
  assert(Serial.writes == 4 && Serial.output.find(" raw=") == std::string::npos);
  current.failedSlots = 8;
  current.rawFrameSlotId = 17;
  current.rawFrameFresh = false;
  Serial.output.clear();
  traceSensorFailure(110);
  assert(Serial.writes == 5 && Serial.output.find(" raw=") == std::string::npos);
  std::puts("PASS AHT20 trace: offline/full-buffer guard, no duplicate, one line for a fresh failed slot, suppress stale good sample");
}
'''

with tempfile.TemporaryDirectory(prefix="aqualight-sensor-trace-") as directory:
    temp = Path(directory)
    cpp, binary = temp / "trace.cpp", temp / "trace"
    cpp.write_text(CHECKS + TRACE + TEST)
    subprocess.run([
        os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
        "-fsanitize=address,undefined", "-fno-omit-frame-pointer", "-I", str(ROOT / "src"),
        str(cpp), "-o", str(binary),
    ], check=True)
    subprocess.run([str(binary)], check=True)
