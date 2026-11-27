#pragma once

#if defined(LED_CLOUD_UPLOAD) && LED_CLOUD_UPLOAD && \
    (!defined(LED_BLE_ONLY) || !LED_BLE_ONLY) && \
    (!defined(LED_CHANNELS) || LED_CHANNELS == 2)

#include "sensor_history.h"

namespace cloudupload {

enum class Phase : uint8_t { Idle, Running, Completed, Failed };
struct Result {
  Phase phase = Phase::Idle;
  uint16_t acknowledged = 0;
  int32_t error = 0;
  uint8_t stage = 0;  // 1: token exchange, 2: Firestore commit.
  int32_t tlsError = 0, tlsDetail = 0, tlsFlags = 0, socketError = 0;
};

bool configured();
const char *projectId();
// The caller keeps these ascending rows unchanged until the result is terminal.
// acknowledged is the length of the committed prefix, including while Running.
bool start(const aqua::history::Record *rows, size_t count);
Result status();

}  // namespace cloudupload
#endif
