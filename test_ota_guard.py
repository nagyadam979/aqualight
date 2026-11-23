#!/usr/bin/env python3
"""OTA rollback validation and flash-lock regressions; no device or network.

Compiles the production ota_guard.cpp functions against doubles. Firmware
arrives only over USB/ArduinoOTA; this does not prove flash writes or the
bootloader's rollback on hardware.
"""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent


def firmware_function(signature):
    text = (ROOT / "src/ota_guard.cpp").read_text()
    start = text.index(signature)
    opening = text.index("{", start)
    depth, end = 1, opening + 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[start:end]


class OtaTests(unittest.TestCase):
    def test_actual_poll_health_deadline_and_rollback(self):
        implementation = firmware_function("void poll(bool applicationHealthy)")
        source = r'''
#include <cassert>
#include <cstdint>
constexpr int ESP_OK=0;
constexpr uint32_t MIN_VALIDATION_MS=10000,HEALTH_STABLE_MS=3000,VALIDATION_DEADLINE_MS=60000;
bool pendingValidation=true,rollbackFailed=false;
uint32_t startedMs=0,healthySince=1,nowMs=10001;
int accepted=0,rolledBack=0,acceptResult=-1;
uint32_t millis(){return nowMs;}
int esp_ota_mark_app_valid_cancel_rollback(){++accepted;return acceptResult;}
int esp_ota_mark_app_invalid_rollback_and_reboot(){++rolledBack;return -1;}
'''
        source += implementation + r'''
int main(){
  // Healthy and stable, but the confirmation call itself fails: still pending.
  poll(true); assert(accepted==1 && rolledBack==0 && pendingValidation);
  // At the deadline an unconfirmed image is rolled back; a failed rollback is final.
  nowMs=60000; poll(true);
  assert(accepted==2 && rolledBack==1 && rollbackFailed);
  nowMs=70000; poll(true); assert(accepted==2 && rolledBack==1);
  // Successful confirmation ends validation; later polls do nothing.
  rollbackFailed=false; pendingValidation=true; nowMs=10001; healthySince=1;
  acceptResult=0; poll(true); assert(!pendingValidation && accepted==3);
  nowMs=200000; poll(false); assert(accepted==3 && rolledBack==1);
  // An unhealthy poll resets the stability timer and the deadline still applies.
  pendingValidation=true; healthySince=1; acceptResult=-1; nowMs=10001;
  poll(false); assert(healthySince==0 && pendingValidation && accepted==3);
  nowMs=60000; poll(false); assert(rolledBack==2);
  // Boot time alone is not enough: stability must be measured from first healthy poll.
  rollbackFailed=false; pendingValidation=true; healthySince=0; startedMs=0; accepted=0; acceptResult=0;
  nowMs=12000; poll(true); assert(accepted==0 && healthySince==12000);
  nowMs=14999; poll(true); assert(accepted==0);
  nowMs=15000; poll(true); assert(accepted==1 && !pendingValidation);
}
'''
        with tempfile.TemporaryDirectory(prefix="led-ota-health-") as folder:
            binary = Path(folder) / "health"
            subprocess.run([os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
                            "-fsanitize=address,undefined", "-x", "c++", "-", "-o", str(binary)],
                           input=source, text=True, check=True)
            subprocess.run([str(binary)], check=True)

    def test_local_ota_cannot_erase_the_rollback_slot_during_validation(self):
        source = r'''
#include <cassert>
#include <cstdint>
bool pendingValidation=true;
void *flashMutex=reinterpret_cast<void *>(1);
int takes=0;
constexpr int pdTRUE=1;
int xSemaphoreTake(void *,uint32_t){++takes;return pdTRUE;}
'''
        source += firmware_function("bool tryLock()") + r'''
int main(){
  assert(!tryLock() && takes==0);
  pendingValidation=false; assert(tryLock() && takes==1);
  flashMutex=nullptr; assert(!tryLock() && takes==1);
}
'''
        with tempfile.TemporaryDirectory(prefix="led-ota-lock-") as folder:
            binary = Path(folder) / "lock"
            subprocess.run([os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
                            "-fsanitize=address,undefined", "-x", "c++", "-", "-o", str(binary)],
                           input=source, text=True, check=True)
            subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main()
