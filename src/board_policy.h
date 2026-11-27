#pragma once

#include <cstdint>

namespace aqua {

// The caller has already validated the peer epoch and authenticated its frame.
// The gateway only borrows a peer clock while its own clock is invalid. The
// slave follows the gateway, with a small tolerance to avoid repeated jumps.
inline bool shouldAdoptPeerClock(bool master, bool localValid, int64_t current, int64_t target) {
  return !localValid || (!master && (current > target + 2 || current < target - 2));
}

class MaintenanceButtonPolicy {
 public:
  bool tick(uint32_t now, bool pressed) {
    if (!pressed) { held_ = false; fired_ = false; return false; }
    if (!held_) { held_ = true; started_ = now; }
    if (!fired_ && static_cast<uint32_t>(now - started_) >= 3000) {
      fired_ = true;
      return true;
    }
    return false;
  }
 private:
  bool held_ = false, fired_ = false;
  uint32_t started_ = 0;
};

// When the gateway keeps its router connection up. The radio is shared with
// ESP-NOW and BLE, so staying associated all day only adds heat. Wi-Fi is
// wanted (a) for a maintenance window after boot and after a phone request,
// extended while an upload or similar activity is in progress, (b) whenever the
// wall clock is not set, to reach NTP, and (c) for a short re-sync window once
// a day. Everything else (ESP-NOW, BLE, lighting) never depends on it.
class StaWindowPolicy {
 public:
  static constexpr uint32_t MAINTENANCE_MS = 600000;      // 10 min
  static constexpr uint32_t SYNC_INTERVAL_MS = 86400000;  // 24 h between NTP re-syncs
  static constexpr uint32_t SYNC_WINDOW_MS = 180000;      // 3 min to complete one
  static constexpr uint32_t SYNC_RETRY_MS = 3600000;      // 1 h before retrying a missed re-sync

  // The boot window opens the same maintenance window as a phone request.
  void begin(uint32_t now) {
    lastSync_ = now; syncing_ = false; haveSeenNtp_ = false; openMaintenance(now);
  }
  void openMaintenance(uint32_t now) { maintenance_ = true; openedAt_ = now; }
  // `ntpSyncedAt` is the millis() of the latest NTP sync, 0 if none yet.
  bool wanted(uint32_t now, bool clockValid, bool busy, uint32_t ntpSyncedAt) {
    if (ntpSyncedAt && (!haveSeenNtp_ || ntpSyncedAt != seenNtp_)) {
      haveSeenNtp_ = true; seenNtp_ = ntpSyncedAt; lastSync_ = now; syncing_ = false;
    }
    if (maintenance_) {
      if (busy) openedAt_ = now;
      if (static_cast<uint32_t>(now - openedAt_) < MAINTENANCE_MS) return true;
      maintenance_ = false;
    }
    if (!clockValid) return true;
    if (!syncing_ && static_cast<uint32_t>(now - lastSync_) >= SYNC_INTERVAL_MS) { syncing_ = true; syncStarted_ = now; }
    if (syncing_ && static_cast<uint32_t>(now - syncStarted_) >= SYNC_WINDOW_MS) {
      syncing_ = false;
      lastSync_ = now - (SYNC_INTERVAL_MS - SYNC_RETRY_MS);  // Missed it: try again in an hour.
    }
    return syncing_;
  }
  // Seconds left of the maintenance window, 0 if none. Call after wanted().
  uint32_t maintenanceRemainingSeconds(uint32_t now) const {
    if (!maintenance_) return 0;
    const uint32_t elapsed = static_cast<uint32_t>(now - openedAt_);
    return elapsed >= MAINTENANCE_MS ? 0 : (MAINTENANCE_MS - elapsed + 999) / 1000;
  }
 private:
  bool maintenance_ = false, syncing_ = false, haveSeenNtp_ = false;
  uint32_t openedAt_ = 0, syncStarted_ = 0, lastSync_ = 0, seenNtp_ = 0;
};

// Cloud telemetry adds an independent bounded Wi-Fi opportunity at boot and
// once per elapsed hour. Success, failure and expiration all keep the same
// hourly cadence. Maintenance/NTP remain independent.
class CloudStaWindowPolicy {
 public:
  static constexpr uint32_t INTERVAL_MS = 3600000;
  static constexpr uint32_t WINDOW_MS = 80000;
  static constexpr uint32_t WORKER_RESERVE_MS = 55000;
  static constexpr uint32_t CONNECTION_SETTLE_MS = 4000;

  bool wanted(uint32_t now, bool enabled) {
    if (!enabled) { open_ = false; return false; }
    const auto elapsed = static_cast<uint32_t>(now - openedAt_);
    if (!started_ || elapsed >= INTERVAL_MS) {
      started_ = open_ = true; openedAt_ = now;
    } else if (elapsed >= WINDOW_MS) open_ = false;
    return open_;
  }

  bool canStart(uint32_t now) const {
    return open_ && static_cast<uint32_t>(now - openedAt_) <= WINDOW_MS - WORKER_RESERVE_MS;
  }

  void finish() { open_ = false; }

 private:
  bool started_ = false, open_ = false;
  uint32_t openedAt_ = 0;
};

// All time comparisons are wrap-safe elapsed times, never waits.
class SlaveAccessPointPolicy {
 public:
  static constexpr uint32_t FAILURE_GRACE_MS = 15000;
  static constexpr uint32_t RECOVERY_GRACE_MS = 30000;
  static constexpr uint32_t MAINTENANCE_MS = 600000;

  void force(uint32_t now) { forced_ = true; forcedAt_ = now; }
  bool maintenanceActive(uint32_t now) const {
    return forced_ && static_cast<uint32_t>(now - forcedAt_) < MAINTENANCE_MS;
  }

  bool desired(uint32_t now, bool masterOnline, bool masterNetworkConnected, unsigned clients) {
    const bool healthy = masterOnline && masterNetworkConnected;
    if (healthy != healthy_ || !observed_) {
      observed_ = true;
      healthy_ = healthy;
      changedAt_ = now;
    }
    if (forced_ && static_cast<uint32_t>(now - forcedAt_) >= MAINTENANCE_MS) forced_ = false;
    if (clients || forced_) return true;
    if (healthy) {
      if (static_cast<uint32_t>(now - changedAt_) >= RECOVERY_GRACE_MS) wasRequired_ = false;
      return wasRequired_;
    }
    if (static_cast<uint32_t>(now - changedAt_) >= FAILURE_GRACE_MS) wasRequired_ = true;
    return wasRequired_;
  }

 private:
  bool observed_ = false, healthy_ = false, forced_ = false, wasRequired_ = false;
  uint32_t changedAt_ = 0, forcedAt_ = 0;
};

class ChannelSearchPolicy {
 public:
  static constexpr uint32_t LOST_MS = 6000;
  static constexpr uint32_t DWELL_MS = 2300;
  // A client on the fallback hotspot holds the channel, but not forever: a phone
  // or laptop that remembers the hotspot can rejoin it on its own and would
  // otherwise keep the strip away from the gateway indefinitely.
  static constexpr uint32_t CLIENT_HOLD_MS = 600000;

  uint8_t next(uint32_t now, bool peerOnline, uint8_t current, unsigned apClients) {
    if (peerOnline) { lastStep_ = now; started_ = true; holding_ = false; return 0; }
    if (apClients) {
      if (!holding_) { holding_ = true; holdStart_ = now; }
      if (static_cast<uint32_t>(now - holdStart_) < CLIENT_HOLD_MS) { lastStep_ = now; started_ = true; return 0; }
    } else holding_ = false;
    if (!started_) { lastStep_ = now; started_ = true; return 0; }
    if (static_cast<uint32_t>(now - lastStep_) < DWELL_MS) return 0;
    lastStep_ = now;
    return current >= 13 || current < 1 ? 1 : static_cast<uint8_t>(current + 1);
  }

 private:
  bool started_ = false, holding_ = false;
  uint32_t lastStep_ = 0, holdStart_ = 0;
};

}  // namespace aqua
