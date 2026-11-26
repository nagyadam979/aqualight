#!/usr/bin/env python3
"""BLE status broadcast: byte layout, limits and agreement with the Mac logger.

The C++ encoder is compiled from src/ble_broadcast.h; the Swift decoder from
tools/ble_log.swift (skipped with a notice if swiftc is unavailable). No radio.
"""
from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent

CASES = [
    # name, field assignments, expected decode
    ("typical",
     "s.clockValid=true;s.sensorOk=true;s.pwmOk=true;s.storageOk=true;s.mode=2;s.uptimeSeconds=3700;"
     "s.temperature=25.64f;s.humidity=34.3f;s.warm=50.4f;s.cool=39.6f;s.sampled=true;s.sampleAgeSeconds=2;s.chipTemperature=41.4f;",
     {"clockValid": True, "sensorOk": True, "pwmOk": True, "storageOk": True, "mode": "auto", "uptimeSec": 3700,
      "temperature": 25.64, "humidity": 34.3, "warm": 50, "cool": 40, "sensorAgeSec": 2, "chipTemperature": 41, "format": 1}),
    ("no sensor, nothing known",
     "s.mode=0;s.temperature=99;s.humidity=99;s.warm=0;s.cool=0;",
     {"clockValid": False, "sensorOk": False, "pwmOk": False, "storageOk": False, "mode": "off", "uptimeSec": 0,
      "temperature": None, "humidity": None, "warm": 0, "cool": 0, "sensorAgeSec": None, "chipTemperature": None, "format": 1}),
    ("negative temperature, manual, clamps",
     "s.sensorOk=true;s.mode=1;s.uptimeSeconds=70000;s.temperature=-12.345f;s.humidity=120;s.warm=250;s.cool=-3;"
     "s.sampled=true;s.sampleAgeSeconds=9999;s.chipTemperature=300;",
     {"clockValid": False, "sensorOk": True, "pwmOk": False, "storageOk": False, "mode": "manual", "uptimeSec": 70000 % 65536,
      "temperature": -12.35, "humidity": 100.0, "warm": 100, "cool": 0, "sensorAgeSec": 254, "chipTemperature": 214, "format": 1}),
    ("non-finite readings are not published",
     "s.sensorOk=true;s.mode=7;s.temperature=NAN;s.humidity=INFINITY;s.warm=NAN;s.sampled=true;",
     {"clockValid": False, "sensorOk": True, "pwmOk": False, "storageOk": False, "mode": "unknown", "uptimeSec": 0,
      "temperature": None, "humidity": None, "warm": 0, "cool": 0, "sensorAgeSec": 0, "chipTemperature": None, "format": 1}),
    ("chip temperature clamps low",
     "s.chipTemperature=-50;",
     {"clockValid": False, "sensorOk": False, "pwmOk": False, "storageOk": False, "mode": "off", "uptimeSec": 0,
      "temperature": None, "humidity": None, "warm": 0, "cool": 0, "sensorAgeSec": None, "chipTemperature": -40, "format": 1}),
]

PROGRAM = r'''
#include "ble_broadcast.h"
#include <cmath>
#include <cstdio>
using namespace blebroadcast;
static void emit(const Snapshot& s) {
  uint8_t out[MANUFACTURER_SIZE]; encode(s, out);
  for (size_t i = 0; i < sizeof(out); ++i) std::printf("%02x", out[i]);
  std::printf("\n");
}
int main() {
  static_assert(PAYLOAD_SIZE == 12 && MANUFACTURER_SIZE == 14);
  // Name AD + manufacturer AD must fit the 31-byte scan response.
  static_assert(2 + MAX_NAME_LENGTH + MANUFACTURER_AD_SIZE == SCAN_RESPONSE_LIMIT);
'''
for index, (_, code, _) in enumerate(CASES):
    PROGRAM += f"  {{ Snapshot s; {code} emit(s); }}\n"
PROGRAM += "}\n"


def main():
    with tempfile.TemporaryDirectory(prefix="aqualight-broadcast-") as directory:
        temp = Path(directory)
        (temp / "case.cpp").write_text(PROGRAM)
        subprocess.run([os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=address,undefined", "-I", str(ROOT / "src"), str(temp / "case.cpp"),
                        "-o", str(temp / "case")], check=True)
        packets = subprocess.check_output([str(temp / "case")], text=True).split()
        assert len(packets) == len(CASES)
        # Fixed layout checked byte by byte for the first case.
        assert packets[0] == "ffff01" "2f" "740e" "040a" "660d" "32" "28" "02" "51", packets[0]
        for packet in packets:
            assert len(packet) == 28 and packet.startswith("ffff01")
        assert packets[1][6:8] == "00" and packets[1][12:16] == "0080" and packets[1][16:20] == "ffff" and packets[1][24:28] == "ffff"

        swiftc = shutil.which("swiftc")
        if not swiftc:
            print("SKIP Swift decoder: swiftc not available; C++ layout checked only")
        else:
            binary = temp / "ble_log"
            subprocess.run([swiftc, "-O", str(ROOT / "tools/ble_log.swift"), "-o", str(binary)],
                           check=True, capture_output=True)
            for (name, _, expected), packet in zip(CASES, packets):
                decoded = json.loads(subprocess.check_output([str(binary), "--decode", packet], text=True))
                assert decoded == expected, (name, decoded, expected)
            for bad in ("", "zz", packets[0][:-2], "0000" + packets[0][4:], packets[0][:4] + "02" + packets[0][6:],
                        packets[0][:20] + "65" + packets[0][22:]):  # wrong length, company, format, warm=101
                result = subprocess.run([str(binary), "--decode", bad], capture_output=True, text=True)
                assert result.returncode != 0, bad
        print("PASS BLE broadcast: 14-byte manufacturer data layout, clamps/invalid markers, "
              "31-byte scan-response budget" + ("" if not swiftc else ", Swift decoder agrees with the C++ encoder"))


if __name__ == "__main__":
    main()
