#!/usr/bin/env python3
"""Exercise the production aggregation and flash record format on the host."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
MAIN = (ROOT / "src/main.cpp").read_text()
HISTORY_GLOBALS = MAIN[MAIN.index("aqua::history::Window sensorHistoryWindow;"):MAIN.index(
    "#endif\nenum class TimeSource")]
SET_CLOCK_SOURCE = MAIN[MAIN.index("void setClockSource("):MAIN.index("\nbool readClock(")]
SUBMIT_HISTORY = MAIN[MAIN.index("void submitHistorySample("):MAIN.index("\nvoid pollSensorHistory(")]

HANDOFF_STUBS = r'''
#include <atomic>
#include <cassert>
#include <sys/time.h>
#include <vector>
#include "local_sampling.h"
#include "sensor_history.h"

#define AQUA_SENSOR_HISTORY 1
constexpr uint64_t MIN_EPOCH = 1704067200ULL, MAX_EPOCH = 4102444799ULL;
int criticalDepth = 0;
using portMUX_TYPE = int;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(mux) do { assert((mux) == &historyClockMux && criticalDepth == 0); ++criticalDepth; } while (0)
#define portEXIT_CRITICAL(mux) do { assert((mux) == &historyClockMux && criticalDepth == 1); --criticalDepth; } while (0)
using QueueHandle_t = void *;
constexpr int pdTRUE = 1;
std::vector<aqua::history::Record> queuedRecords;
bool queueFull = false;
int xQueueSend(QueueHandle_t queue, const aqua::history::Record *record, int wait) {
  assert(queue && wait == 0 && criticalDepth == 0);
  if (queueFull) return 0;
  queuedRecords.push_back(*record);
  return pdTRUE;
}
enum class TimeSource { None, Browser, Ntp };
std::atomic<TimeSource> timeSource{TimeSource::None};
uint64_t monotonicUs = 0, wallUs = 0;
uint64_t esp_timer_get_time() { return monotonicUs; }
int fakeGettimeofday(timeval *wall, void *) {
  assert(criticalDepth == 0);
  wall->tv_sec = wallUs / 1000000;
  wall->tv_usec = wallUs % 1000000;
  return 0;
}
#define gettimeofday fakeGettimeofday
'''

HANDOFF_CHECKS = r'''
void submit(uint64_t atUs, bool okay, float temperature = 0) {
  aqua::sampling::SensorSnapshot sample;
  sample.okay = okay;
  sample.temperature = temperature;
  sample.humidity = 40;
  sample.completedUs = atUs;
  submitHistorySample(sample);
}

int main() {
  using namespace aqua::history;
  constexpr uint32_t start = windowStart(MIN_EPOCH) + WINDOW_SECONDS;
  sensorHistoryQueue = &queuedRecords;
  submit(0, true, 90);
  assert(!sensorHistoryWindow.current.count && queuedRecords.empty());

  monotonicUs = 1000000;
  wallUs = (start + 589) * 1000000ULL + 900000;
  setClockSource(TimeSource::Browser);
  submit(2000000, true, 20);
  submit(7000000, true, 24);
  // Clock correction cannot reassign samples that have already completed.
  monotonicUs = 8000000;
  wallUs = (start + WINDOW_SECONDS) * 1000000ULL;
  setClockSource(TimeSource::Ntp);
  submit(7950000, true, 85);  // Completion before the new anchor is ambiguous.
  submit(9000000, false);  // An attempted slot may close a window without adding a sample.
  assert(queuedRecords.size() == 1 && queuedRecords[0].start == start);
  assert(queuedRecords[0].count == 2 && queuedRecords[0].temperatureMean == 22);

  submit(14000000, true, 26);
  queueFull = true;
  monotonicUs = 15000000;
  wallUs = (start + 2 * WINDOW_SECONDS) * 1000000ULL;
  setClockSource(TimeSource::Browser);
  submit(15000000, true, 31);
  assert(droppedHistoryWindows == 1 && queuedRecords.size() == 1);
  assert(sensorHistoryWindow.current.temperatureMean == 31 && sensorHistoryWindow.current.count == 1);
  setClockSource(TimeSource::None);
  submit(20000000, true, 95);
  assert(sensorHistoryWindow.current.count == 1);
}
'''

CHECKS = r'''
#include <cassert>
#include <cmath>
#include "sensor_history.h"

using namespace aqua::history;

bool near(float actual, float expected) {
  return std::fabs(actual - expected) < 0.0001f;
}

int main() {
  constexpr uint32_t hour = hourStart(1704072578);
  constexpr uint32_t start = hour + 4 * WINDOW_SECONDS;
  static_assert(hourSlot(hour) == hourSlot(hour + HOUR_SLOTS * HOUR_SECONDS));
  static_assert(hourSlot(hour) != hourSlot(hour + RETENTION_SECONDS));

  Window window;
  assert(window.advance(start).count == 0);
  window.sample(start + 5, 20, 40);
  window.sample(start + 590, 24, 50);
  assert(window.advance(start + 599).count == 0);
  auto record = window.advance(start + 600);
  assert(record.start == start && record.count == 2);
  assert(near(record.temperatureMean, 22) && near(record.humidityMean, 45));
  assert(near(populationDeviation(record.temperatureM2, record.count), 2));
  assert(near(populationDeviation(record.humidityM2, record.count), 5));
  assert(window.advance(start + 3 * WINDOW_SECONDS).count == 0);

  record.checksum = checksum(record);
  assert(valid(record));
  auto corrupted = record;
  corrupted.temperatureMean += 0.25f;
  assert(!valid(corrupted));

  // After a clock correction or restart, an additional fragment may occupy
  // the same hour slot and window. Combining the aggregates retains variance.
  window.sample(start + 500, 26, 60);
  const auto single = window.advance(start + WINDOW_SECONDS);
  assert(single.count == 1 && populationDeviation(single.temperatureM2, 1) == 0);
  merge(record, single);
  assert(valid(record) && record.count == 3);
  assert(near(record.temperatureMean, (20.f + 24 + 26) / 3));
  assert(near(populationDeviation(record.temperatureM2, record.count), std::sqrt(56.f / 9)));
  assert(near(record.humidityMean, 50));
  assert(near(populationDeviation(record.humidityM2, record.count), std::sqrt(200.f / 3)));

  constexpr uint32_t later = start + 9 * WINDOW_SECONDS;
  window.sample(later, 21, 31);
  assert(!window.advance(later - 1).count);
  window.sample(later - 1, 85, 100);
  const auto afterCorrection = window.advance(later + WINDOW_SECONDS);
  assert(afterCorrection.start == later && afterCorrection.count == 1);
  assert(afterCorrection.temperatureMean == 21 && afterCorrection.humidityMean == 31);
}
'''

STORAGE_CHECKS = r'''
#include <cassert>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>
#include <LittleFS.h>
#include <esp_partition.h>
#include "sensor_history_storage.h"

using namespace aqua::history;

LittleFSDouble LittleFS;
bool hasData = false, readable = true;
bool LittleFSDouble::begin(bool formatOnFail, const char *, int, const char *) {
  assert(!formatOnFail);
  return formats > 0;
}
bool LittleFSDouble::format() { ++formats; return true; }
const esp_partition_t *esp_partition_find_first(int, int, const char *) {
  static constexpr esp_partition_t partition{128 * 1024};
  return &partition;
}
int esp_partition_read(const esp_partition_t *, size_t offset, void *out, size_t count) {
  if (!readable) return -1;
  std::memset(out, 0xff, count);
  if (hasData && offset + count == 128 * 1024) static_cast<char *>(out)[count - 1] = 0;
  return 0;
}

std::string download(uint32_t epoch) {
  Csv csv(epoch);
  std::string output;
  char bytes[512];
  for (unsigned polls = 0; polls <= HOUR_SLOTS + 1; ++polls) {
    const int size = csv.read(bytes, sizeof(bytes));
    assert(size != -1);
    if (!size) return output;
    if (size > 0) output.append(bytes, size);
  }
  assert(false && "CSV exceeded bounded number of reads");
  return {};
}

std::vector<Record> collectUploads(uint32_t epoch, uint32_t through = 0) {
  UploadRecords records(epoch, through);
  std::vector<Record> rows;
  for (unsigned polls = 0; !records.done(); ++polls) {
    assert(polls < HOUR_SLOTS);
    Record hour[WINDOWS_PER_HOUR];
    const int count = records.readHour(hour, WINDOWS_PER_HOUR);
    assert(count >= 0 && static_cast<size_t>(count) <= WINDOWS_PER_HOUR);
    rows.insert(rows.end(), hour, hour + count);
    assert(rows.size() <= UploadRecords::CAPACITY);
  }
  return rows;
}

int main() {
  readable = false;
  assert(!mount() && LittleFS.formats == 0);
  readable = true;
  hasData = true;
  assert(!mount() && LittleFS.formats == 0);
  hasData = false;
  assert(mount() && LittleFS.formats == 1);
  assert(mount() && LittleFS.formats == 1);

  constexpr uint32_t start = 1704067200;  // 2024-01-01T00:00:00Z
  assert(save({start, 2, 20, 8, 50, 2}));
  assert(save({start + 1200, 1, 35, 0, 75, 0}));
  assert(save({start + 600, 1, 25, 0, 55, 0}));
  const std::string first = "2024-01-01T00:00:00Z,2,20.000,2.000,50.000,1.000\r\n";
  const std::string second = "2024-01-01T00:10:00Z,1,25.000,0.000,55.000,0.000\r\n";
  const std::string third = "2024-01-01T00:20:00Z,1,35.000,0.000,75.000,0.000\r\n";
  std::string output = download(start + 1800);
  assert(output.substr(output.find('\n') + 1) == first + second + third);
  assert(download(start + 1200 + RETENTION_SECONDS).find(first) == std::string::npos);
  assert(download(start + 1200 + RETENTION_SECONDS).find(third) != std::string::npos);
  auto uploads = collectUploads(start + 1800);
  assert(uploads.size() == 2 && uploads.front().start == start && uploads.back().start == start + 600);
  assert(uploads.front().temperatureMean == 20 && uploads.front().humidityMean == 50 && uploads.front().count == 2);
  // Uploading the prefix then losing the connection must retry only later
  // rows when the cursor was saved, and replay the same rows without it.
  const auto retry = collectUploads(start + 1800);
  assert(retry.size() == uploads.size() && retry.front().checksum == uploads.front().checksum);
  uploads = collectUploads(start + 2400, start + 600);
  assert(uploads.size() == 1 && uploads.front().start == start + 1200);
  assert(collectUploads(start + 2400, start + 3600).size() == 3); // Future cursor after a correction.
  uploads = collectUploads(start + 1200 + RETENTION_SECONDS);
  assert(uploads.size() == 1 && uploads.front().start == start + 1200);
  UploadRecords bounded(start + 2400, start + 600);
  assert(bounded.capacity() == 1);
  assert(bounded.readHour(nullptr, 0) == -1 && !bounded.done());
  Record one;
  assert(bounded.readHour(&one, 1) == 1 && one.start == start + 1200 && bounded.done());

  // An interrupted replacement leaves only a temporary file. A damaged
  // trailing record in an existing slot does not prevent earlier valid rows.
  std::ofstream("./littlefs/sensor-history.tmp") << "interrupted";
  char slot[40];
  std::snprintf(slot, sizeof(slot), "./littlefs/sensor-%02u.bin", static_cast<unsigned>(hourSlot(start)));
  {
    std::fstream file(slot, std::ios::in | std::ios::out | std::ios::binary);
    file.seekg(offsetof(Record, checksum));
    const int checksumByte = file.get();
    assert(checksumByte != std::char_traits<char>::eof());
    file.seekp(offsetof(Record, checksum));
    file.put(static_cast<char>(checksumByte ^ 0xff));  // Invalidate the first CRC.
    assert(file.good());
  }
  std::ofstream(slot, std::ios::binary | std::ios::app) << "partial record";
  output = download(start + 1800);
  assert(output.substr(output.find('\n') + 1) == second + third);
  uploads = collectUploads(start + 1800);
  assert(uploads.size() == 1 && uploads.front().start == start + 600);
  assert(save({start + 1800, 1, 27, 0, 57, 0}));
  output = download(start + 2400);
  assert(output.find("2024-01-01T00:30:00Z,1,27.000,0.000,57.000,0.000") != std::string::npos);

  constexpr auto later = start + HOUR_SLOTS * HOUR_SECONDS;
  assert(save({later, 1, 29, 0, 59, 0}));
  assert(save({start, 1, 29, 0, 59, 0}));  // Late data cannot evict a newer hour.
  assert(download(later + WINDOW_SECONDS).find("2024-01-03T01:00:00Z,1,29.000") != std::string::npos);
  output = download(start + 2400);
  assert(output.find('\n') + 1 == output.size());
  assert(collectUploads(start + 2400).empty());
  uploads = collectUploads(later + 2 * WINDOW_SECONDS);
  assert(uploads.size() == 1 && uploads.front().start == later);
}
'''

with tempfile.TemporaryDirectory(prefix="aqualight-history-") as directory:
    temporary = Path(directory)
    source = temporary / "check.cpp"
    binary = source.with_suffix("")
    source.write_text(CHECKS)
    subprocess.run([
        os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
        "-I", str(ROOT / "src"), str(source), "-o", str(binary),
    ], check=True)
    subprocess.run([str(binary)], check=True)
    print("PASS sensor history: UTC alignment, partial windows, gaps, population statistics, clock correction, CRC and rotation")
    source.write_text(HANDOFF_STUBS + HISTORY_GLOBALS + SET_CLOCK_SOURCE + SUBMIT_HISTORY + HANDOFF_CHECKS)
    subprocess.run([
        os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
        "-I", str(ROOT / "src"), str(source), "-o", str(binary),
    ], check=True)
    subprocess.run([str(binary)], check=True)
    print("PASS sensor history handoff: RAM UTC timestamp, correction preserves accumulated samples, failed-slot rollover, bounded overflow")
    # Use the real POSIX storage operations in an isolated directory. Stub
    # only the ESP partition and LittleFS mounting APIs.
    (temporary / "littlefs").mkdir()
    (temporary / "LittleFS.h").write_text("""
struct LittleFSDouble {
  int formats = 0;
  bool begin(bool, const char *, int, const char *);
  bool format();
};
extern LittleFSDouble LittleFS;
""")
    (temporary / "esp_partition.h").write_text("""
#include <cstddef>
#include <cstdint>
struct esp_partition_t { uint32_t size; };
constexpr int ESP_PARTITION_TYPE_DATA = 0, ESP_PARTITION_SUBTYPE_DATA_SPIFFS = 0, ESP_OK = 0;
const esp_partition_t *esp_partition_find_first(int, int, const char *);
int esp_partition_read(const esp_partition_t *, size_t, void *, size_t);
""")
    storage = temporary / "sensor_history_storage.cpp"
    storage.write_text((ROOT / "src/sensor_history_storage.cpp").read_text().replace('"/littlefs', '"./littlefs'))
    source.write_text(STORAGE_CHECKS)
    subprocess.run([
        os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
        "-I", str(ROOT / "src"), "-I", str(temporary), str(source), str(storage), "-o", str(binary),
    ], check=True)
    subprocess.run([str(binary)], cwd=temporary, check=True)
    print("PASS sensor history storage: erased-only formatting, chronological CSV, retention boundary, interrupted writes, corrupt records and rollover")
