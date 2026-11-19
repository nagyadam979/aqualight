#!/usr/bin/env python3
"""Check actual session cleanup with ESP32-faithful String capacity semantics."""
from pathlib import Path
import os
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
source = (ROOT / "src/bounded_web_server.cpp").read_text()
start = source.index("void BoundedWebServer::close(")
close = source[start:source.index("\nvoid BoundedWebServer::handleClient()", start)]
fixture = r'''
#include <cassert>
#include <cstdio>
#include <memory>
#include <string>
#include <utility>
// ESP32 WString::move keeps an existing buffer whenever its capacity fits the
// RHS length, including zero. copy(nullptr) instead calls invalidate/free.
// std::string supplies real allocated storage; explicit swap releases it.
class String {
 public:
  void reserve(size_t bytes) { text.reserve(bytes); }
  String& operator=(String&& other) {
    if (text.capacity() >= other.text.size()) text.assign(other.text);
    else text = std::move(other.text);
    std::string().swap(other.text);
    return *this;
  }
  String& operator=(const char* value) {
    if (!value) std::string().swap(text);
    else text = value;
    return *this;
  }
  size_t capacity() const { return text.capacity(); }
 private:
  std::string text;
};
struct NetworkClient { void stop() {} };
struct Request { void reset() {} };
class BoundedWebServer {
 public:
  struct Header { String name, value; };
  struct Session {
    NetworkClient client;
    bool active = true, responding = true, invalidHeaders = true;
    std::unique_ptr<Request> request;
    std::unique_ptr<int> stream;
    Header headers[8];
    size_t headerCount = 8;
    String responseHeader, ownedBody;
    const char* body = nullptr;
    size_t bodyLength = 0, headerSent = 0, bodySent = 0;
  };
  Session sessions_[4];
  int current_ = -1;
  void close(Session& s);
};
'''
checks = r'''
size_t buffers(const BoundedWebServer::Session& s) {
  size_t result = s.responseHeader.capacity() + s.ownedBody.capacity();
  for (const auto& header : s.headers) result += header.name.capacity() + header.value.capacity();
  return result;
}
int main() {
  String witness;
  const size_t emptyCapacity = witness.capacity();
  witness.reserve(4096);
  witness = String();
  assert(witness.capacity() >= 4096); // This is the original production failure.
  witness = static_cast<const char*>(nullptr);
  assert(witness.capacity() == emptyCapacity);

  BoundedWebServer server;
  const size_t baseline = buffers(server.sessions_[0]);
  for (unsigned repeat = 0; repeat < 20; ++repeat) {
    for (auto& s : server.sessions_) {
      s.responseHeader.reserve(768); s.ownedBody.reserve(4400);
      for (auto& header : s.headers) { header.name.reserve(64); header.value.reserve(256); }
      s.request.reset(new Request()); s.stream.reset(new int(1));
      s.body = "response"; s.bodyLength = s.headerSent = s.bodySent = 8;
      assert(buffers(s) >= baseline + 7000);
      server.close(s);
      assert(buffers(s) == baseline); // Every closed slot releases body/header allocations.
      assert(!s.request && !s.stream && !s.body);
      assert(!s.active && !s.responding && !s.invalidHeaders && !s.headerCount);
      assert(!s.bodyLength && !s.headerSent && !s.bodySent);
    }
  }
  // Preserve the active route's parser until dispatch has returned.
  auto& current = server.sessions_[0];
  server.current_ = 0; current.request.reset(new Request());
  server.close(current); assert(current.request);
  server.current_ = -1; server.close(current); assert(!current.request);
  std::puts("PASS HTTP cleanup: actual close releases all four slots' response/header capacity over 20 reuse cycles; active-route parser lifetime preserved");
}
'''
with tempfile.TemporaryDirectory(prefix="aqualight-http-cleanup-") as directory:
    cpp, binary = Path(directory) / "check.cpp", Path(directory) / "check"
    cpp.write_text(fixture + close + checks)
    subprocess.run([
        os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
        "-fsanitize=address,undefined", "-fno-omit-frame-pointer", str(cpp), "-o", str(binary),
    ], check=True)
    subprocess.run([str(binary)], check=True)
