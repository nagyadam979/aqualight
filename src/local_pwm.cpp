#include "local_pwm.h"

#include <esp_system.h>
#include <esp_task_wdt.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <sdkconfig.h>

#if !CONFIG_ESP_SYSTEM_PANIC_PRINT_REBOOT && !CONFIG_ESP_SYSTEM_PANIC_SILENT_REBOOT
#error "The local PWM watchdog requires panic reboot"
#endif
#if !CONFIG_ESP_TASK_WDT_INIT || !CONFIG_ESP_TASK_WDT_PANIC || \
    CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0 || CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU1
#error "The local PWM watchdog needs startup TWDT with panic and no idle subscribers"
#endif

namespace aqua::pwm {
namespace {

static_assert(CONFIG_ESP_TASK_WDT_TIMEOUT_S * 1000 == WATCHDOG_MS);

portMUX_TYPE watchdogMux = portMUX_INITIALIZER_UNLOCKED;

uint64_t nowUs() {
  return static_cast<uint64_t>(esp_timer_get_time());
}

void waitUntil(uint64_t slotUs) {
  constexpr uint64_t TICK_US = 1000000ULL / configTICK_RATE_HZ;
  for (uint64_t now = nowUs(); now < slotUs; now = nowUs()) {
    const uint64_t ticks = (slotUs - now) / TICK_US;
    vTaskDelay(static_cast<TickType_t>(ticks ? ticks : 1));
  }
}

bool armWatchdog(esp_task_wdt_user_handle_t &user, uint64_t &deadlineUs) {
  // The startup TWDT waits for its first subscriber. This firmware only
  // subscribes the named PWM user and leaves the separate interrupt WDT intact.
  deadlineUs = nowUs() + WATCHDOG_US;
  return esp_task_wdt_add_user("local PWM", &user) == ESP_OK;
}

bool completeBeforeDeadline(esp_task_wdt_user_handle_t user, uint64_t &deadlineUs,
                            uint64_t &completedUs) {
  portENTER_CRITICAL(&watchdogMux);
  completedUs = nowUs();
  const bool fed = completedUs < deadlineUs && esp_task_wdt_reset_user(user) == ESP_OK;
  if (fed) deadlineUs = completedUs + WATCHDOG_US;
  portEXIT_CRITICAL(&watchdogMux);
  return fed;
}

}  // namespace

[[noreturn]] void runWorker(uint8_t channels, Snapshot (*snapshot)(),
                            bool (*writeLevel)(uint8_t, float),
                            void (*completed)(Levels, uint64_t, uint64_t),
                            void (*fault)()) {
  esp_task_wdt_user_handle_t watchdog = nullptr;
  uint64_t deadlineUs;
  if (channels < 1 || channels > 2 || !armWatchdog(watchdog, deadlineUs)) {
    fault();
    esp_restart();
  }

  uint64_t slotUs = nowUs();
  while (true) {
    waitUntil(slotUs);
    const uint64_t startUs = nowUs();
    if (startUs >= deadlineUs) break;

    const Snapshot input = snapshot();
    Levels levels = output(input.settings, input.clockValid && input.secondOfDay < DAY_SECONDS,
                           input.secondOfDay);
    if (input.settings.mode == Mode::Auto) {
      if (!input.autoPermitted[0]) levels.warm = 0;
      if (!input.autoPermitted[1]) levels.cool = 0;
    }
    if (channels == 1) levels.cool = 0;

    const float desired[] = {levels.warm, levels.cool};
    uint8_t channel = 0;
    for (; channel < channels; ++channel) {
      if (nowUs() >= deadlineUs || !writeLevel(channel, desired[channel])) break;
    }
    uint64_t completedUs;
    if (channel != channels || !completeBeforeDeadline(watchdog, deadlineUs, completedUs)) break;
    completed(levels, completedUs, startUs - slotUs);

    // Keep the original monotonic grid and skip slots already in the past.
    slotUs += CYCLE_US;
    const uint64_t now = nowUs();
    if (now > slotUs) slotUs += ((now - slotUs - 1) / CYCLE_US + 1) * CYCLE_US;
  }

  // A partial/late cycle is a latched fault. Try to darken immediately and
  // leave the PWM watchdog armed even if this fallback itself gets stuck.
  fault();
  for (;;) vTaskDelay(portMAX_DELAY);
}

}  // namespace aqua::pwm
