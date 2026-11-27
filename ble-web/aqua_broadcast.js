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
  const PERSISTENCE_HINT = 'A tartós Bluetooth-engedélyhez a Chrome-ban állítsd Enabled értékre a chrome://flags/#enable-web-bluetooth-new-permissions-backend beállítást, majd indítsd újra a böngészőt.';
  const FLAG_HINT = 'A hirdetésekhez a Chrome-ban engedélyezd a chrome://flags/#enable-experimental-web-platform-features beállítást. ' + PERSISTENCE_HINT;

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
      this.bluetooth = options.bluetooth === undefined ? root.navigator?.bluetooth : options.bluetooth;
      this.now = options.now || (() => Date.now());
      this.device = null; this.last = null; this.attached = false; this.lastError = '';
      this.operation = null; this.subscription = null;
      this.selectionKey = 'aqualight-broadcast-device:' + this.namePrefix;
      this.savedId = null;
      try {
        this.storage = options.storage === undefined ? root.window?.localStorage : options.storage;
        this.savedId = this.storage?.getItem(this.selectionKey) || null;
      } catch { /* The browser can restrict local storage. */ }
      const proto = root.BluetoothDevice && root.BluetoothDevice.prototype;
      this.canWatch = options.canWatch !== undefined ? options.canWatch : !!(proto && typeof proto.watchAdvertisements === 'function');
      this.onAdvertisement = event => this.receive(event);
    }
    get supported() { return !!(this.bluetooth && typeof this.bluetooth.requestDevice === 'function'); }
    get canResume() { return !!(this.bluetooth && typeof this.bluetooth.getDevices === 'function'); }
    get watching() { return this.attached && this.device?.watchingAdvertisements !== false; }
    get scanStopped() { return this.attached && !this.watching; }
    get restoring() { return this.operation?.type === 'resume'; }
    get choosing() { return this.operation?.type === 'choose'; }
    emit(type) { this.dispatchEvent(new Event(type)); }
    matches(device) { return typeof device?.name === 'string' && device.name.startsWith(this.namePrefix); }

    remember(device) {
      if (typeof device.id !== 'string' || !device.id) return;
      this.savedId = device.id;
      try { this.storage?.setItem(this.selectionKey, this.savedId); } catch { /* Storage is optional. */ }
    }

    // Must run inside a user gesture (button click).
    // all: list every nearby device (diagnostic / workaround for an empty filtered list).
    async choose(all = false) {
      if (!this.supported) throw new Error('Ehhez Android Chrome és HTTPS-en megnyitott oldal szükséges.');
      if (!this.canWatch) throw new Error(FLAG_HINT);
      if (this.choosing) return;
      const operation = {type: 'choose'};
      this.operation = operation;
      this.emit('state');
      try {
        const device = await this.bluetooth.requestDevice(all
          ? {acceptAllDevices: true, optionalServices: [SERVICE], optionalManufacturerData: [COMPANY_ID]}
          : {filters: [{services: [SERVICE], namePrefix: this.namePrefix}], optionalManufacturerData: [COMPANY_ID]});
        if (this.operation !== operation) return;
        if (!this.matches(device) && (all || device.name)) throw new Error('Ehhez a kártyához ezt a lámpát válaszd: ' + this.namePrefix + '.');
        this.remember(device);
        this.lastError = '';
        await this.attach(device);
      } catch (error) {
        if (this.operation === operation && error?.name !== 'NotFoundError')
          this.lastError = error?.message || 'A figyelés nem indult el.';
        throw error;
      } finally {
        if (this.operation === operation) { this.operation = null; this.emit('state'); }
      }
    }

    // Devices the user already picked on an earlier visit (where the browser allows it).
    async resume(getPermitted = () => this.bluetooth.getDevices()) {
      if (this.watching) return true;
      if (!this.canWatch || this.operation || (!this.device && !this.canResume)) return false;
      const operation = {type: 'resume'};
      this.operation = operation;
      this.emit('state');
      try {
        const allowed = this.canResume ? await getPermitted() : [this.device];
        if (this.operation !== operation) return false;
        const device = this.savedId
          ? allowed.find(item => item.id === this.savedId)
          : allowed.find(item => this.matches(item));
        if (!device) {
          if (!allowed.length) this.lastError = 'A Chrome nem adott vissza mentett Bluetooth-engedélyt ehhez a webcímhez.';
          else if (this.savedId && allowed.some(item => this.matches(item)))
            this.lastError = 'A Chrome azonos nevű eszközt adott vissza másik azonosítóval. Válaszd ki újra a lámpát.';
          else this.lastError = 'A Chrome engedélyei között ez a lámpa nem szerepel.';
          return false;
        }
        this.lastError = '';
        this.remember(device);
        return await this.attach(device);
      } catch (error) {
        if (this.operation === operation) this.lastError = error?.message || 'A figyelés nem indult el.';
        return false;
      } finally {
        if (this.operation === operation) { this.operation = null; this.emit('state'); }
      }
    }

    async attach(device) {
      if (typeof device.watchAdvertisements !== 'function')
        throw new Error('Ez a böngésző nem tudja figyelni a Bluetooth-hirdetéseket.');
      this.detach();
      if (this.device !== device && (!device.id || this.device?.id !== device.id)) this.last = null;
      this.device = device;
      const subscription = new AbortController();
      this.subscription = subscription;
      device.addEventListener('advertisementreceived', this.onAdvertisement);
      try { await device.watchAdvertisements({signal: subscription.signal}); }
      catch (error) {
        if (this.subscription !== subscription) return false;
        this.detach();
        throw error;
      }
      if (this.subscription !== subscription) return false;
      this.attached = true;
      this.emit('state');
      return true;
    }

    detach() {
      if (!this.subscription) return;
      this.device.removeEventListener('advertisementreceived', this.onAdvertisement);
      this.subscription.abort();
      this.subscription = null;
      this.attached = false;
    }
    pause() {
      if (this.restoring) this.operation = null;
      this.detach();
      this.emit('state');
    }
    stop() {
      this.operation = null;
      this.detach();
      this.device = null; this.last = null;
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

  root.AquaBroadcast = {SERVICE, COMPANY_ID, FLAG_HINT, PERSISTENCE_HINT, decode, BroadcastWatcher};
  if (typeof module !== 'undefined' && module.exports) module.exports = root.AquaBroadcast;
})(typeof window !== 'undefined' ? window : globalThis);
