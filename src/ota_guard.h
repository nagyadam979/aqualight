#pragma once

namespace ledota {
// Boot-time rollback validation and the shared flash lock for local OTA.
// Firmware arrives only over USB or ArduinoOTA; there is no network update.
void begin();
// Call from the main loop. While the new image is unconfirmed, it is marked
// valid after a stable healthy period, or rolled back at the deadline.
void poll(bool applicationHealthy);
// Protect the complete ArduinoOTA.handle() call with this shared flash mutex.
// Refused while an unconfirmed image still needs its previous slot as rollback.
bool tryLock();
void unlock();
bool busy();
}  // namespace ledota
