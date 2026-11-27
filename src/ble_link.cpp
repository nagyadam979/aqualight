#include "ble_link.h"
#ifndef LED_BLE_ENABLED
#define LED_BLE_ENABLED LED_BLE_ONLY
#endif
#if LED_BLE_ENABLED
#include <Arduino.h>
#include <NimBLEDevice.h>
#include <esp_random.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <atomic>
#include <cstdio>
#include <new>
#include "hmac_sha256.h"

namespace blelink {
namespace {
constexpr uint16_t NO_HANDLE = 0xffff;
constexpr uint32_t ADVERTISING_RETRY_MS = 5000;
// NimBLE's default (0) advertises every 30-60 ms. 1-1.25 s was measured too slow:
// scanners then received a fresh scan response (the status packet) only every
// 1-1.5 min instead of every 5 s. 250-300 ms keeps the 5 s status cadence
// visible at a quarter of the default radio activity (units of 0.625 ms).
constexpr uint16_t ADVERTISING_INTERVAL_MIN = 400, ADVERTISING_INTERVAL_MAX = 480;
constexpr size_t INFO_LIMIT = 256;
struct Incoming { uint32_t generation, at; uint16_t length; uint8_t data[FRAME_LIMIT]; };
Protocol protocol;
QueueHandle_t queue = nullptr;
NimBLEServer* server = nullptr;
NimBLECharacteristic* tx = nullptr;
bool configured = false, stackStarted = false, initialized = false;
uint8_t channels = 0;
char version[25] = {}, deviceName[25] = {};
std::atomic<uint32_t> generation{0}, drops{0}, connects{0}, disconnects{0};
std::atomic<uint16_t> handle{NO_HANDLE}, frameLimit{20}, rejectHandle{NO_HANDLE};
std::atomic<bool> subscribed{false};
std::atomic<uint32_t> lastActivity{0};
uint8_t commandKey[KEY_SIZE] = {};
uint8_t connectionNonce[NONCE_SIZE] = {};  // Written by onConnect before generation is published.
uint8_t ownerNonce[NONCE_SIZE] = {};       // Owner-task copy for the current generation.
uint32_t unsignedRequests = 0, idleDisconnects = 0;
uint32_t stale = 0;
uint32_t lastAdvertisingAttempt = 0, advertisingRestartAttempts = 0, advertisingRestartFailures = 0;
uint32_t advertisingDataFailures = 0;
NimBLEAdvertisementData advertisementPayload, scanResponsePayload;
std::atomic<int32_t> lastDisconnectReason{-1};
uint16_t ownerHandle = NO_HANDLE;
bool idleDisconnectAttempted = false, idleDisconnectDone = false;
uint32_t lastIdleDisconnect = 0;

void hex(const uint8_t* bytes, size_t length, char* out) {
  static constexpr char digits[] = "0123456789abcdef";
  for (size_t i = 0; i < length; ++i) { out[2 * i] = digits[bytes[i] >> 4]; out[2 * i + 1] = digits[bytes[i] & 15]; }
  out[2 * length] = 0;
}
bool current(const NimBLEConnInfo& info) { return info.getConnHandle() == handle.load(std::memory_order_acquire); }
uint16_t limitFor(uint16_t mtu) { return static_cast<uint16_t>(std::min<size_t>(FRAME_LIMIT, mtu >= 23 ? mtu - 3 : 20)); }
// Sync before every owner API, including reply(), because a disconnect can
// happen during application work without an intervening tick.
bool sync() {
  const uint32_t epoch = generation.load(std::memory_order_acquire);
  const uint16_t peer = handle.load(std::memory_order_acquire);
  if (epoch != protocol.generation()) {
    protocol.reset(epoch); ownerHandle = peer; idleDisconnectAttempted = idleDisconnectDone = false;
    std::memcpy(ownerNonce, connectionNonce, NONCE_SIZE);
  }
  return peer != NO_HANDLE && generation.load(std::memory_order_acquire) == epoch;
}
class ServerCallbacks final : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer*, NimBLEConnInfo& info) override {
    if (handle.load() != NO_HANDLE) { rejectHandle.store(info.getConnHandle()); return; }
    subscribed.store(false); frameLimit.store(limitFor(info.getMTU()));
    esp_fill_random(connectionNonce, NONCE_SIZE);
    lastActivity.store(millis(), std::memory_order_release);
    handle.store(info.getConnHandle(), std::memory_order_release);
    generation.fetch_add(1, std::memory_order_acq_rel); connects.fetch_add(1);
  }
  void onDisconnect(NimBLEServer*, NimBLEConnInfo& info, int reason) override {
    if (!current(info)) return;
    lastDisconnectReason.store(reason);
    handle.store(NO_HANDLE, std::memory_order_release); subscribed.store(false);
    generation.fetch_add(1, std::memory_order_acq_rel); disconnects.fetch_add(1);
  }
  void onMTUChange(uint16_t mtu, NimBLEConnInfo& info) override { if (current(info)) frameLimit.store(limitFor(mtu)); }
} serverCallbacks;

// Override the raw write hook supported by NimBLE 2.5.2. Using getValue() in
// onWrite would allocate another NimBLEAttValue copy in the host callback.
class Receiver final : public NimBLECharacteristic {
 public:
  explicit Receiver(NimBLEService* service) : NimBLECharacteristic(RX_UUID,
      NIMBLE_PROPERTY::WRITE, FRAME_LIMIT, service) {}
 protected:
  void writeEvent(const uint8_t* data, uint16_t length, NimBLEConnInfo& info) override {
    if (!queue || !current(info) || !data || length < HEADER_SIZE || length > FRAME_LIMIT) return;
    lastActivity.store(millis(), std::memory_order_release);
    Incoming frame{}; frame.generation = generation.load(std::memory_order_acquire); frame.at = millis(); frame.length = length;
    std::memcpy(frame.data, data, length);
    if (xQueueSend(queue, &frame, 0) != pdTRUE) drops.fetch_add(1, std::memory_order_relaxed);
  }
};
class TxCallbacks final : public NimBLECharacteristicCallbacks {
  void onSubscribe(NimBLECharacteristic*, NimBLEConnInfo& info, uint16_t value) override {
    if (current(info)) subscribed.store((value & 1) != 0);
  }
} txCallbacks;
class InfoCallbacks final : public NimBLECharacteristicCallbacks {
  void onRead(NimBLECharacteristic* characteristic, NimBLEConnInfo& info) override {
    if (!current(info)) return;
    char nonce[2 * NONCE_SIZE + 1];
    hex(connectionNonce, NONCE_SIZE, nonce);
    char metadata[INFO_LIMIT];
    const int length = std::snprintf(metadata, sizeof(metadata),
        "{\"protocol\":2,\"auth\":\"hmac-sha256\",\"nonce\":\"%s\",\"maxFrame\":%u,\"requestLimit\":%u,\"responseLimit\":6144,\"channels\":%u,\"version\":\"%s\"}",
        nonce, limitFor(info.getMTU()), unsigned(REQUEST_LIMIT), channels, version);
    if (length > 0 && size_t(length) < sizeof(metadata)) characteristic->setValue(reinterpret_cast<const uint8_t*>(metadata), size_t(length));
  }
} infoCallbacks;

bool stopStack() {
  // deinit joins the host before deleting the server and its characteristics.
  // The receiver's queue must live until the host has stopped using it.
  if (stackStarted && !NimBLEDevice::deinit(true)) return false;
  stackStarted = initialized = false;
  server = nullptr; tx = nullptr;
  if (queue) { vQueueDelete(queue); queue = nullptr; }
  handle.store(NO_HANDLE, std::memory_order_release);
  rejectHandle.store(NO_HANDLE); subscribed.store(false);
  protocol.reset(generation.fetch_add(1, std::memory_order_acq_rel) + 1);
  ownerHandle = NO_HANDLE;
  idleDisconnectAttempted = idleDisconnectDone = false;
  std::memset(connectionNonce, 0, sizeof(connectionNonce));
  std::memset(ownerNonce, 0, sizeof(ownerNonce));
  return true;
}

bool startStack() {
  // If a previous, partially created server could not be deinitialized, retry
  // its cleanup before creating a new callback queue and GATT service.
  if (stackStarted && !stopStack()) return false;
  queue = xQueueCreate(4, sizeof(Incoming)); if (!queue) return false;
  if (!NimBLEDevice::init(deviceName)) { vQueueDelete(queue); queue = nullptr; return false; }
  stackStarted = true;
  // No pairing is requested: characteristics are open and commands carry an
  // application MAC. Bonds left by protocol 1 stay in NVS so phones that still
  // hold one can re-encrypt silently instead of failing a key lookup.
  NimBLEDevice::setMTU(183);
  server = NimBLEDevice::createServer();
  if (server) {
    server->setCallbacks(&serverCallbacks, false); server->advertiseOnDisconnect(false);
    auto* service = server->createService(SERVICE_UUID);
    if (service) {
      auto* rx = new (std::nothrow) Receiver(service);
      if (rx) service->addCharacteristic(rx);
      tx = service->createCharacteristic(TX_UUID, NIMBLE_PROPERTY::READ | NIMBLE_PROPERTY::NOTIFY, FRAME_LIMIT);
      auto* info = service->createCharacteristic(INFO_UUID, NIMBLE_PROPERTY::READ, INFO_LIMIT);
      if (rx && tx && info) {
        tx->setValue(""); tx->setCallbacks(&txCallbacks); info->setCallbacks(&infoCallbacks);
        auto* advertising = NimBLEDevice::getAdvertising();
        if (server->start() && advertising) {
          advertising->setMinInterval(ADVERTISING_INTERVAL_MIN);
          advertising->setMaxInterval(ADVERTISING_INTERVAL_MAX);
          advertising->enableScanResponse(true);
          if (advertising->setAdvertisementData(advertisementPayload) &&
              advertising->setScanResponseData(scanResponsePayload) &&
              advertising->start()) initialized = true;
        }
      }
    }
  }
  if (!initialized) stopStack();
  if (initialized) lastAdvertisingAttempt = millis();
  return initialized;
}
}  // namespace

bool begin(const Config& config) {
  if (configured) return resume();
  if ((config.channels != 1 && config.channels != 2) || !config.commandKey ||
      !config.name || !*config.name || std::strlen(config.name) > blebroadcast::MAX_NAME_LENGTH || !config.version || std::strlen(config.version) > 24) return false;
  for (const char* p = config.version; *p; ++p)
    if (!((*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z') || (*p >= '0' && *p <= '9') || *p == '.' || *p == '-' || *p == '_')) return false;
  uint8_t any = 0;
  for (size_t i = 0; i < KEY_SIZE; ++i) any |= config.commandKey[i];
  if (!any) return false;  // An all-zero key is a missing key.
  NimBLEAdvertisementData nextAdvertisementPayload, nextScanResponsePayload;
  if (!nextAdvertisementPayload.setFlags(BLE_HS_ADV_F_DISC_GEN) ||
      !nextAdvertisementPayload.addServiceUUID(SERVICE_UUID) ||
      !nextScanResponsePayload.setName(config.name)) return false;
  advertisementPayload = nextAdvertisementPayload;
  scanResponsePayload = nextScanResponsePayload;
  channels = config.channels; std::strcpy(version, config.version); std::strcpy(deviceName, config.name);
  std::memcpy(commandKey, config.commandKey, KEY_SIZE);
  configured = true;
  return startStack();
}

bool suspend() {
  if (!configured) return false;
  if (!initialized) return !stackStarted || stopStack();
  if (connected() || server->getConnectedCount()) return false;
  auto* advertising = NimBLEDevice::getAdvertising();
  if (!advertising || !advertising->stop()) return false;
  // A connection may have arrived just before the controller stopped the
  // advertising procedure. Keep the stack up if the host has accepted it.
  if (connected() || server->getConnectedCount()) return false;
  lastAdvertisingAttempt = millis() - ADVERTISING_RETRY_MS;
  return stopStack();
}

bool resume() { return initialized || (configured && startStack()); }

bool ready() { return initialized; }
bool advertising() {
  if (!initialized) return false;
  auto* advertising = NimBLEDevice::getAdvertising();
  return advertising && advertising->isAdvertising();
}
bool connected() { return initialized && handle.load(std::memory_order_acquire) != NO_HANDLE; }
void tick(uint32_t now) {
  if (!initialized) return;
  now = millis(); const bool live = sync(); protocol.tick(now);
  // Start() may skip both payload setters when its cache says data is loaded;
  // refreshAdvertisingData() also masks the first setter's result. Call both
  // setters directly so each payload is restored and each result is checked.
  if (handle.load(std::memory_order_acquire) == NO_HANDLE && server->getConnectedCount() == 0 &&
      uint32_t(now - lastAdvertisingAttempt) >= ADVERTISING_RETRY_MS) {
    auto* advertising = NimBLEDevice::getAdvertising();
    if (advertising) {
      lastAdvertisingAttempt = now;
      const bool advertisementSet = advertising->setAdvertisementData(advertisementPayload);
      const bool scanResponseSet = advertising->setScanResponseData(scanResponsePayload);
      if (!advertisementSet || !scanResponseSet) ++advertisingDataFailures;
      if (advertisementSet && scanResponseSet &&
          handle.load(std::memory_order_acquire) == NO_HANDLE && server->getConnectedCount() == 0 &&
          !advertising->isAdvertising()) {
        ++advertisingRestartAttempts;
        if (!advertising->start()) ++advertisingRestartFailures;
      }
    }
  }
  const uint16_t rejected = rejectHandle.exchange(NO_HANDLE);
  if (rejected != NO_HANDLE) server->disconnect(rejected);
  // Without pairing anyone in range can connect, so a silent client must not
  // hold the single slot. The page polls every 2 s; one disconnect per second
  // at most while the driver refuses.
  if (live && !idleDisconnectDone && generation.load() == protocol.generation() &&
      uint32_t(now - lastActivity.load(std::memory_order_acquire)) >= IDLE_MS &&
      (!idleDisconnectAttempted || uint32_t(now - lastIdleDisconnect) >= 1000)) {
    if (!idleDisconnectAttempted) ++idleDisconnects;
    idleDisconnectAttempted = true; lastIdleDisconnect = now;
    idleDisconnectDone = server->disconnect(ownerHandle);
  }
  Incoming frame;
  for (unsigned budget = 0; budget < 2 && xQueueReceive(queue, &frame, 0) == pdTRUE; ++budget) {
    if (!live || frame.generation != protocol.generation() || uint32_t(now - frame.at) >= ASSEMBLY_MS) { ++stale; continue; }
    protocol.receive(frame.data, frame.length, now, frame.at);
  }
  protocol.tick(now);
  if (!live || !subscribed.load() || generation.load() != protocol.generation()) return;
  // Callback state can become stale after a disconnect or a handle reuse.
  // Query NimBLE's current connection before emitting any response.
  const auto peer = server->getPeerInfoByHandle(ownerHandle);
  if (peer.getConnHandle() != ownerHandle || generation.load() != protocol.generation()) return;
  Frame frameOut;
  if (protocol.prepare(frameOut, frameLimit.load(), now) && generation.load() == protocol.generation())
    protocol.sent(tx->notify(frameOut.data, frameOut.length, ownerHandle), now);
}
bool setBroadcast(const uint8_t* data, size_t length) {
  if (!initialized || !data || !length) return false;
  NimBLEAdvertisementData next;
  if (!next.setName(deviceName) || !next.setManufacturerData(data, length)) return false;
  scanResponsePayload = next;
  return true;
}
bool receiveRequest(char* dst, size_t capacity, size_t* length, uint16_t* id, bool* authenticated) {
  if (!initialized || !authenticated || !sync()) return false;
  *authenticated = false;
  protocol.tick(millis());
  if (!protocol.receiveRequest(dst, capacity, length, id) || generation.load() != protocol.generation()) return false;
  if (*length < MAC_HEX) { ++unsignedRequests; return true; }  // Malformed; the envelope parser rejects it.
  const char* body = dst + MAC_HEX;
  const size_t bodyLength = *length - MAC_HEX;
  static constexpr char domain[] = "AquaLight-BLE-2";
  const uint8_t idBytes[2] = {uint8_t(*id), uint8_t(*id >> 8)};
  uint8_t mac[aqua::Sha256::DIGEST];
  aqua::HmacSha256 hmac(commandKey, KEY_SIZE);
  hmac.update(domain, sizeof(domain) - 1); hmac.update(ownerNonce, NONCE_SIZE);
  hmac.update(idBytes, sizeof(idBytes)); hmac.update(body, bodyLength); hmac.finish(mac);
  *authenticated = aqua::hexEquals(dst, mac, sizeof(mac));
  if (!*authenticated) ++unsignedRequests;
  std::memmove(dst, body, bodyLength + 1);  // Include the terminator.
  *length = bodyLength;
  return true;
}
bool reply(uint16_t id, const char* json, size_t length) {
  if (!initialized || !sync()) return false;
  return protocol.reply(id, json, length, millis()) && generation.load() == protocol.generation();
}
Counters counters() {
  Counters result = protocol.counters(); result.rxQueueDrops = drops.load(); result.rxStale = stale;
  result.connections = connects.load(); result.disconnects = disconnects.load();
  result.advertisingRestartAttempts = advertisingRestartAttempts;
  result.advertisingRestartFailures = advertisingRestartFailures;
  result.advertisingDataFailures = advertisingDataFailures;
  result.unsignedRequests = unsignedRequests; result.idleDisconnects = idleDisconnects;
  result.lastDisconnectReason = lastDisconnectReason.load();
  return result;
}
}  // namespace blelink
#endif  // LED_BLE_ENABLED
