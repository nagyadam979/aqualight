#pragma once

#include "sensor_history.h"

namespace aqua::history {

bool mount();
bool save(Record record);

// Cloud snapshots scan one LittleFS hour per owner poll. Only closed records
// from the existing 48-hour retention are read. The most recently closed
// window waits one more interval so its sampling queue entry can be saved.
class UploadRecords {
 public:
  static constexpr size_t CAPACITY = RETENTION_SECONDS / WINDOW_SECONDS;
  UploadRecords() = default;
  UploadRecords(uint32_t epoch, uint32_t acknowledgedThrough);
  bool done() const { return hour_ >= end_; }
  size_t capacity() const { return first_ < end_ ? (end_ - first_) / WINDOW_SECONDS : 0; }
  // Returns rows from this hour, zero for a gap/EOF, or -1 on read/space error.
  int readHour(Record *output, size_t capacity);

 private:
  uint32_t first_ = 0, end_ = 0, hour_ = 0;
};

struct Csv {
  // The upper and lower cutoffs are fixed for the lifetime of the HTTP response.
  explicit Csv(uint32_t epoch)
      : first(windowStart(epoch) - RETENTION_SECONDS), end(windowStart(epoch)), hour(hourStart(first)) {}
  int read(char *output, size_t capacity);

 private:
  uint32_t first, end, hour;
  bool headerSent = false;
};

}  // namespace aqua::history
