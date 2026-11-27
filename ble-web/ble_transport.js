/* AquaLight BLE, protocol 2. No OS pairing: state reads are open, commands are
 * signed with HMAC-SHA256 under a 128-bit command key. The key is either typed
 * as 32 hex characters or derived from a short numeric PIN (PBKDF2, same
 * parameters as tools/generate_ble_config.py). Only the derived key is
 * persisted (localStorage of this origin), never the PIN; device state is not.
 * Browser API: https://developer.chrome.com/docs/capabilities/bluetooth
 */
(function (root) {
  'use strict';
  const UUIDS = Object.freeze({
    service: 'a9f00001-7e2a-4d76-9c43-819d9b3b6a10',
    rx: 'a9f00002-7e2a-4d76-9c43-819d9b3b6a10',
    tx: 'a9f00003-7e2a-4d76-9c43-819d9b3b6a10',
    info: 'a9f00004-7e2a-4d76-9c43-819d9b3b6a10'
  });
  const HEADER = 10, REQUEST_LIMIT = 2048, RESPONSE_LIMIT = 6144, MAC_HEX = 64;
  const BROADCAST_COMPANY_ID = 0xFFFF;
  const KEY_STORAGE = 'aqualight.bleCommandKey', DOMAIN = 'AquaLight-BLE-2';
  const UNSIGNED = '0'.repeat(MAC_HEX);
  // Must match PIN_SALT / PIN_ITERATIONS in tools/generate_ble_config.py.
  const PIN_SALT = 'AquaLight-BLE-2 PIN', PIN_ITERATIONS = 100000;
  const normalizeKey = value => {
    const key = typeof value === 'string' ? value.trim().toLowerCase().replace(/[\s-]/g, '') : '';
    return /^[0-9a-f]{32}$/.test(key) && !/^0+$/.test(key) ? key : null;
  };
  const hexBytes = hex => Uint8Array.from(hex.match(/../g), byte => parseInt(byte, 16));
  const toHex = bytes => Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
  const POST_PATHS = new Set(['/api/mode', '/api/manual', '/api/program', '/api/time', '/api/maintenance/ap']);

  class BleTransport extends EventTarget {
    constructor(options = {}) {
      super();
      this.bluetooth = options.bluetooth || (root.navigator && root.navigator.bluetooth);
      this.secureContext = options.secureContext === undefined ? root.isSecureContext !== false : options.secureContext;
      this.now = options.now || (() => Date.now());
      this.setTimer = options.setTimer || ((callback, delay) => setTimeout(callback, delay));
      this.clearTimer = options.clearTimer || (timer => clearTimeout(timer));
      this.queueTimeoutMs = options.queueTimeoutMs === undefined ? 20000 : options.queueTimeoutMs;
      this.timeoutMs = options.timeoutMs === undefined ? 60000 : options.timeoutMs;
      this.writePauseMs = options.writePauseMs === undefined ? 5 : options.writePauseMs;
      this.storage = options.storage !== undefined ? options.storage : (() => { try { return root.document ? root.localStorage || null : null; } catch { return null; } })();
      this.subtle = options.subtle || (root.crypto && root.crypto.subtle) || null;
      this.keyHex = null; this.cryptoKey = null;
      try { this.keyHex = normalizeKey(this.storage && this.storage.getItem(KEY_STORAGE)); } catch { this.keyHex = null; }
      this.nonce = null;
      this.device = this.rx = this.tx = this.info = null;
      this.connected = false;
      this.connecting = false;
      this.generation = 0;
      this.nextId = 1;
      this.active = null;
      this.queue = [];
      this.onNotification = event => this.receive(event);
      this.onDisconnected = () => this.failSession(new Error('A Bluetooth-kapcsolat megszakadt. A parancsokat nem küldjük újra.'));
    }

    get supported() {
      return !!(this.secureContext && this.bluetooth && typeof this.bluetooth.requestDevice === 'function');
    }

    get hasKey() { return !!this.keyHex; }

    // Returns false for a malformed key; nothing is stored then.
    setKey(value) {
      const key = normalizeKey(value);
      if (!key) return false;
      this.keyHex = key; this.cryptoKey = null;
      try { if (this.storage) this.storage.setItem(KEY_STORAGE, key); } catch { /* Session-only key. */ }
      this.dispatchEvent(new Event('key'));
      return true;
    }

    // Accepts 32 hex characters or a 4-12 digit PIN. Resolves to false for
    // anything else, or if the browser cannot derive keys; nothing is stored then.
    async setSecret(value) {
      if (this.setKey(value)) return true;
      const pin = typeof value === 'string' ? value.trim() : '';
      if (!/^[0-9]{4,12}$/.test(pin) || !this.subtle) return false;
      try {
        const material = await this.subtle.importKey('raw', new TextEncoder().encode(pin), 'PBKDF2', false, ['deriveBits']);
        const bits = await this.subtle.deriveBits({name: 'PBKDF2', salt: new TextEncoder().encode(PIN_SALT), iterations: PIN_ITERATIONS, hash: 'SHA-256'}, material, 128);
        return this.setKey(toHex(new Uint8Array(bits)));
      } catch { return false; }
    }

    clearKey() {
      this.keyHex = null; this.cryptoKey = null;
      try { if (this.storage) this.storage.removeItem(KEY_STORAGE); } catch { /* Nothing stored. */ }
      this.dispatchEvent(new Event('key'));
    }

    // One-time setup link: page#k=<32 hex>. The fragment never reaches a server;
    // it is removed from the address bar and history once read.
    importKeyFromLocation(location, history) {
      if (!location || typeof location.hash !== 'string') return false;
      const match = /^#k=([0-9a-fA-F]{32})$/.exec(location.hash);
      if (!match) return false;
      const stored = this.setKey(match[1]);
      if (history && typeof history.replaceState === 'function')
        history.replaceState(null, '', location.pathname + location.search);
      return stored;
    }

    async sign(id, json) {
      if (!this.keyHex) return UNSIGNED;
      if (!this.subtle) throw new Error('A böngésző nem támogatja a parancsok aláírását.');
      if (!this.cryptoKey)
        this.cryptoKey = await this.subtle.importKey('raw', hexBytes(this.keyHex), {name: 'HMAC', hash: 'SHA-256'}, false, ['sign']);
      const domain = new TextEncoder().encode(DOMAIN);
      const message = new Uint8Array(domain.length + this.nonce.length + 2 + json.length);
      message.set(domain, 0); message.set(this.nonce, domain.length);
      message[domain.length + this.nonce.length] = id & 255;
      message[domain.length + this.nonce.length + 1] = id >> 8;
      message.set(json, domain.length + this.nonce.length + 2);
      return toHex(new Uint8Array(await this.subtle.sign('HMAC', this.cryptoKey, message)));
    }

    state(name, error) {
      const event = new Event('state');
      Object.defineProperty(event, 'detail', {value: {state: name, error: error ? error.message : '', info: this.info}});
      this.dispatchEvent(event);
    }

    clearCharacteristics() {
      if (this.tx) this.tx.removeEventListener('characteristicvaluechanged', this.onNotification);
      if (this.device) this.device.removeEventListener('gattserverdisconnected', this.onDisconnected);
      this.rx = this.tx = this.info = null; this.nonce = null;
    }

    failSession(error, state = 'disconnected') {
      ++this.generation;
      this.connected = this.connecting = false;
      const device = this.device;
      this.clearCharacteristics();
      this.device = null;
      const jobs = this.queue.splice(0);
      const active = this.active;
      if (active) { jobs.unshift(active.job); this.active = null; this.clearTimer(active.timer); }
      for (const job of jobs) { this.clearTimer(job.queueTimer); job.reject(error); }
      if (device && device.gatt && device.gatt.connected) device.gatt.disconnect();
      this.state(state, error);
    }

    disconnect() {
      this.failSession(new Error('A Bluetooth-kapcsolat bontva. A parancsokat nem küldjük újra.'));
    }

    // options.all: list every nearby device instead of filtering by the lamp
    // service. A diagnostic and workaround when the filtered list stays empty.
    async connect(expectedChannels, options = {}) {
      if (!this.supported) throw new Error('Ehhez Android Chrome és HTTPS-en megnyitott oldal szükséges.');
      if (this.connecting) throw new Error('A Bluetooth-kapcsolódás már folyamatban van.');
      if (this.connected) return this.info;
      const generation = ++this.generation;
      this.connecting = true;
      this.state('connecting');
      let timer;
      const current = () => { if (this.generation !== generation) throw new Error('A kapcsolódás megszakadt.'); };
      try {
        // requestDevice is called before the first await, inside the button's
        // user gesture. Protocol 2 needs no OS pairing.
        // Grant the overview access to the same lamp's passive status packets.
        const optionalManufacturerData = [BROADCAST_COMPANY_ID];
        const device = await this.bluetooth.requestDevice(options.all
          ? {acceptAllDevices: true, optionalServices: [UUIDS.service], optionalManufacturerData}
          : {filters: [{services: [UUIDS.service]}], optionalManufacturerData});
        current();
        this.device = device;
        device.addEventListener('gattserverdisconnected', this.onDisconnected);
        const handshake = (async () => {
          const server = await device.gatt.connect(); current();
          const service = await server.getPrimaryService(UUIDS.service); current();
          const tx = await service.getCharacteristic(UUIDS.tx); current();
          const rx = await service.getCharacteristic(UUIDS.rx); current();
          const infoCharacteristic = await service.getCharacteristic(UUIDS.info); current();
          if (typeof rx.writeValueWithResponse !== 'function') throw new Error('A böngésző nem támogatja a visszaigazolt Bluetooth-írást.');
          const value = await infoCharacteristic.readValue(); current();
          const bytes = new Uint8Array(value.buffer, value.byteOffset, value.byteLength);
          const info = JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(bytes));
          const maxFrame = info.maxFrame === undefined ? 20 : info.maxFrame;
          if (info.protocol !== 2 || info.auth !== 'hmac-sha256' || typeof info.nonce !== 'string' || !/^[0-9a-f]{32}$/.test(info.nonce) ||
              !Number.isInteger(maxFrame) || maxFrame < 20 || maxFrame > 180 ||
              !Number.isInteger(info.requestLimit) || info.requestLimit < 1 || info.requestLimit > REQUEST_LIMIT ||
              !Number.isInteger(info.responseLimit) || info.responseLimit < 1 || info.responseLimit > RESPONSE_LIMIT ||
              ![1, 2].includes(info.channels) || typeof info.version !== 'string' || !info.version || info.version.length > 64)
            throw new Error(info.protocol === 1 ? 'A vezérlőn még a régi, PIN-es firmware fut. Frissítsd a vezérlőt.' : 'A vezérlő Bluetooth-protokollja nem támogatott.');
          if (expectedChannels !== undefined && info.channels !== expectedChannels)
            throw new Error('Másik vezérlőt választottál. Ehhez az oldalhoz ' + (expectedChannels === 1 ? 'az egycsatornás led-szallag' : 'a kétcsatornás terrárium') + ' szükséges.');
          this.tx = tx; this.rx = rx;
          tx.addEventListener('characteristicvaluechanged', this.onNotification);
          // Establish a browser notification session before stopping it: a
          // bare stop may be a no-op. Re-arm only after a valid INFO.
          await tx.startNotifications(); current();
          await tx.stopNotifications(); current();
          await tx.startNotifications(); current();
          this.nonce = hexBytes(info.nonce);
          this.info = Object.freeze({...info, maxFrame});
          this.nextId = 1;
          this.connected = true; this.connecting = false;
          this.state('connected');
          return this.info;
        })();
        const timeout = new Promise((resolve, reject) => {
          timer = this.setTimer(() => reject(new Error('A Bluetooth-kapcsolódás időtúllépéssel megszakadt.')), 45000);
        });
        return await Promise.race([handshake, timeout]);
      } catch (error) {
        const message = new Error(error.name === 'NotFoundError' ? 'Nem választottál Bluetooth-vezérlőt.' :
          'A Bluetooth-kapcsolódás nem sikerült. ' + (error.message || ''));
        if (this.generation === generation) this.failSession(message, 'error');
        throw message;
      } finally { if (timer !== undefined) this.clearTimer(timer); }
    }

    request(path, form) {
      if (!this.connected || !this.info || !this.rx) return Promise.reject(new Error('Előbb csatlakozz a Bluetooth-vezérlőhöz.'));
      const method = form === undefined ? 'GET' : 'POST';
      if (method === 'GET' ? path !== '/api/state' : !POST_PATHS.has(path))
        return Promise.reject(new Error('Ez a művelet a Bluetooth-próbában nem érhető el.'));
      if (method === 'POST' && !this.keyHex)
        return Promise.reject(new Error('Nincs megadva PIN, ezért csak olvasni lehet. Add meg a PIN-t az oldalon.'));
      const encodedForm = form === undefined ? '' : new URLSearchParams(form).toString();
      const bytes = new TextEncoder().encode(JSON.stringify({method, path, form: encodedForm}));
      if (bytes.length + MAC_HEX > this.info.requestLimit) return Promise.reject(new Error('A parancs túl hosszú a Bluetooth-kapcsolathoz.'));
      if (this.queue.length + (this.active ? 1 : 0) >= 4) return Promise.reject(new Error('A vezérlő még az előző műveleteket végzi.'));
      return new Promise((resolve, reject) => {
        const job = {bytes, resolve, reject, queueDeadline: this.now() + this.queueTimeoutMs};
        job.queueTimer = this.setTimer(() => {
          const index = this.queue.indexOf(job);
          if (index >= 0) {
            this.queue.splice(index, 1);
            job.reject(new Error('A parancs túl sokáig várt a sorban.'));
          }
        }, this.queueTimeoutMs);
        this.queue.push(job); this.pump();
      });
    }

    pump() {
      if (this.active || !this.connected || !this.queue.length) return;
      if (this.nextId > 65535) {
        this.failSession(new Error('A parancsazonosítók elfogytak. Csatlakozz újra a vezérlőhöz.'));
        return;
      }
      const job = this.queue.shift();
      this.clearTimer(job.queueTimer);
      if (this.now() >= job.queueDeadline) {
        job.reject(new Error('A parancs túl sokáig várt a sorban.'));
        this.pump();
        return;
      }
      const active = {job, id: this.nextId++, received: 0, total: 0, buffer: null, sending: true, reply: null};
      this.active = active;
      const generation = this.generation;
      active.timer = this.setTimer(() => {
        if (this.active === active) this.failSession(new Error('A vezérlő nem válaszolt időben. A végrehajtás nem igazolt; nincs automatikus újraküldés.'));
      }, this.timeoutMs);
      (async () => {
        try {
          const mac = new TextEncoder().encode(await this.sign(active.id, job.bytes));
          const body = new Uint8Array(mac.length + job.bytes.length);
          body.set(mac, 0); body.set(job.bytes, mac.length);
          const chunkSize = this.info.maxFrame - HEADER;
          for (let offset = 0; offset < body.length; offset += chunkSize) {
            if (this.active !== active || generation !== this.generation) return;
            const count = Math.min(chunkSize, body.length - offset);
            const frame = new Uint8Array(HEADER + count), view = new DataView(frame.buffer);
            view.setUint8(0, 1); view.setUint8(1, 1);
            view.setUint16(2, active.id, true); view.setUint16(4, offset, true);
            view.setUint16(6, body.length, true); view.setUint16(8, count, true);
            frame.set(body.subarray(offset, offset + count), HEADER);
            await this.rx.writeValueWithResponse(frame);
            if (this.writePauseMs && offset + count < body.length)
              await new Promise(resolve => this.setTimer(resolve, this.writePauseMs));
          }
          if (this.active !== active) return;
          active.sending = false;
          if (active.reply) this.finish(active);
        } catch (error) {
          if (this.active === active && generation === this.generation)
            this.failSession(new Error('A Bluetooth-küldés nem sikerült. A parancsot nem küldjük újra. ' + (error.message || '')));
        }
      })();
    }

    receive(event) {
      const active = this.active;
      if (!active || !this.connected || event.target !== this.tx) return;
      try {
        const value = event.target.value;
        if (!value || value.byteLength < HEADER) throw new Error('Hiányos Bluetooth-válaszkeret.');
        const view = new DataView(value.buffer, value.byteOffset, value.byteLength);
        // Old replies cannot complete or corrupt a newer request.
        if (view.getUint16(2, true) !== active.id) return;
        const offset = view.getUint16(4, true), total = view.getUint16(6, true), count = view.getUint16(8, true);
        if (view.getUint8(0) !== 1 || view.getUint8(1) !== 2 || !count || value.byteLength !== HEADER + count ||
            value.byteLength > this.info.maxFrame || !total || total > this.info.responseLimit ||
            offset !== active.received || offset + count > total || active.buffer && total !== active.total)
          throw new Error('A Bluetooth-válasz sorrendje vagy mérete érvénytelen.');
        if (!active.buffer) { active.total = total; active.buffer = new Uint8Array(total); }
        active.buffer.set(new Uint8Array(value.buffer, value.byteOffset + HEADER, count), offset);
        active.received += count;
        if (active.received === active.total) {
          const reply = JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(active.buffer));
          if (!reply || !Number.isInteger(reply.status) || reply.status < 100 || reply.status > 599 ||
              !reply.body || typeof reply.body !== 'object' || Array.isArray(reply.body)) throw new Error('A vezérlő válasza nem olvasható.');
          active.reply = reply;
          if (!active.sending) this.finish(active);
        }
      } catch (error) { this.failSession(error); }
    }

    finish(active) {
      if (this.active !== active) return;
      this.clearTimer(active.timer); this.active = null;
      const reply = active.reply;
      if (reply.status < 200 || reply.status >= 300 || reply.body.ok === false) active.job.reject(new Error(reply.body.error || 'A művelet nem sikerült.'));
      else active.job.resolve(reply.body);
      this.pump();
    }
  }

  root.AquaBleTransport = new BleTransport();
  if (typeof module !== 'undefined' && module.exports) module.exports = {BleTransport, UUIDS, KEY_STORAGE, DOMAIN, PIN_SALT, PIN_ITERATIONS};
})(typeof window !== 'undefined' ? window : globalThis);
