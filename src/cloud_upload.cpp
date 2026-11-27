#include "cloud_upload.h"

#if defined(LED_CLOUD_UPLOAD) && LED_CLOUD_UPLOAD && \
    (!defined(LED_BLE_ONLY) || !LED_BLE_ONLY) && \
    (!defined(LED_CHANNELS) || LED_CHANNELS == 2)

#include "aqua_cloud_config.h"
#include "hmac_sha256.h"

#include <Preferences.h>
#include <atomic>
#include <cJSON.h>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <esp_crt_bundle.h>
#include <esp_heap_caps.h>
#include <esp_http_client.h>
#include <esp_log.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <lwip/dns.h>
#include <lwip/tcpip.h>
#include <memory>
#include <new>

namespace cloudupload {
namespace {

constexpr uint32_t FIRST_EPOCH = 1704067200, AFTER_LAST_EPOCH = 4102444800U;
constexpr size_t MAX_ROWS = aqua::history::RETENTION_SECONDS / aqua::history::WINDOW_SECONDS;
constexpr size_t BATCH_ROWS = 12, MAX_REFRESH = 2048, MAX_ID_TOKEN = 4096;
constexpr size_t BUFFER_BYTES = 6656;
constexpr int64_t WINDOW_US = 50000000;
constexpr int64_t DNS_LIMIT_US = 4500000;
constexpr int IO_TIMEOUT_MS = 3500;
constexpr int CONNECT_TIMEOUT_MS = 8000;
constexpr uint32_t WORKER_STACK_BYTES = 6144;
constexpr uint32_t HEAP_CAPS = MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT;

portMUX_TYPE resultMux = portMUX_INITIALIZER_UNLOCKED;
Result result;
const aqua::history::Record *pendingRows = nullptr;
size_t pendingCount = 0;

enum class DnsState : uint8_t { Idle, Pending, Ready, Failed };
struct Dns {
  const char *host;
  std::atomic<DnsState> state{DnsState::Idle};
  ip_addr_t address{};
};
Dns tokenDns{cloudconfig::tokenHost}, firestoreDns{cloudconfig::firestoreHost};

void dnsResolved(const char *, const ip_addr_t *address, void *context) {
  auto &dns = *static_cast<Dns *>(context);
  // DNS owns only static state. An answer after a timed-out job is harmless.
  if (address && IP_IS_V4(address)) {
    dns.address = *address;
    dns.state.store(DnsState::Ready, std::memory_order_release);
  } else {
    dns.state.store(DnsState::Failed, std::memory_order_release);
  }
}

void resolveOnTcpip(void *context) {
  auto &dns = *static_cast<Dns *>(context);
  ip_addr_t immediate{};
  const auto code = dns_gethostbyname_addrtype(dns.host, &immediate, dnsResolved, context, LWIP_DNS_ADDRTYPE_IPV4);
  if (code == ERR_OK) dnsResolved(dns.host, &immediate, context);
  else if (code != ERR_INPROGRESS) dnsResolved(dns.host, nullptr, context);
}

void queueDns(Dns &dns) {
  if (dns.state.load(std::memory_order_acquire) == DnsState::Pending) return;
  dns.state.store(DnsState::Pending, std::memory_order_release);
  if (tcpip_try_callback(resolveOnTcpip, &dns) != ERR_OK)
    dns.state.store(DnsState::Failed, std::memory_order_release);
}

esp_err_t addressText(Dns &dns, char (&text)[16], int64_t deadline) {
  auto state = dns.state.load(std::memory_order_acquire);
  while (state == DnsState::Pending && esp_timer_get_time() < deadline) {
    vTaskDelay(pdMS_TO_TICKS(10));
    state = dns.state.load(std::memory_order_acquire);
  }
  if (esp_timer_get_time() >= deadline) return ESP_ERR_TIMEOUT;
  if (state != DnsState::Ready || !ipaddr_ntoa_r(&dns.address, text, sizeof(text))) return ESP_ERR_NOT_FOUND;
  return ESP_OK;
}

void eraseSecret(char *data, size_t size) {
  volatile auto *bytes = reinterpret_cast<volatile char *>(data);
  while (size--) *bytes++ = 0;
}

struct Buffers {
  char body[BUFFER_BYTES];
  std::unique_ptr<char[]> bearer;
  size_t bearerBytes = 0;
  ~Buffers() {
    eraseSecret(body, sizeof(body));
    if (bearer) eraseSecret(bearer.get(), bearerBytes);
  }
};

struct Refresh {
  uint8_t seed[aqua::Sha256::DIGEST]{};
  char token[MAX_REFRESH + 1]{};
  ~Refresh() { eraseSecret(token, sizeof(token)); }
};

bool asciiLetterOrDigit(unsigned char c) {
  return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9');
}

bool validRefresh(const char *token) {
  const size_t length = strnlen(token, MAX_REFRESH + 1);
  if (length < 20 || length > MAX_REFRESH) return false;
  for (size_t i = 0; i < length; ++i)
    if (token[i] < '!' || token[i] > '~') return false;
  return true;
}

bool validIdToken(const char *token) {
  const size_t length = strnlen(token, MAX_ID_TOKEN + 1);
  if (!length || length > MAX_ID_TOKEN) return false;
  unsigned dots = 0;
  for (size_t i = 0; i < length; ++i) {
    const char c = token[i];
    if (c == '.') {
      if (i == 0 || i + 1 == length || token[i - 1] == '.') return false;
      ++dots;
    } else if (!asciiLetterOrDigit(c) && c != '-' && c != '_') {
      return false;
    }
  }
  return dots == 2;
}

size_t buildRefreshBody(char *out, const char *refresh) {
  constexpr char PREFIX[] = "grant_type=refresh_token&refresh_token=";
  constexpr char HEX_DIGITS[] = "0123456789ABCDEF";
  std::memcpy(out, PREFIX, sizeof(PREFIX) - 1);
  size_t length = sizeof(PREFIX) - 1;
  for (const unsigned char *p = reinterpret_cast<const unsigned char *>(refresh); *p; ++p) {
    const auto c = *p;
    if (asciiLetterOrDigit(c) || c == '-' || c == '_' || c == '.' || c == '~') {
      out[length++] = static_cast<char>(c);
    } else {
      out[length++] = '%';
      out[length++] = HEX_DIGITS[c >> 4];
      out[length++] = HEX_DIGITS[c & 15];
    }
  }
  return length;
}
static_assert(BUFFER_BYTES >= 3 * MAX_REFRESH + sizeof("grant_type=refresh_token&refresh_token="));

class Https {
 public:
  explicit Https(Result &diagnostics) : diagnostics_(diagnostics) {}
  ~Https() { if (client_) esp_http_client_cleanup(client_); }

  esp_err_t begin(Dns &dns, const char *path, const char *query, const char *type, int64_t deadline,
                  int txBuffer = 512) {
    char address[16];
    const auto resolved = addressText(dns, address, std::min(deadline, esp_timer_get_time() + DNS_LIMIT_US));
    if (resolved != ESP_OK) return resolved;
    esp_http_client_config_t config{};
    config.host = address;
    config.port = 443;
    config.path = path;
    config.query = query;
    config.transport_type = HTTP_TRANSPORT_OVER_SSL;
    config.method = HTTP_METHOD_POST;
    config.common_name = dns.host;
    config.crt_bundle_attach = esp_crt_bundle_attach;
    config.timeout_ms = CONNECT_TIMEOUT_MS;
    config.buffer_size = 1024;
    config.buffer_size_tx = txBuffer;
    config.disable_auto_redirect = true;
    client_ = esp_http_client_init(&config);
    if (!client_) return ESP_ERR_NO_MEM;
    if (esp_http_client_set_header(client_, "Host", dns.host) != ESP_OK ||
        esp_http_client_set_header(client_, "Content-Type", type) != ESP_OK ||
        esp_http_client_set_header(client_, "Accept-Encoding", "identity") != ESP_OK)
      return ESP_ERR_NO_MEM;
    return ESP_OK;
  }

  esp_err_t authorize(const char *bearer) {
    return esp_http_client_set_header(client_, "Authorization", bearer);
  }

  void close() {
    esp_http_client_close(client_);
    opened_ = false;
  }

  // The same bounded buffer holds the request first and then the response.
  esp_err_t post(char *body, size_t bytes, int64_t deadline) {
    diagnostics_.tlsError = diagnostics_.tlsDetail = diagnostics_.tlsFlags = diagnostics_.socketError = 0;
    if (!setTimeout(deadline, CONNECT_TIMEOUT_MS)) return ESP_ERR_TIMEOUT;
    // The installed SDK needs two 16 KiB TLS buffers, plus x509 and transport
    // allocations. Keep additional memory available for the local controller.
    if (!opened_ && (heap_caps_get_free_size(HEAP_CAPS) < 50000 ||
                     heap_caps_get_largest_free_block(HEAP_CAPS) < 17000)) return ESP_ERR_NO_MEM;
    auto error = esp_http_client_open(client_, bytes);
    if (error != ESP_OK) return transportError(error);
    opened_ = true;
    for (size_t sent = 0; sent < bytes;) {
      if (!setTimeout(deadline)) return ESP_ERR_TIMEOUT;
      const int written = esp_http_client_write(client_, body + sent, std::min<size_t>(512, bytes - sent));
      if (written <= 0) return transportError(ESP_ERR_HTTP_WRITE_DATA);
      sent += written;
    }
    if (!setTimeout(deadline)) return ESP_ERR_TIMEOUT;
    const int64_t declared = esp_http_client_fetch_headers(client_);
    if (declared < 0) return transportError(ESP_ERR_HTTP_FETCH_HEADER);
    const int code = esp_http_client_get_status_code(client_);
    if (code != 200) {
      // Keep diagnostics numeric, with HTTP errors distinguishable from esp_err_t.
      return code >= 100 && code <= 599 ? -code : ESP_ERR_INVALID_RESPONSE;
    }
    if (declared >= BUFFER_BYTES) return ESP_ERR_INVALID_SIZE;
    size_t received = 0;
    while (received < BUFFER_BYTES - 1) {
      if (!setTimeout(deadline)) return ESP_ERR_TIMEOUT;
      const int read = esp_http_client_read(client_, body + received, std::min<size_t>(512, BUFFER_BYTES - 1 - received));
      if (read < 0) return transportError(ESP_ERR_HTTP_FETCH_HEADER);
      if (read == 0) break;
      received += read;
    }
    if (!received || !esp_http_client_is_complete_data_received(client_)) return ESP_ERR_INVALID_RESPONSE;
    if (esp_timer_get_time() >= deadline) return ESP_ERR_TIMEOUT;
    body[received] = '\0';
    return ESP_OK;
  }

 private:
  esp_err_t transportError(esp_err_t error) {
    int detail = 0, flags = 0;
    diagnostics_.socketError = esp_http_client_get_errno(client_);
    diagnostics_.tlsError = esp_http_client_get_and_clear_last_tls_error(client_, &detail, &flags);
    diagnostics_.tlsDetail = detail;
    diagnostics_.tlsFlags = flags;
    return error;
  }

  bool setTimeout(int64_t deadline, int limit = IO_TIMEOUT_MS) {
    const int64_t remaining = deadline - esp_timer_get_time();
    if (remaining < 1000) return false;
    return esp_http_client_set_timeout_ms(client_, std::min<int64_t>(limit, remaining / 1000)) == ESP_OK;
  }

  Result &diagnostics_;
  esp_http_client_handle_t client_ = nullptr;
  bool opened_ = false;
};

bool retryable(esp_err_t error) {
  switch (error) {
    case ESP_ERR_HTTP_CONNECT:
    case ESP_ERR_HTTP_CONNECTING:
    case ESP_ERR_HTTP_CONNECTION_CLOSED:
    case ESP_ERR_HTTP_WRITE_DATA:
    case ESP_ERR_HTTP_FETCH_HEADER:
    case ESP_ERR_HTTP_READ_TIMEOUT:
    case ESP_ERR_INVALID_RESPONSE:
    case ESP_ERR_TIMEOUT:
    case -502:
    case -503:
    case -504:
      return true;
    default:
      return false;
  }
}

template<class Serialize>
esp_err_t postWithRetry(Https &target, char *body, int64_t deadline, Serialize serialize) {
  constexpr unsigned ATTEMPTS = 3;
  for (unsigned attempt = 1;; ++attempt) {
    // Reads reuse the request buffer, including after a partially received reply.
    const size_t bytes = serialize();
    if (!bytes) return ESP_ERR_INVALID_SIZE;
    const auto error = target.post(body, bytes, deadline);
    if (!retryable(error) || attempt == ATTEMPTS || esp_timer_get_time() >= deadline) return error;
    target.close();
    vTaskDelay(pdMS_TO_TICKS(200 * attempt));
  }
}

using Json = std::unique_ptr<cJSON, decltype(&cJSON_Delete)>;

esp_err_t authorize(Buffers &buffers, int64_t deadline, Result &diagnostics) {
  std::unique_ptr<Refresh> refresh{new (std::nothrow) Refresh};
  if (!refresh) return ESP_ERR_NO_MEM;
  aqua::Sha256 hash;
  hash.update(cloudconfig::projectId, sizeof(cloudconfig::projectId));
  hash.update(cloudconfig::refreshToken, sizeof(cloudconfig::refreshToken));
  hash.finish(refresh->seed);
  Preferences storage;
  const bool storageReady = storage.begin("aqua-cloud", false);
  uint8_t seed[aqua::Sha256::DIGEST];
  std::memcpy(seed, refresh->seed, sizeof(seed));
  const size_t length = storageReady ? storage.getBytesLength("refresh") : 0;
  if (length != sizeof(Refresh) || storage.getBytes("refresh", refresh.get(), sizeof(Refresh)) != sizeof(Refresh) ||
      std::memcmp(refresh->seed, seed, sizeof(seed)) || !validRefresh(refresh->token)) {
    std::memcpy(refresh->seed, seed, sizeof(seed));
    std::memcpy(refresh->token, cloudconfig::refreshToken, sizeof(cloudconfig::refreshToken));
  }
  if (!validRefresh(refresh->token)) return ESP_ERR_INVALID_ARG;

  char query[133];
  const int queryBytes = std::snprintf(query, sizeof(query), "key=%s", cloudconfig::apiKey);
  if (queryBytes <= 0 || static_cast<size_t>(queryBytes) >= sizeof(query)) return ESP_ERR_INVALID_ARG;
  {
    Https token(diagnostics);
    auto error = token.begin(tokenDns, "/v1/token", query, "application/x-www-form-urlencoded", deadline);
    if (error == ESP_OK)
      error = postWithRetry(token, buffers.body, deadline, [&] { return buildRefreshBody(buffers.body, refresh->token); });
    if (error != ESP_OK) return error;
  }  // Close the auth socket before starting the db TLS connection.
  Json reply(cJSON_ParseWithOpts(buffers.body, nullptr, true), cJSON_Delete);
  const cJSON *id = cJSON_GetObjectItemCaseSensitive(reply.get(), "id_token");
  const cJSON *rotated = cJSON_GetObjectItemCaseSensitive(reply.get(), "refresh_token");
  if (!cJSON_IsString(id) || !validIdToken(id->valuestring) ||
      !cJSON_IsString(rotated) || !validRefresh(rotated->valuestring)) return ESP_ERR_INVALID_RESPONSE;
  if (std::strcmp(refresh->token, rotated->valuestring) != 0) {
    eraseSecret(refresh->token, sizeof(refresh->token));
    std::memcpy(refresh->token, rotated->valuestring, std::strlen(rotated->valuestring) + 1);
    // Token and original credential fingerprint live in a single atomic NVS blob.
    // A newly provisioned seed will ignore a previously rotated token.
    if (!storageReady || storage.putBytes("refresh", refresh.get(), sizeof(Refresh)) != sizeof(Refresh))
      return ESP_ERR_INVALID_STATE;
  }
  // Allocate only after token TLS has closed, and size this to the actual JWT.
  buffers.bearerBytes = sizeof("Bearer ") + std::strlen(id->valuestring);
  buffers.bearer.reset(new (std::nothrow) char[buffers.bearerBytes]);
  if (!buffers.bearer) return ESP_ERR_NO_MEM;
  std::snprintf(buffers.bearer.get(), buffers.bearerBytes, "Bearer %s", id->valuestring);
  eraseSecret(buffers.body, sizeof(buffers.body));
  return ESP_OK;
}

size_t buildCommit(char *out, const aqua::history::Record *rows, size_t count) {
  constexpr char START[] = "{\"writes\":[";
  std::memcpy(out, START, sizeof(START) - 1);
  size_t used = sizeof(START) - 1;
  for (size_t i = 0; i < count; ++i) {
    const auto &row = rows[i];
    const int wrote = std::snprintf(out + used, BUFFER_BYTES - used,
        "%s{\"update\":{\"name\":\"projects/%s/databases/(default)/documents/aqualightTerrariumMeasurements/%lu\","
        "\"fields\":{\"windowStart\":{\"integerValue\":\"%lu\"},\"temperatureC\":{\"doubleValue\":%.3f},"
        "\"humidityPct\":{\"doubleValue\":%.3f},\"sampleCount\":{\"integerValue\":\"%lu\"}}},"
        "\"updateTransforms\":[{\"fieldPath\":\"uploadedAt\",\"setToServerValue\":\"REQUEST_TIME\"}]}",
        i ? "," : "", cloudconfig::projectId, static_cast<unsigned long>(row.start),
        static_cast<unsigned long>(row.start), row.temperatureMean, row.humidityMean, static_cast<unsigned long>(row.count));
    if (wrote < 0 || static_cast<size_t>(wrote) >= BUFFER_BYTES - used - 2) return 0;
    used += wrote;
  }
  std::memcpy(out + used, "]}", 2);
  return used + 2;
}

bool confirmed(const char *body, size_t count) {
  Json reply(cJSON_ParseWithOpts(body, nullptr, true), cJSON_Delete);
  const cJSON *writes = cJSON_GetObjectItemCaseSensitive(reply.get(), "writeResults");
  const cJSON *commitTime = cJSON_GetObjectItemCaseSensitive(reply.get(), "commitTime");
  if (!cJSON_IsString(commitTime) || !*commitTime->valuestring || !cJSON_IsArray(writes) ||
      cJSON_GetArraySize(writes) != static_cast<int>(count)) return false;
  for (const cJSON *write = writes->child; write; write = write->next)
    if (!cJSON_IsObject(write)) return false;
  return true;
}

void advance(size_t count) {
  portENTER_CRITICAL(&resultMux);
  result.acknowledged += count;
  portEXIT_CRITICAL(&resultMux);
}

esp_err_t upload(const aqua::history::Record *rows, size_t count, Result &diagnostics) {
  const int64_t deadline = esp_timer_get_time() + WINDOW_US;
  const auto now = std::time(nullptr);
  if (now < static_cast<time_t>(FIRST_EPOCH) || now >= static_cast<time_t>(AFTER_LAST_EPOCH))
    return ESP_ERR_INVALID_STATE;
  for (size_t i = 0; i < count; ++i) {
    const auto &row = rows[i];
    if (!aqua::history::valid(row) || row.start < FIRST_EPOCH || row.start >= AFTER_LAST_EPOCH ||
        row.temperatureMean < -50 || row.temperatureMean > 100 || row.humidityMean < 0 ||
        row.humidityMean > 100 || (i && row.start <= rows[i - 1].start)) return ESP_ERR_INVALID_ARG;
  }
  std::unique_ptr<Buffers> buffers{new (std::nothrow) Buffers};
  if (!buffers) return ESP_ERR_NO_MEM;
  // The SDK's debug level would print raw HTTP headers, including Authorization.
  esp_log_level_set("HTTP_CLIENT", ESP_LOG_WARN);
  queueDns(tokenDns);
  queueDns(firestoreDns);
  diagnostics.stage = 1;
  auto error = authorize(*buffers, deadline, diagnostics);
  if (error != ESP_OK) return error;
  diagnostics.stage = 2;
  char path[90];
  const int pathBytes = std::snprintf(path, sizeof(path), "/v1/projects/%s/databases/(default)/documents:commit", projectId());
  if (pathBytes <= 0 || static_cast<size_t>(pathBytes) >= sizeof(path)) return ESP_ERR_INVALID_ARG;
  Https firestore(diagnostics);
  // The SDK sends each header as a unit, so size the buffer to the token.
  const int txBuffer = buffers->bearerBytes + 511;
  error = firestore.begin(firestoreDns, path, nullptr, "application/json", deadline, txBuffer);
  if (error != ESP_OK) return error;
  error = firestore.authorize(buffers->bearer.get());
  if (error != ESP_OK) return error;
  for (size_t offset = 0; offset < count;) {
    const size_t batch = std::min(BATCH_ROWS, count - offset);
    // Repeating a commit overwrites exactly the same deterministic document IDs.
    error = postWithRetry(firestore, buffers->body, deadline, [&] { return buildCommit(buffers->body, rows + offset, batch); });
    if (error != ESP_OK) return error;
    if (!confirmed(buffers->body, batch)) return ESP_ERR_INVALID_RESPONSE;
    advance(batch);
    offset += batch;
  }
  return ESP_OK;
}

void finish(esp_err_t error, const Result &diagnostics = {}) {
  portENTER_CRITICAL(&resultMux);
  pendingRows = nullptr;
  pendingCount = 0;
  result.error = error;
  result.stage = diagnostics.stage;
  result.tlsError = diagnostics.tlsError;
  result.tlsDetail = diagnostics.tlsDetail;
  result.tlsFlags = diagnostics.tlsFlags;
  result.socketError = diagnostics.socketError;
  result.phase = error == ESP_OK ? Phase::Completed : Phase::Failed;
  portEXIT_CRITICAL(&resultMux);
}

void worker(void *) {
  Result diagnostics;
  const auto error = upload(pendingRows, pendingCount, diagnostics);
  // All temporary TLS, HTTP, and body buffers have been released.
  finish(error, diagnostics);
  vTaskDelete(nullptr);
}

}  // namespace

bool configured() {
  return *cloudconfig::projectId && *cloudconfig::apiKey && *cloudconfig::refreshToken &&
      *cloudconfig::tokenHost && *cloudconfig::firestoreHost;
}
const char *projectId() { return cloudconfig::projectId; }

bool start(const aqua::history::Record *rows, size_t count) {
  if (!configured() || !rows || !count || count > MAX_ROWS) return false;
  portENTER_CRITICAL(&resultMux);
  const bool available = result.phase != Phase::Running;
  if (available) {
    pendingRows = rows;
    pendingCount = count;
    result = {Phase::Running, 0, 0};
  }
  portEXIT_CRITICAL(&resultMux);
  if (!available) return false;
  if (xTaskCreate(worker, "cloud-upload", WORKER_STACK_BYTES, nullptr, tskIDLE_PRIORITY + 1, nullptr) == pdPASS)
    return true;
  finish(ESP_ERR_NO_MEM);
  return false;
}

Result status() {
  portENTER_CRITICAL(&resultMux);
  const Result copy = result;
  portEXIT_CRITICAL(&resultMux);
  return copy;
}

}  // namespace cloudupload
#endif
