#pragma once
#include "ble_protocol.h"
#include "ble_broadcast.h"

namespace blelink {
constexpr const char* SERVICE_UUID = "a9f00001-7e2a-4d76-9c43-819d9b3b6a10";
constexpr const char* RX_UUID = "a9f00002-7e2a-4d76-9c43-819d9b3b6a10";
constexpr const char* TX_UUID = "a9f00003-7e2a-4d76-9c43-819d9b3b6a10";
constexpr const char* INFO_UUID = "a9f00004-7e2a-4d76-9c43-819d9b3b6a10";
constexpr size_t KEY_SIZE = 16, NONCE_SIZE = 16, MAC_HEX = 64;
constexpr uint32_t IDLE_MS = 120000;  // No RX frame for this long: release the single slot.
// Protocol 2: no OS pairing. Every request body is 64 lowercase hex characters
// followed by the JSON envelope. The hex is HMAC-SHA256(commandKey,
// "AquaLight-BLE-2" || connection nonce || request id (uint16 LE) || JSON).
// The nonce is fresh per connection and published in INFO, so a captured
// request cannot be replayed on another connection; IDs only increase within
// one. Reads may be unsigned; the application decides what requires a MAC.
struct Config {
  uint8_t channels = 0;
  const uint8_t* commandKey = nullptr;  // KEY_SIZE private bytes, never logged.
  const char* name = nullptr;
  const char* version = "1";
};
// NimBLE-Arduino 2.5.2, one BLE client, one application owner task. begin()
// starts BLE; Wi-Fi/ESP-NOW may coexist. Runtime callbacks perform no
// application or filesystem operations.
bool begin(const Config& config);
// Owner task only. A connected client vetoes suspension. A successful suspend
// releases the stack and callback queue; resume restores the last configuration
// and advertisement. These synchronous stack calls are for maintenance windows.
bool suspend();
bool resume();
void tick(uint32_t now);  // At most two RX frames and one notification attempt.
// Returns the JSON envelope without the MAC prefix; *authenticated reports
// whether the MAC matched this connection's nonce and the request ID.
bool receiveRequest(char* destination, size_t capacity, size_t* length, uint16_t* id, bool* authenticated);
// Only after receiveRequest, on the same connection, before its 10 s deadline.
// Copies JSON immediately; accepted notification is not application delivery.
bool reply(uint16_t id, const char* json, size_t length);
// Publishes blebroadcast::encode() output in the scan response, next to the
// name. Owner task only. Takes effect on the next advertising refresh (at most
// ADVERTISING_RETRY_MS later); no advertising runs while a client is connected.
// Returns false, keeping the previous data, if it does not fit.
bool setBroadcast(const uint8_t* manufacturerData, size_t length);
bool connected();  // Physical connection; commands additionally need a valid MAC.
bool ready();
bool advertising();  // Actual stack advertising state, not the startup flag.
Counters counters();
}  // namespace blelink
