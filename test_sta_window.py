#!/usr/bin/env python3
"""StaWindowPolicy: when the gateway keeps its router connection up."""
from pathlib import Path
import os
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
SOURCE = r'''
#include "board_policy.h"
#include <cassert>
#include <cstdio>
using aqua::StaWindowPolicy;
using aqua::CloudStaWindowPolicy;
constexpr uint32_t MIN = 60000, HOUR = 3600000, DAY = 86400000;
int main() {
  StaWindowPolicy p;
  // Boot: a ten-minute window even with a valid clock, extended while busy.
  p.begin(1000);
  assert(p.wanted(1000, true, false, 0) && p.maintenanceRemainingSeconds(1000) == 600);
  assert(p.wanted(1000 + 10 * MIN - 1, true, false, 0));
  assert(!p.wanted(1000 + 10 * MIN, true, false, 0) && p.maintenanceRemainingSeconds(1000 + 10 * MIN) == 0);
  p.begin(0);
  assert(p.wanted(9 * MIN, true, true, 0));          // Upload in progress...
  assert(p.wanted(9 * MIN + 9 * MIN, true, false, 0)); // ...restarts the full window.
  assert(!p.wanted(9 * MIN + 10 * MIN, true, false, 0));
  // A phone request opens a window; asking again extends it.
  p.begin(0); assert(!p.wanted(20 * MIN, true, false, 0));
  p.openMaintenance(20 * MIN); assert(p.wanted(25 * MIN, true, false, 0));
  p.openMaintenance(25 * MIN); assert(p.wanted(34 * MIN, true, false, 0) && !p.wanted(35 * MIN, true, false, 0));
  // Without a valid clock Wi-Fi stays wanted; a phone setting the clock ends it.
  p.begin(0); assert(p.wanted(11 * MIN, false, false, 0) && p.wanted(5 * HOUR, false, false, 0));
  assert(!p.wanted(5 * HOUR + 1, true, false, 0));
  // Daily re-sync: window opens after 24 h, closes after 3 min if NTP never came...
  p.begin(0); assert(!p.wanted(DAY - 1, true, false, 0));
  assert(p.wanted(DAY, true, false, 0) && p.wanted(DAY + 3 * MIN - 1, true, false, 0));
  assert(!p.wanted(DAY + 3 * MIN, true, false, 0));
  // ...and is retried after one hour, not immediately and not after a full day.
  assert(!p.wanted(DAY + 3 * MIN + HOUR - 1, true, false, 0));
  assert(p.wanted(DAY + 3 * MIN + HOUR, true, false, 0));
  // A successful NTP sync ends the window at once and restarts the 24 h interval.
  p.begin(0); assert(p.wanted(DAY, true, false, 0));
  assert(!p.wanted(DAY + 20000, true, false, DAY + 15000)); // Sync seen: window closes.
  assert(!p.wanted(2 * DAY + 19999, true, false, DAY + 15000) && p.wanted(2 * DAY + 20000, true, false, DAY + 15000));
  // A sync during the boot window does not shorten it, but restarts the interval.
  p.begin(0); assert(p.wanted(5 * MIN, true, false, 4 * MIN) && !p.wanted(10 * MIN, true, false, 4 * MIN));
  assert(!p.wanted(5 * MIN + DAY - 1, true, false, 4 * MIN) && p.wanted(5 * MIN + DAY, true, false, 4 * MIN)); // Counted from when it was seen.
  // millis() wrap: a window opened just before the wrap lasts its full length.
  p.begin(UINT32_MAX - 5 * MIN); assert(p.wanted(4 * MIN, true, false, 0) && !p.wanted(5 * MIN + 1, true, false, 0));
  const uint32_t start = UINT32_MAX - 1000;
  p.begin(start);
  assert(!p.wanted(static_cast<uint32_t>(start + DAY - 1), true, false, 0));
  assert(p.wanted(static_cast<uint32_t>(start + DAY), true, false, 0));

  // The independent cloud window waits for eligibility, ends early after
  // each attempt, and never starts a new worker too late in the opportunity.
  CloudStaWindowPolicy cloud;
  constexpr uint32_t cloudWindow = CloudStaWindowPolicy::WINDOW_MS;
  constexpr uint32_t latestStart = cloudWindow - CloudStaWindowPolicy::WORKER_RESERVE_MS;
  assert(!cloud.wanted(1000, false) && !cloud.canStart(1000));
  assert(cloud.wanted(2000, true) && cloud.canStart(2000));
  assert(cloud.wanted(2000 + latestStart, true) && cloud.canStart(2000 + latestStart));
  assert(cloud.wanted(2001 + latestStart, true) && !cloud.canStart(2001 + latestStart));
  cloud.finish(); // A success or failure closes this hourly opportunity.
  assert(!cloud.wanted(2002 + latestStart, true) && !cloud.wanted(2000 + HOUR - 1, true));
  assert(cloud.wanted(2000 + HOUR, true) && cloud.wanted(2000 + HOUR + cloudWindow - 1, true));
  assert(!cloud.wanted(2000 + HOUR + cloudWindow, true)); // Unused window expired.
  const uint32_t intermediate[] = {5 * MIN, 10 * MIN, 20 * MIN, 40 * MIN, HOUR - 1};
  for (const uint32_t delay : intermediate)
    assert(!cloud.wanted(2000 + HOUR + delay, true));
  assert(cloud.wanted(2000 + 2 * HOUR, true));
  assert(!cloud.wanted(2001 + 2 * HOUR, false)); // Readiness lost midway.
  assert(!cloud.wanted(2002 + 2 * HOUR, true) && !cloud.wanted(2000 + 3 * HOUR - 1, true));
  assert(cloud.wanted(2000 + 3 * HOUR, true));
  CloudStaWindowPolicy wrap;
  constexpr uint32_t wrappedStart = UINT32_MAX - 40000;
  assert(wrap.wanted(wrappedStart, true));
  assert(wrap.wanted(wrappedStart + cloudWindow - 1, true));
  assert(!wrap.wanted(wrappedStart + cloudWindow, true));
  assert(!wrap.wanted(wrappedStart + HOUR - 1, true));
  assert(wrap.wanted(wrappedStart + HOUR, true));
  std::puts("PASS STA window policies: boot/phone, OTA extension, NTP fallback, strict hourly cloud opportunities and millis rollover");
}
'''
with tempfile.TemporaryDirectory(prefix="aqualight-window-") as directory:
    cpp, binary = Path(directory) / "check.cpp", Path(directory) / "check"
    cpp.write_text(SOURCE)
    subprocess.run([os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-I", str(ROOT / "src"), str(cpp), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
