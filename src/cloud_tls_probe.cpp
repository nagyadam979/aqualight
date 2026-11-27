#include "cloud_tls_probe.h"

#if defined(LED_CLOUD_RADIO_PROBE) && LED_CLOUD_RADIO_PROBE && \
    (!defined(LED_BLE_ONLY) || !LED_BLE_ONLY) && \
    (!defined(LED_CHANNELS) || LED_CHANNELS == 2)

#include "aqua_cloud_config.h"

#include <atomic>
#include <cstring>
#include <esp_crt_bundle.h>
#include <esp_heap_caps.h>
#include <esp_timer.h>
#include <esp_tls.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <lwip/dns.h>
#include <lwip/tcpip.h>

namespace cloudtlsprobe {
namespace {

constexpr const char *HOST = cloudconfig::tokenHost;
constexpr int PORT = 443;
constexpr int64_t TIME_LIMIT_US = 8000000;
constexpr uint32_t HEAP_CAPS = MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT;
constexpr uint32_t WORKER_STACK_BYTES = 6144;
// Fixed allocations seen in the pinned ESP32-C3 SDK and its linked ELF.
constexpr uint32_t TLS_RECORD_BUFFER_BYTES = 16717;
constexpr uint32_t TLS_FIXED_OBJECT_BYTES = 2120 + 220 + 144 + 944;
constexpr uint32_t WORKER_CONTROL_BLOCK_BYTES = 348;
constexpr uint32_t MIN_TOTAL_BYTES = WORKER_STACK_BYTES + WORKER_CONTROL_BLOCK_BYTES +
    2 * TLS_RECORD_BUFFER_BYTES + TLS_FIXED_OBJECT_BYTES;
constexpr uint32_t MIN_LARGEST_BLOCK = 16800;

portMUX_TYPE resultMux = portMUX_INITIALIZER_UNLOCKED;
Result result;

enum class AddressState : uint8_t { Pending, Ready, Failed };
std::atomic<AddressState> addressState{AddressState::Pending};
ip_addr_t address{};

void resolved(const char *, const ip_addr_t *ip, void *) {
  // Runs on the TCP/IP task. A late callback touches only static data, even
  // after the probe worker has timed out and exited.
  if (ip && IP_IS_V4(ip)) {
    address = *ip;
    addressState.store(AddressState::Ready, std::memory_order_release);
  } else {
    addressState.store(AddressState::Failed, std::memory_order_release);
  }
}

void resolveOnTcpipTask(void *) {
  ip_addr_t immediate{};
  const auto code = dns_gethostbyname_addrtype(HOST, &immediate, resolved, nullptr, LWIP_DNS_ADDRTYPE_IPV4);
  if (code == ERR_OK) resolved(HOST, &immediate, nullptr);
  else if (code != ERR_INPROGRESS) resolved(HOST, nullptr, nullptr);
}

esp_err_t tlsProbe(int64_t deadline) {
  if (tcpip_try_callback(resolveOnTcpipTask, nullptr) != ERR_OK) return ESP_ERR_NO_MEM;
  auto state = addressState.load(std::memory_order_acquire);
  while (state == AddressState::Pending && esp_timer_get_time() < deadline) {
    vTaskDelay(pdMS_TO_TICKS(10));
    state = addressState.load(std::memory_order_acquire);
  }
  if (state == AddressState::Pending || esp_timer_get_time() >= deadline) return ESP_ERR_TIMEOUT;
  if (state != AddressState::Ready) return ESP_ERR_ESP_TLS_CANNOT_RESOLVE_HOSTNAME;

  char addressText[16];
  if (!ipaddr_ntoa_r(&address, addressText, sizeof(addressText))) return ESP_ERR_INVALID_RESPONSE;
  esp_tls_t *tls = esp_tls_init();
  if (!tls) return ESP_ERR_NO_MEM;

  esp_err_t error = ESP_ERR_TIMEOUT;
  const int64_t remainingUs = deadline - esp_timer_get_time();
  if (remainingUs >= 1000) {
    esp_tls_cfg_t config{};
    // Pre-resolving lets DNS share the deadline. Retain the original hostname
    // for SNI and certificate hostname verification when dialing the address.
    config.common_name = HOST;
    config.crt_bundle_attach = esp_crt_bundle_attach;
    config.non_block = true;
    config.timeout_ms = static_cast<int>(remainingUs / 1000);
    while (esp_timer_get_time() < deadline) {
      const int connected = esp_tls_conn_new_async(addressText, std::strlen(addressText), PORT, &config, tls);
      if (connected == 1) {
        if (esp_timer_get_time() < deadline) error = ESP_OK;
        break;
      }
      if (connected < 0) {
        esp_tls_error_handle_t handle;
        error = ESP_FAIL;
        if (esp_tls_get_error_handle(tls, &handle) == ESP_OK) {
          const auto cause = esp_tls_get_and_clear_last_error(handle, nullptr, nullptr);
          if (cause != ESP_OK) error = cause;
        }
        break;
      }
      vTaskDelay(pdMS_TO_TICKS(10));
    }
  }
  esp_tls_conn_destroy(tls);
  return error;
}

void finish(esp_err_t error, uint32_t minimum) {
  portENTER_CRITICAL(&resultMux);
  result.error = error;
  result.minFree = minimum;
  result.phase = error == ESP_OK ? Phase::Verified : Phase::Failed;
  portEXIT_CRITICAL(&resultMux);
}

void worker(void *) {
  const int64_t deadline = esp_timer_get_time() + TIME_LIMIT_US;
  const bool monitoring = heap_caps_monitor_local_minimum_free_size_start() == ESP_OK;
  const auto error = tlsProbe(deadline);
  const uint32_t minimum = monitoring ? heap_caps_get_minimum_free_size(HEAP_CAPS) : 0;
  if (monitoring) heap_caps_monitor_local_minimum_free_size_stop();
  finish(error, minimum);
  vTaskDelete(nullptr);
}

}  // namespace

bool start() {
  const uint32_t free = heap_caps_get_free_size(HEAP_CAPS);
  const uint32_t largest = heap_caps_get_largest_free_block(HEAP_CAPS);
  portENTER_CRITICAL(&resultMux);
  const bool idle = result.phase == Phase::Idle;
  if (idle) result = {Phase::Running, 0, free, largest, 0};
  portEXIT_CRITICAL(&resultMux);
  if (!idle) return false;

  if (!*HOST) {
    finish(ESP_ERR_INVALID_ARG, free);
    return false;
  }
  if (free < MIN_TOTAL_BYTES || largest < MIN_LARGEST_BLOCK) {
    finish(ESP_ERR_NO_MEM, free);
    return false;
  }
  if (xTaskCreate(worker, "cloud-tls-probe", WORKER_STACK_BYTES, nullptr, tskIDLE_PRIORITY + 1, nullptr) == pdPASS)
    return true;
  finish(ESP_ERR_NO_MEM, heap_caps_get_free_size(HEAP_CAPS));
  return false;
}

Result status() {
  portENTER_CRITICAL(&resultMux);
  const Result copy = result;
  portEXIT_CRITICAL(&resultMux);
  return copy;
}

}  // namespace cloudtlsprobe
#endif
