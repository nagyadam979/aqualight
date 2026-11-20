#!/usr/bin/env python3
"""Exercise the production peer HTTP relay's JSON lifetime and age semantics."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
source = (ROOT / "src/main.cpp").read_text()
start = source.index("void sendPeerState() {")
end = source.index("\nuint32_t cachedPeerRevision()", start)
production = source[start:end]

FIXTURE = r'''
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

struct cJSON { double valuedouble = 0; bool numeric = true; bool remote = false, online = false; unsigned age = 0; };
static cJSON state, sensorAge, transport;
static bool havePeerState = true, peerOnline = true, failTransport = false, failPrint = false;
static bool failParse = false;
static bool failMalloc = false, failAttach = false, failString = false, encodedAlive = false;
static int failAddAt = 0, addCalls = 0;
static bool transportAttached = false, transportAlive = false, stateTreeAlive = false, printedWithTree = false;
static int stateDeletes = 0, transportDeletes = 0;
static uint32_t nowMs = 0, peerStateAt = 0;
static size_t peerStateLength = 96;
static int responseStatus = 0;
static std::string responseBody;
static std::string responseError;

struct PeerState { size_t length() const { return peerStateLength; } };
static PeerState peerState;

struct String {
  std::string value;
  String(const char *p) : value(!failString && p ? p : "") {
    assert(!stateTreeAlive && "cJSON parse tree must be freed before the HTTP String copy");
  }
  size_t length() const { return value.size(); }
};

cJSON *parsePeerState() {
  if (!havePeerState || failParse) return nullptr;
  stateTreeAlive = true;
  return &state;
}
cJSON *cJSON_GetObjectItemCaseSensitive(cJSON *object, const char *name) {
  return object == &state && !std::strcmp(name, "sensorAgeSec") ? &sensorAge : nullptr;
}
bool cJSON_IsNumber(const cJSON *item) { return item && item->numeric; }
void cJSON_SetNumberValue(cJSON *item, double number) { item->valuedouble = number; }
cJSON *cJSON_CreateObject() {
  if (failTransport) return nullptr;
  transportAlive = true; return &transport;
}
cJSON *cJSON_AddBoolToObject(cJSON *object, const char *name, bool value) {
  if (++addCalls == failAddAt) return nullptr;
  if (!std::strcmp(name, "remote")) object->remote = value;
  else object->online = value;
  return object;
}
cJSON *cJSON_AddNumberToObject(cJSON *object, const char *, unsigned value) {
  if (++addCalls == failAddAt) return nullptr;
  object->age = value; return object;
}
void cJSON_DeleteItemFromObjectCaseSensitive(cJSON *, const char *) {
  if (transportAttached) { transportAttached = false; transportAlive = false; ++transportDeletes; }
}
bool cJSON_AddItemToObject(cJSON *, const char *, cJSON *) {
  if (failAttach) return false;
  transportAttached = true; return true;
}
bool cJSON_PrintPreallocated(cJSON *, char *buffer, int size, bool) {
  printedWithTree = stateTreeAlive;
  if (failPrint) return false;
  const std::string sensor = sensorAge.numeric ? std::to_string(static_cast<unsigned>(sensorAge.valuedouble)) : "null";
  const std::string text = "{\"sensorAgeSec\":" + sensor + ",\"transport\":{\"remote\":" +
      (transport.remote ? "true" : "false") + ",\"online\":" + (transport.online ? "true" : "false") +
      ",\"ageSec\":" + std::to_string(transport.age) + "}}";
  if (text.size() + 1 > static_cast<size_t>(size)) return false;
  std::memcpy(buffer, text.c_str(), text.size() + 1); return true;
}
void cJSON_Delete(cJSON *object) {
  if (object == &state) { assert(stateTreeAlive && "cJSON state tree deleted exactly once"); stateTreeAlive = false; ++stateDeletes; }
  else { assert(object == &transport && transportAlive); transportAlive = false; ++transportDeletes; }
  if (object == &state && transportAttached) { transportAttached = false; transportAlive = false; ++transportDeletes; }
  transportAttached = false;
}
void *testMalloc(size_t size) {
  assert(!encodedAlive); void *p = failMalloc ? nullptr : std::malloc(size);
  encodedAlive = p != nullptr; return p;
}
void testFree(void *p) { assert(encodedAlive); encodedAlive = false; std::free(p); }
uint32_t millis() { return nowMs; }
namespace boardlink { bool online(uint32_t) { return peerOnline; } }
void sendJson(int status, const String &body) {
  assert(!stateTreeAlive && !encodedAlive); responseStatus = status; responseBody = body.value;
}
void errorResponse(int status, const char *message) {
  assert(!stateTreeAlive && !encodedAlive); responseStatus = status; responseBody.clear(); responseError = message;
}
'''

TEST = r'''
int main() {
  sensorAge = cJSON{50, true}; peerStateAt = 3000; nowMs = 9000; peerOnline = true;
  sendPeerState();
  assert(printedWithTree && !stateTreeAlive && transportAttached == false);
  assert(responseStatus == 200);
  assert(responseBody == "{\"sensorAgeSec\":56,\"transport\":{\"remote\":true,\"online\":true,\"ageSec\":6}}");

  sensorAge = cJSON{0, false}; peerStateAt = 1000; nowMs = 21000; peerOnline = true;
  sendPeerState();
  assert(responseStatus == 200 && responseBody.find("\"sensorAgeSec\":null") != std::string::npos);
  assert(responseBody.find("\"online\":false,\"ageSec\":20") != std::string::npos);

  failTransport = true; sendPeerState();
  assert(responseStatus == 503 && !stateTreeAlive);
  failTransport = false; failPrint = true; sendPeerState();
  assert(responseStatus == 503 && !stateTreeAlive);
  failPrint = false; havePeerState = false; sendPeerState();
  assert(responseStatus == 503 && !stateTreeAlive && responseError.find("még nem küldött") != std::string::npos);
  havePeerState = true; failParse = true; sendPeerState();
  assert(responseStatus == 503 && !stateTreeAlive && responseError.find("feldolgozásához") != std::string::npos);
  failParse = false;
  havePeerState = true; failMalloc = true; sendPeerState();
  assert(responseStatus == 503 && !stateTreeAlive && !transportAlive);
  failMalloc = false; failAddAt = addCalls + 2; sendPeerState();
  assert(responseStatus == 503 && !stateTreeAlive && !transportAlive);
  failAddAt = 0; failAttach = true; sendPeerState();
  assert(responseStatus == 503 && !stateTreeAlive && !transportAlive);
  failAttach = false; failPrint = true; sendPeerState();
  assert(responseStatus == 503 && !stateTreeAlive && !transportAlive);
  failPrint = false; failString = true; sendPeerState();
  assert(responseStatus == 503 && responseBody.empty() && !stateTreeAlive && !encodedAlive);
  failString = false; sendPeerState();
  assert(responseStatus == 200 && !responseBody.empty());
  assert(stateDeletes > 0 && transportDeletes > 0);
  puts("PASS peer HTTP: preallocated JSON, allocation cleanup, no-state distinction and transport semantics");
}
'''

production = production.replace('std::malloc(encodedCapacity)', 'testMalloc(encodedCapacity)').replace('std::free(encoded)', 'testFree(encoded)')

with tempfile.TemporaryDirectory(prefix="aqualight-peer-http-") as directory:
    binary = Path(directory) / "peer-http"
    legacy_binary = Path(directory) / "peer-http-legacy"
    subprocess.run(["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-x", "c++", "-", "-o", str(binary)],
                   input=FIXTURE + production + TEST, text=True, check=True)
    subprocess.run([str(binary)], check=True)

    old_order = production.replace('  cJSON_Delete(state);\n  const size_t encodedLength', '  const size_t encodedLength').replace(
        '  const String body(encoded);', '  const String body(encoded);\n  cJSON_Delete(state);')
    assert old_order != production, "temporary legacy-order source transform must match the fixture"
    subprocess.run(["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-x", "c++", "-", "-o", str(legacy_binary)],
                   input=FIXTURE + old_order + TEST, text=True, check=True)
    legacy = subprocess.run([str(legacy_binary)], capture_output=True, text=True)
    assert legacy.returncode != 0 and "parse tree must be freed" in legacy.stderr
    print("PASS peer HTTP regression: legacy parse-tree lifetime fails at String copy")
