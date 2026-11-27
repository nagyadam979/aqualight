#!/usr/bin/env python3
"""Exercise the firmware's cloud coordinator with controlled peripheral failures."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
MAIN = (ROOT / "src/main.cpp").read_text()


def region(begin, end):
    start = MAIN.index(begin)
    return MAIN[start:MAIN.index(end, start)]


MOCKS = r'''
#include "board_policy.h"
#include "sensor_history_storage.h"
#include <cassert>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <memory>
#include <new>
#include <string>
#include <vector>

constexpr uint64_t MIN_EPOCH = 1704067200, MAX_EPOCH = 4102444799;
constexpr uint32_t BASE = MIN_EPOCH + 21600;
bool wifiPending = false, wasConnected = true, settingsDirty = false, sensorHistoryMounted = true;
bool sensorHistoryQueue = true, clockOkay = true;
unsigned pendingHistory = 0;
unsigned uxQueueMessagesWaiting(bool queue) { assert(queue); return pendingHistory; }
const int WL_CONNECTED = 3;
struct { int status() const { return WL_CONNECTED; } } WiFi;
bool readClock(time_t &epoch, tm &) { epoch = BASE + 3600; return clockOkay; }
namespace aqua {
bool due(uint32_t now, uint32_t since, uint32_t interval) { return now - since >= interval; }
}

std::vector<unsigned char> stored;
bool failWrite = false;
unsigned writes = 0;
class Preferences {
 public:
  bool begin(const char *name, bool readOnly) {
    assert(!active && !std::strcmp(name, "aqua_cloud") && !readOnly);
    active = true; return true;
  }
  void end() { assert(active); active = false; }
  bool isKey(const char *key) const {
    assert(active && !std::strcmp(key, "checkpoint")); return !stored.empty();
  }
  size_t getBytesLength(const char *key) const { assert(isKey(key)); return stored.size(); }
  size_t getBytes(const char *key, void *out, size_t count) const {
    assert(isKey(key) && count == stored.size()); std::memcpy(out, stored.data(), count); return count;
  }
  size_t putBytes(const char *key, const void *in, size_t count) {
    assert(active && !std::strcmp(key, "checkpoint"));
    ++writes; if (failWrite) return 0;
    const auto *bytes = static_cast<const unsigned char*>(in);
    stored.assign(bytes, bytes + count); return count;
  }
 private:
  bool active = false;
};

namespace ledota {
bool held = false, allowed = false;
bool tryLock() {
  if (!allowed || held) return false;
  held = true; return true;
}
void unlock() { assert(held); held = false; }
}
namespace maintenance { bool rebootRequested() { return false; } }
namespace blelink {
bool phone = true, running = true, canSuspend = true;
bool ready() { return running; }
bool connected() { return phone; }
bool suspend() {
  assert(!phone && running && ledota::held);
  if (canSuspend) running = false;
  return canSuspend;
}
bool resume() { assert(!ledota::held); running = true; return true; }
}
namespace boardlink {
bool running = true, canResume = true;
bool available() { return running; }
bool suspend() {
  assert(running && ledota::held && !blelink::running);
  running = false; return true;
}
bool resume() {
  assert(!ledota::held);
  if (canResume) running = true;
  return running;
}
}
constexpr uint32_t MALLOC_CAP_INTERNAL = 1, MALLOC_CAP_8BIT = 2;
uint32_t heap_caps_get_free_size(uint32_t caps) {
  assert(caps == 3);
  return blelink::running ? 25000 : 85000;
}
uint32_t heap_caps_get_largest_free_block(uint32_t caps) {
  assert(caps == 3 && !blelink::running && !boardlink::running);
  return 70000;
}

namespace aqua::history {
UploadRecords::UploadRecords(uint32_t, uint32_t after) {
  end_ = BASE + 3 * WINDOW_SECONDS;
  first_ = BASE;
  while (first_ < end_ && first_ <= after) first_ += WINDOW_SECONDS;
  hour_ = first_;
}
int UploadRecords::readHour(Record *out, size_t capacity) {
  assert(!blelink::running && !boardlink::running);
  if (done()) return 0;
  assert(out && capacity);
  *out = {hour_, 1, 24, 0, 50, 0};
  hour_ += WINDOW_SECONDS;
  return 1;
}
}
namespace cloudupload {
enum class Phase { Idle, Running, Completed, Failed };
struct Result {
  Phase phase;
  uint16_t acknowledged;
  int32_t error;
  uint8_t stage = 0;
  int32_t tlsError = 0, tlsDetail = 0, tlsFlags = 0, socketError = 0;
};
Result result{Phase::Idle, 0, 0};
std::vector<aqua::history::Record> submitted;
const char *project = "aqua-test";
const char *projectId() { return project; }
bool configured() { return true; }
bool start(const aqua::history::Record *rows, size_t count) {
  assert(!blelink::running && !boardlink::running && ledota::held);
  assert(result.phase != Phase::Running && rows && count);
  submitted.assign(rows, rows + count);
  result = {Phase::Running, 0, 0}; return true;
}
Result status() { return result; }
}
'''

CHECKS = r'''
void poll(uint32_t now) {
  cloudWindow.wanted(now, true);
  pollCloudHistory(now);
}

int main() {
  using Sync = CloudHistorySync::Phase;
  using Worker = cloudupload::Phase;
  constexpr uint32_t connectedAt = 1000;
  constexpr uint32_t settledAt = connectedAt + aqua::CloudStaWindowPolicy::CONNECTION_SETTLE_MS;
  cloudSync.staConnectedAt = connectedAt;
  poll(connectedAt);
  ledota::allowed = true;
  blelink::phone = false;
  poll(settledAt - 1);
  assert(!cloudSync.attempts && !ledota::held); // Ignore connection until it has settled.
  blelink::phone = true;
  poll(settledAt);
  assert(!cloudSync.attempts && !ledota::held); // Active phone.
  blelink::phone = false;
  ledota::allowed = false;
  poll(settledAt + 1);
  assert(!cloudSync.attempts && !ledota::held); // OTA health gate or OTA lock denied.
  ledota::allowed = true;
  pendingHistory = 1;
  poll(settledAt + 2);
  assert(!cloudSync.attempts && !ledota::held); // Persist a queued older row before snapshotting.
  pendingHistory = 0;
  poll(settledAt + 3);
  assert(cloudSync.attempts == 1 && cloudUploadWorkActive() && ledota::held);
  assert(!blelink::running && !boardlink::running);
  assert(cloudSync.freeBeforePause == 25000 && cloudSync.freePaused == 85000 && cloudSync.largestPaused == 70000);
  poll(settledAt + 4); poll(settledAt + 5); poll(settledAt + 6);
  assert(cloudSync.phase == Sync::Uploading && cloudupload::submitted.size() == 3);

  failWrite = true;
  cloudupload::result.acknowledged = 2;
  poll(settledAt + 7); poll(settledAt + 8);
  assert(cloudSync.acknowledged == 2 && !cloudSync.acknowledgedThrough && writes == 1);
  failWrite = false;
  cloudupload::result = {Worker::Failed, 2, -50, 3, 1, 2, 3, 4};
  constexpr auto failedAt = settledAt + 9;
  poll(failedAt);
  assert(cloudSync.phase == Sync::Restoring && !cloudUploadWorkActive() && !ledota::held);
  assert(!cloudSync.rows && !cloudSync.preferencesOpen && writes == 2);
  assert(cloudSync.acknowledgedThrough == BASE + 600 && cloudSync.failures == 1);
  assert(cloudSync.workerResult.error == -50 && cloudSync.workerResult.stage == 3);
  assert(cloudSync.workerResult.tlsError == 1 && cloudSync.workerResult.tlsDetail == 2 &&
      cloudSync.workerResult.tlsFlags == 3 && cloudSync.workerResult.socketError == 4);
  assert(std::string(cloudSync.lastResult) == "partial");
  boardlink::canResume = false;
  poll(failedAt + 1000);
  assert(cloudSync.phase == Sync::Restoring && blelink::running && !boardlink::running);
  assert(cloudSync.restoreFailures == 1 && !ledota::held);
  boardlink::canResume = true;
  poll(failedAt + 2000);
  assert(cloudSync.phase == Sync::Idle && boardlink::running);

  poll(failedAt + 5 * 60000);
  assert(cloudSync.attempts == 1);
  constexpr uint32_t next = connectedAt + aqua::CloudStaWindowPolicy::INTERVAL_MS;
  poll(next - 1);
  assert(cloudSync.attempts == 1);
  poll(next); poll(next + 1);
  assert(cloudSync.phase == Sync::Uploading && cloudupload::submitted.size() == 1);
  assert(cloudupload::submitted.front().start == BASE + 1200);
  cloudupload::result = {Worker::Completed, 1, 0};
  poll(next + 2); poll(next + 1002);
  assert(cloudSync.phase == Sync::Idle && cloudSync.successes == 1 && writes == 3);
  assert(cloudSync.acknowledgedThrough == BASE + 1200 && cloudSync.lastSuccessAt == BASE + 3600);

  cloudupload::project = "aqua-other-project";
  constexpr uint32_t different = next + aqua::CloudStaWindowPolicy::INTERVAL_MS;
  poll(different); poll(different + 1); poll(different + 2); poll(different + 3);
  assert(cloudupload::submitted.size() == 3 && !cloudSync.acknowledgedThrough);
  // An invalid count must never be persisted or leave a radio or mutex held.
  cloudupload::result = {Worker::Completed, 4, 0};
  poll(different + 4); poll(different + 1004);
  assert(writes == 3 && cloudSync.phase == Sync::Idle && !ledota::held);
  assert(blelink::running && boardlink::running && cloudSync.failures == 2);

  blelink::canSuspend = false;
  poll(different + aqua::CloudStaWindowPolicy::INTERVAL_MS);
  assert(cloudSync.phase == Sync::Idle && !ledota::held && !cloudSync.preferencesOpen);
  assert(blelink::running && boardlink::running && cloudSync.failures == 3);
  std::puts("PASS cloud coordinator: lock/client gates, partial ACK and NVS retry, project scope, hourly continuation, bounded work and radio unwind");
}
'''

globals_code = region("aqua::CloudStaWindowPolicy cloudWindow;", "#endif\nbool staWanted")
coordinator_code = region("struct CloudHistoryCheckpoint {", "void sendCloudHistoryStatus()")
with tempfile.TemporaryDirectory(prefix="aqualight-cloud-coordinator-") as directory:
    source = Path(directory) / "check.cpp"
    binary = source.with_suffix("")
    source.write_text(MOCKS + globals_code + coordinator_code + CHECKS)
    subprocess.run([os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-I", str(ROOT / "src"), str(source), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
