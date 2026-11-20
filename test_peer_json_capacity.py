#!/usr/bin/env python3
"""Measure peer JSON render capacity/peak using the installed ESP-IDF cJSON."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
SDK = Path.home() / ".platformio/packages/framework-espidf/components/json/cJSON"
source = SDK / "cJSON.c"
header = SDK / "cJSON.h"
if not source.is_file() or not header.is_file():
    raise SystemExit("Installed PlatformIO ESP-IDF cJSON source is unavailable; no package was downloaded.")

HARNESS = r'''
#include "cJSON.h"
#include <cassert>
#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

struct alignas(std::max_align_t) Header { size_t size; };
static size_t live_bytes = 0, peak_bytes = 0;
static bool fail_next_allocation = false;

static void *tracked_malloc(size_t size) {
  if (fail_next_allocation) { fail_next_allocation = false; return nullptr; }
  Header *h = static_cast<Header *>(std::malloc(sizeof(Header) + size));
  if (!h) return nullptr;
  h->size = size; live_bytes += size;
  if (live_bytes > peak_bytes) peak_bytes = live_bytes;
  return h + 1;
}
static void tracked_free(void *ptr) {
  if (!ptr) return;
  Header *h = static_cast<Header *>(ptr) - 1;
  assert(live_bytes >= h->size); live_bytes -= h->size; std::free(h);
}

static std::string make_state(bool with_transport) {
  std::string prefix = R"({"mode":"auto","warm":99.99,"cool":0.01,"channels":1,"sensorAgeSec":4294967,"configRevision":4294967295,"network":{"connected":false},)";
  if (with_transport) prefix += R"("transport":{"remote":false,"online":false,"ageSec":0},)";
  prefix += R"("blob":")";
  const std::string suffix = R"("})";
  assert(prefix.size() + suffix.size() < 4096);
  return prefix + std::string(4096 - prefix.size() - suffix.size(), 'x') + suffix;
}

static cJSON *parse_state(const std::string &raw) {
  assert(raw.size() == 4096);
  cJSON *state = cJSON_Parse(raw.c_str());
  assert(state);
  return state;
}

static void mutate_like_send_peer_state(cJSON *state) {
  cJSON *sensor_age = cJSON_GetObjectItemCaseSensitive(state, "sensorAgeSec");
  assert(cJSON_IsNumber(sensor_age));
  cJSON_SetNumberValue(sensor_age, sensor_age->valuedouble + 4294967.0);

  cJSON *transport = cJSON_CreateObject(); assert(transport);
  assert(cJSON_AddBoolToObject(transport, "remote", true));
  assert(cJSON_AddBoolToObject(transport, "online", false));
  assert(cJSON_AddNumberToObject(transport, "ageSec", 4294967));
  cJSON_DeleteItemFromObjectCaseSensitive(state, "transport");
  assert(cJSON_AddItemToObject(state, "transport", transport));
}

struct Measurement { size_t peak; size_t output_length; std::string output; };
static Measurement measure_unformatted(const std::string &raw) {
  live_bytes = peak_bytes = 0;
  cJSON *state = parse_state(raw); mutate_like_send_peer_state(state);
  char *printed = cJSON_PrintUnformatted(state); assert(printed);
  const size_t output_length = std::strlen(printed);
  std::string output(printed);
  const size_t peak = peak_bytes;
  cJSON_Delete(state); cJSON_free(printed);
  assert(live_bytes == 0);
  return {peak, output_length, output};
}
static Measurement measure_preallocated(const std::string &raw) {
  live_bytes = peak_bytes = 0;
  cJSON *state = parse_state(raw); mutate_like_send_peer_state(state);
  const size_t capacity = raw.size() + 128;
  char *printed = static_cast<char *>(tracked_malloc(capacity)); assert(printed);
  assert(cJSON_PrintPreallocated(state, printed, static_cast<int>(capacity), false));
  const size_t output_length = std::strlen(printed);
  std::string output(printed);
  const size_t peak = peak_bytes;
  cJSON_Delete(state); tracked_free(printed);
  assert(live_bytes == 0);
  return {peak, output_length, output};
}

static void verify_add_item_failure_keeps_caller_ownership() {
  const std::string raw = R"({"channels":1})";
  cJSON *state = cJSON_Parse(raw.c_str()); assert(state);
  cJSON *transport = cJSON_CreateObject(); assert(transport);
  fail_next_allocation = true;  // Fail cJSON_AddItemToObject's copied key allocation.
  assert(!cJSON_AddItemToObject(state, "transport", transport));
  assert(cJSON_GetObjectItemCaseSensitive(state, "transport") == nullptr);
  // The failed add leaves the child caller-owned; deleting it, then state, is safe.
  cJSON_Delete(transport); cJSON_Delete(state);
  assert(live_bytes == 0);
}

int main() {
  cJSON_Hooks hooks = {tracked_malloc, tracked_free};
  cJSON_InitHooks(&hooks);
  assert(std::string(cJSON_Version()) == "1.7.19");
  for (bool with_transport : {false, true}) {
    const std::string raw = make_state(with_transport);
    const Measurement old_path = measure_unformatted(raw);
    const Measurement new_path = measure_preallocated(raw);
    assert(old_path.output == new_path.output);
    assert(new_path.output_length + 1 <= raw.size() + 128);
    std::printf("%s: input=%zu output=%zu delta=%+lld preallocated_capacity=%zu "
                "PrintUnformatted_peak_requested=%zu PrintPreallocated_peak_requested=%zu\n",
                with_transport ? "replace-transport" : "generated-state-no-transport",
                raw.size(), new_path.output_length,
                static_cast<long long>(new_path.output_length) - static_cast<long long>(raw.size()),
                raw.size() + 128, old_path.peak, new_path.peak);
  }
  verify_add_item_failure_keeps_caller_ownership();
  puts("PASS SDK cJSON capacity, identical render output, tracked-allocation cleanup, and AddItem failure ownership");
  puts("NOTE: peak values are host requested-byte counts via cJSON hooks; they do not model ESP heap metadata/fragmentation.");
}
'''

with tempfile.TemporaryDirectory(prefix="peer-json-capacity-") as temp_dir:
    temp = Path(temp_dir)
    harness = temp / "peer_json_capacity.cpp"
    binary = temp / "peer_json_capacity"
    cjson_object = temp / "cJSON.o"
    harness.write_text(HARNESS)
    # The unmodified SDK uses sprintf; macOS marks it deprecated under ASan.
    subprocess.run(["cc", "-std=c99", "-Wno-deprecated-declarations", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-omit-frame-pointer", "-I", str(SDK),
                    "-c", str(source), "-o", str(cjson_object)], check=True)
    subprocess.run(
        ["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-omit-frame-pointer", "-I", str(SDK),
         str(harness), str(cjson_object), "-o", str(binary)],
        check=True,
    )
    subprocess.run([str(binary)], check=True)
