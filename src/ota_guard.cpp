#include "ota_guard.h"

#include <Arduino.h>
#include <esp_ota_ops.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>

#if !CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE
#error "LED OTA requires a rollback-enabled bootloader"
#endif

namespace ledota {
namespace {
constexpr uint32_t MIN_VALIDATION_MS = 10000;
constexpr uint32_t HEALTH_STABLE_MS = 3000;
#if defined(LED_BLE_ONLY) && LED_BLE_ONLY
constexpr uint32_t VALIDATION_DEADLINE_MS = 180000;  // Pilot must prove phone/time I/O first.
#else
constexpr uint32_t VALIDATION_DEADLINE_MS = 60000;
#endif
SemaphoreHandle_t flashMutex = nullptr;
bool pendingValidation = false, rollbackFailed = false, initialized = false;
uint32_t startedMs = 0, healthySince = 0;
}  // namespace

void begin() {
  if (initialized) return;
  initialized = true;
  startedMs = millis();
  const esp_partition_t *partition = esp_ota_get_running_partition();
  esp_ota_img_states_t imageState;
  pendingValidation = partition && esp_ota_get_state_partition(partition, &imageState) == ESP_OK &&
      imageState == ESP_OTA_IMG_PENDING_VERIFY;
  flashMutex = xSemaphoreCreateMutex();
}

// Preserve the previous slot until the newly booted image has passed its health gate.
bool tryLock() { return !pendingValidation && flashMutex && xSemaphoreTake(flashMutex, 0) == pdTRUE; }
void unlock() { if (flashMutex) xSemaphoreGive(flashMutex); }
bool busy() { return flashMutex && uxSemaphoreGetCount(flashMutex) == 0; }

void poll(bool applicationHealthy) {
  if (!pendingValidation || rollbackFailed) return;
  const uint32_t now = millis();
  if (applicationHealthy) { if (!healthySince) healthySince = now ? now : 1; }
  else healthySince = 0;
  if (now - startedMs >= MIN_VALIDATION_MS && healthySince && now - healthySince >= HEALTH_STABLE_MS &&
      esp_ota_mark_app_valid_cancel_rollback() == ESP_OK) {
    pendingValidation = false;
    return;
  }
  if (now - startedMs >= VALIDATION_DEADLINE_MS &&
      esp_ota_mark_app_invalid_rollback_and_reboot() != ESP_OK) rollbackFailed = true;
}
}  // namespace ledota

// Arduino's default early acceptance would bypass the application's health gate.
extern "C" bool verifyRollbackLater() { return true; }
