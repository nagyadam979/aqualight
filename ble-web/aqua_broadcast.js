/* AquaLight status broadcast (src/ble_broadcast.h, format 1): decoding and a
 * passive watcher. Nothing here connects to a lamp, so it cannot take the
 * lamp's single connection slot; the lamp does not advertise while a phone is
 * connected to it. The watcher needs a device the user picked once
 * (requestDevice) and BluetoothDevice.watchAdvertisements().
 */
(function (root) {
  'use strict';
  const SERVICE = 'a9f00001-7e2a-4d76-9c43-819d9b3b6a10';
  const COMPANY_ID = 0xFFFF, PAYLOAD = 12;
  const MODES = ['off', 'manual', 'auto', 'unknown'];
  const FLAG_HINT = 'A hirdetések figyeléséhez a Chrome-ban be kell kapcsolni: chrome://flags/#enable-experimental-web-platform-features → Enabled, majd a Chrome újraindítása.';

  // `data` is the manufacturer data WITHOUT the 2-byte company ID (Web Bluetooth
  // keys it by company ID), as a DataView or Uint8Array. Returns null if invalid.
  function decode(data) {
    if (!data) return null;
    const bytes = data instanceof Uint8Array ? data :
      new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
    if (bytes.length !== PAYLOAD || bytes[0] !== 1 || bytes[8] > 100 || bytes[9] > 100) return null;
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const flags = bytes[1], temperature = view.getInt16(4, true), humidity = view.getUint16(6, true);
    return Object.freeze({
      clockValid: !!(flags & 1), sensorOk: !!(flags & 2), pwmOk: !!(flags & 4), storageOk: !!(flags & 8),
      mode: MODES[(flags >> 4) & 3],
      uptimeSec: view.getUint16(2, true),
      temperature: temperature === -32768 ? null : temperature / 100,
      humidity: humidity === 0xFFFF ? null : humidity / 100,
      warm: bytes[8], cool: bytes[9],
      sensorAgeSec: bytes[10] === 255 ? null : bytes[10],
      chipTemperature: bytes[11] === 255 ? null : bytes[11] - 40
    });
  }

  class BroadcastWatcher extends EventTarget {
    // namePrefix tells the two lamps apart: "AquaTerrarium" / "Aqua szalag".
    constructor(options) {
      super();
      this.namePrefix = options.namePrefix;
      this.bluetooth = options.bluetooth || (root.navigator && root.navigator.bluetooth);
      this.now = options.now || (() => Date.now());
      this.device = null; this.last = null; this.watching = false; this.lastError = '';
      // watchAdvertisements() is still behind chrome://flags/#enable-experimental-web-platform-features.
      const proto = root.BluetoothDevice && root.BluetoothDevice.prototype;
      this.canWatch = options.canWatch !== undefined ? options.canWatch : !!(proto && typeof proto.watchAdvertisements === 'function');
      this.onAdvertisement = event => this.receive(event);
    }
    get supported() { return !!(this.bluetooth && typeof this.bluetooth.requestDevice === 'function'); }
    emit(type) { this.dispatchEvent(new Event(type)); }

    // Must run inside a user gesture (button click).
    // all: list every nearby device (diagnostic / workaround for an empty filtered list).
    async choose(all = false) {
      if (!this.supported) throw new Error('Ehhez Android Chrome és HTTPS-en megnyitott oldal szükséges.');
      if (!this.canWatch) throw new Error(FLAG_HINT);
      let device;
      try {
        device = await this.bluetooth.requestDevice(all
        ? {acceptAllDevices: true, optionalManufacturerData: [COMPANY_ID]}
          : {filters: [{services: [SERVICE], namePrefix: this.namePrefix}], optionalManufacturerData: [COMPANY_ID]});
        await this.attach(device);
        this.lastError = '';
      } catch (error) {
        if (!error || error.name !== 'NotFoundError') { this.lastError = (error && error.message) || 'A figyelés nem indult el.'; this.emit('state'); }
        throw error;
      }
    }

    // Devices the user already picked on an earlier visit (where the browser allows it).
    async resume() {
      if (!this.bluetooth || typeof this.bluetooth.getDevices !== 'function') return false;
      let devices;
      try { devices = await this.bluetooth.getDevices(); } catch { return false; }
      const device = (devices || []).find(d => typeof d.name === 'string' && d.name.startsWith(this.namePrefix));
      if (!device || !this.canWatch) return false;
      try { await this.attach(device); return true; } catch { return false; }
    }

    async attach(device) {
      if (typeof device.watchAdvertisements !== 'function')
        throw new Error('Ez a böngésző nem tudja figyelni a Bluetooth-hirdetéseket.');
      this.detach();
      this.device = device;
      device.addEventListener('advertisementreceived', this.onAdvertisement);
      try { await device.watchAdvertisements(); }
      catch (error) { this.detach(); throw error; }
      this.watching = true; this.emit('state');
    }

    detach() {
      if (this.device) this.device.removeEventListener('advertisementreceived', this.onAdvertisement);
      this.device = null; this.watching = false;
    }
    stop() {
      const device = this.device;
      this.detach();
      try { if (device && typeof device.unwatchAdvertisements === 'function') device.unwatchAdvertisements(); } catch { /* Already stopped. */ }
      this.emit('state');
    }

    receive(event) {
      const data = event.manufacturerData && event.manufacturerData.get(COMPANY_ID);
      const status = decode(data);
      if (!status) return;
      this.last = Object.freeze({status, rssi: Number.isFinite(event.rssi) ? event.rssi : null, at: this.now(),
        name: typeof event.name === 'string' ? event.name : (this.device && this.device.name) || ''});
      this.emit('update');
    }

    // Seconds since the last packet, or null if none arrived yet.
    ageSeconds() { return this.last ? Math.max(0, Math.round((this.now() - this.last.at) / 1000)) : null; }
  }

  root.AquaBroadcast = {SERVICE, COMPANY_ID, FLAG_HINT, decode, BroadcastWatcher};
  if (typeof module !== 'undefined' && module.exports) module.exports = root.AquaBroadcast;
})(typeof window !== 'undefined' ? window : globalThis);
