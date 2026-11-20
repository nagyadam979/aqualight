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
static bool transportAttached = false, stateTreeAlive = false, printedWithTree = false;
static uint32_t nowMs = 0, peerStateAt = 0;
static int responseStatus = 0;
static std::string responseBody;

struct String {
  std::string value;
  String(const char *p) : value(p ? p : "") {
    assert(!stateTreeAlive && "cJSON parse tree must be freed before the HTTP String copy");
  }
  size_t length() const { return value.size(); }
};

cJSON *parsePeerState() {
  if (!havePeerState) return nullptr;
  stateTreeAlive = true;
  return &state;
}
cJSON *cJSON_GetObjectItemCaseSensitive(cJSON *object, const char *name) {
  return object == &state && !std::strcmp(name, "sensorAgeSec") ? &sensorAge : nullptr;
}
bool cJSON_IsNumber(const cJSON *item) { return item && item->numeric; }
void cJSON_SetNumberValue(cJSON *item, double number) { item->valuedouble = number; }
cJSON *cJSON_CreateObject() { return failTransport ? nullptr : &transport; }
void cJSON_AddBoolToObject(cJSON *object, const char *name, bool value) {
  if (!std::strcmp(name, "remote")) object->remote = value;
  else object->online = value;
}
void cJSON_AddNumberToObject(cJSON *object, const char *, unsigned value) { object->age = value; }
void cJSON_DeleteItemFromObjectCaseSensitive(cJSON *, const char *) { transportAttached = false; }
void cJSON_AddItemToObject(cJSON *, const char *, cJSON *) { transportAttached = true; }
char *cJSON_PrintUnformatted(cJSON *) {
  printedWithTree = stateTreeAlive;
  if (failPrint) return nullptr;
  const std::string sensor = sensorAge.numeric ? std::to_string(static_cast<unsigned>(sensorAge.valuedouble)) : "null";
  const std::string text = "{\"sensorAgeSec\":" + sensor + ",\"transport\":{\"remote\":" +
      (transport.remote ? "true" : "false") + ",\"online\":" + (transport.online ? "true" : "false") +
      ",\"ageSec\":" + std::to_string(transport.age) + "}}";
  char *copy = static_cast<char *>(std::malloc(text.size() + 1));
  if (copy) std::memcpy(copy, text.c_str(), text.size() + 1);
  return copy;
}
void cJSON_Delete(cJSON *) { assert(stateTreeAlive && "cJSON state tree deleted exactly once"); stateTreeAlive = false; transportAttached = false; }
void cJSON_free(void *p) { std::free(p); }
uint32_t millis() { return nowMs; }
namespace boardlink { bool online(uint32_t) { return peerOnline; } }
void sendJson(int status, const String &body) {
  assert(!stateTreeAlive); responseStatus = status; responseBody = body.value;
}
void errorResponse(int status, const char *) { assert(!stateTreeAlive); responseStatus = status; }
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
  puts("PASS peer HTTP: parse tree released before body copies; sensor age/null and transport freshness preserved");
}
'''

with tempfile.TemporaryDirectory(prefix="aqualight-peer-http-") as directory:
    binary = Path(directory) / "peer-http"
    legacy_binary = Path(directory) / "peer-http-legacy"
    subprocess.run(["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-x", "c++", "-", "-o", str(binary)],
                   input=FIXTURE + production + TEST, text=True, check=True)
    subprocess.run([str(binary)], check=True)

    old_order = production.replace(
        '  char *encoded = cJSON_PrintUnformatted(state);\n  cJSON_Delete(state);\n'
        '  if (!encoded) { errorResponse(503, "Nincs elegendő memória az állapothoz."); return; }\n'
        '  sendJson(200, String(encoded));\n  cJSON_free(encoded);',
        '  char *encoded = cJSON_PrintUnformatted(state);\n'
        '  if (!encoded) { cJSON_Delete(state); errorResponse(503, "Nincs elegendő memória az állapothoz."); return; }\n'
        '  sendJson(200, String(encoded));\n  cJSON_free(encoded);\n  cJSON_Delete(state);')
    assert old_order != production, "temporary legacy-order source transform must match the fixture"
    subprocess.run(["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-x", "c++", "-", "-o", str(legacy_binary)],
                   input=FIXTURE + old_order + TEST, text=True, check=True)
    legacy = subprocess.run([str(legacy_binary)], capture_output=True, text=True)
    assert legacy.returncode != 0 and "parse tree must be freed" in legacy.stderr
    print("PASS peer HTTP regression: legacy parse-tree lifetime fails at String copy")
