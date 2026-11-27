"""Check the actual firmware serializers against Firebase's wire contract."""
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from urllib.parse import parse_qs


ROOT = Path(__file__).resolve().parent
SOURCE = (ROOT / "src/cloud_upload.cpp").read_text()
PROJECT = "terrarium-demo-project-aqua123"


class CloudPayloadTest(unittest.TestCase):
    def test_firmware_request_serializers(self):
        def block(start, end):
            return SOURCE[SOURCE.index(start): SOURCE.index(end)]

        buffer_bytes = re.search(r"constexpr size_t BUFFER_BYTES = (\d+);", SOURCE)[1]
        serializer = """
#include "sensor_history.h"
#include <cstdio>
#include <cstring>
namespace cloudconfig { constexpr char projectId[] = "%s"; }
constexpr size_t BUFFER_BYTES = %s;
""" % (PROJECT, buffer_bytes)
        serializer += block("bool asciiLetterOrDigit", "bool validRefresh")
        serializer += block("size_t buildRefreshBody", "static_assert(BUFFER_BYTES")
        serializer += block("size_t buildCommit", "bool confirmed")
        serializer += r"""
int main() {
  char bytes[BUFFER_BYTES];
  const size_t form = buildRefreshBody(bytes, "aZ_-~.%&+=/?");
  std::fwrite(bytes, 1, form, stdout);
  std::puts("");
  aqua::history::Record rows[12]{};
  for (size_t i = 0; i < 12; ++i) {
    rows[i].start = 4102437600U + i * 600;
    rows[i].count = 4294967295U;
    rows[i].temperatureMean = -49.5f;
    rows[i].humidityMean = 98.25f;
  }
  const size_t request = buildCommit(bytes, rows, 12);
  if (!request) return 2;
  std::fwrite(bytes, 1, request, stdout);
}
"""
        with tempfile.TemporaryDirectory(prefix="aqualight-cloud-payload-") as temp:
            source = Path(temp) / "payload.cpp"
            target = source.with_suffix("")
            source.write_text(serializer)
            subprocess.run(["c++", "-std=c++17", "-I", str(ROOT / "src"), str(source), "-o", str(target)], check=True)
            form, commit = subprocess.check_output([target], text=True).split("\n", 1)
        self.assertEqual(parse_qs(form), {"grant_type": ["refresh_token"], "refresh_token": ["aZ_-~.%&+=/?"]})
        writes = json.loads(commit)["writes"]
        self.assertEqual(len(writes), 12)
        for index, write in enumerate(writes):
            start = str(4102437600 + index * 600)
            self.assertEqual(write, {
                "update": {
                    "name": f"projects/{PROJECT}/databases/(default)/documents/aqualightTerrariumMeasurements/{start}",
                    "fields": {
                        "windowStart": {"integerValue": start},
                        "temperatureC": {"doubleValue": -49.5},
                        "humidityPct": {"doubleValue": 98.25},
                        "sampleCount": {"integerValue": "4294967295"},
                    },
                },
                "updateTransforms": [{"fieldPath": "uploadedAt", "setToServerValue": "REQUEST_TIME"}],
            })

    def test_transport_retry_rebuilds_the_request_and_stops(self):
        retry = SOURCE[SOURCE.index("bool retryable"): SOURCE.index("using Json")]
        source = r"""
#include <cassert>
#include <cstdint>
#include <cstring>
#include <initializer_list>
#include <vector>
using esp_err_t = int;
enum {
  ESP_OK, ESP_ERR_HTTP_CONNECT, ESP_ERR_HTTP_CONNECTING, ESP_ERR_HTTP_CONNECTION_CLOSED,
  ESP_ERR_HTTP_WRITE_DATA, ESP_ERR_HTTP_FETCH_HEADER, ESP_ERR_HTTP_READ_TIMEOUT,
  ESP_ERR_INVALID_RESPONSE, ESP_ERR_TIMEOUT, ESP_ERR_INVALID_SIZE
};
int64_t now = 0;
int64_t esp_timer_get_time() { return now; }
int pdMS_TO_TICKS(int ms) { return ms; }
void vTaskDelay(int ms) { now += 1000 * ms; }

struct Https {
  std::vector<int> errors;
  size_t calls = 0, resets = 0;
  Https(std::initializer_list<int> responses) : errors(responses) {}
  int post(char *body, size_t bytes, int64_t) {
    assert(bytes == 7 && std::memcmp(body, "request", bytes) == 0);
    std::memcpy(body, "reply!!", bytes);
    return errors.at(calls++);
  }
  void close() { ++resets; }
};
""" + retry + r"""
int main() {
  char body[7];
  const auto serialize = [&] { std::memcpy(body, "request", sizeof(body)); return sizeof(body); };
  Https eventual{ESP_ERR_HTTP_CONNECT, ESP_ERR_HTTP_FETCH_HEADER, ESP_OK};
  assert(postWithRetry(eventual, body, 1000000, serialize) == ESP_OK);
  assert(eventual.calls == 3 && eventual.resets == 2);
  Https denied{-403};
  assert(postWithRetry(denied, body, 1000000, serialize) == -403);
  assert(denied.calls == 1 && denied.resets == 0);
  Https stalled{ESP_ERR_TIMEOUT};
  assert(postWithRetry(stalled, body, now, serialize) == ESP_ERR_TIMEOUT);
  assert(stalled.calls == 1 && stalled.resets == 0);
}
"""
        with tempfile.TemporaryDirectory(prefix="aqualight-cloud-transport-") as temp:
            cpp = Path(temp) / "retry.cpp"
            binary = cpp.with_suffix("")
            cpp.write_text(source)
            subprocess.run(["c++", "-std=c++17", str(cpp), "-o", str(binary)], check=True)
            subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main()
