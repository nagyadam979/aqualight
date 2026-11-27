#!/usr/bin/env node
'use strict';
// Exercises the actual browser BLE transport; no radio, device or real key needed.
const assert = require('assert/strict');
const fs = require('fs');
const os = require('os');
const path = require('path');
const vm = require('vm');
const {execFileSync} = require('child_process');
const crypto = require('crypto');
const {BleTransport, UUIDS, KEY_STORAGE, DOMAIN, PIN_SALT, PIN_ITERATIONS} = require('./ble-web/ble_transport.js');
const KEY = '000102030405060708090a0b0c0d0e0f', NONCE = '101112131415161718191a1b1c1d1e1f';
// Independent device-side check with Node's HMAC, not the browser code path.
const expectedMac = (key, nonce, id, json) => crypto.createHmac('sha256', Buffer.from(key, 'hex'))
  .update(Buffer.concat([Buffer.from(DOMAIN), Buffer.from(nonce, 'hex'), Buffer.from([id & 255, id >> 8]), Buffer.from(json)])).digest('hex');
class MemoryStorage {
  constructor(values = {}) { this.values = new Map(Object.entries(values)); }
  getItem(name) { return this.values.has(name) ? this.values.get(name) : null; }
  setItem(name, value) { this.values.set(name, String(value)); }
  removeItem(name) { this.values.delete(name); }
}
const flush = () => new Promise(resolve => setImmediate(resolve));
// Signing uses async Web Crypto, so a request reaches the GATT writes a few turns later.
const until = async condition => {
  const deadline = performance.now() + 1000;
  while (!condition() && performance.now() < deadline) await new Promise(resolve => setTimeout(resolve, 1));
  assert.ok(condition(), 'The simulated device did not receive the request');
};

class Clock {
  constructor() { this.time = 0; this.next = 0; this.timers = new Map(); this.delays = []; }
  set(callback, delay) {
    const id = ++this.next; this.delays.push(delay);
    if (delay === 5) queueMicrotask(() => { this.time += 5; callback(); });
    else this.timers.set(id, {callback, at: this.time + delay});
    return id;
  }
  clear(id) { this.timers.delete(id); }
  async advance(ms) {
    const end = this.time + ms;
    while (true) {
      let next = null;
      for (const [id, timer] of this.timers) if (timer.at <= end && (!next || timer.at < next.timer.at)) next = {id, timer};
      if (!next) break;
      this.time = next.timer.at; this.timers.delete(next.id); next.timer.callback(); await flush();
    }
    this.time = end; await flush();
  }
}

function frame(id, offset, total, bytes) {
  const array = new Uint8Array(10 + bytes.length), view = new DataView(array.buffer);
  view.setUint8(0, 1); view.setUint8(1, 2); view.setUint16(2, id, true);
  view.setUint16(4, offset, true); view.setUint16(6, total, true); view.setUint16(8, bytes.length, true);
  array.set(bytes, 10); return array;
}
function withOffset(bytes) {
  const buffer = new Uint8Array(bytes.length + 6); buffer.set(bytes, 3);
  return new DataView(buffer.buffer, 3, bytes.length);
}

class Characteristic extends EventTarget {
  constructor(owner, kind) { super(); this.owner = owner; this.kind = kind; this.value = null; }
  async stopNotifications() {
    this.owner.order.push('stop');
    assert.equal(this.owner.transport.connected, false, 'connected stays false during unsubscribe');
    if (this.owner.stopError) throw new Error('stop failed');
    if (this.owner.notificationsActive) this.owner.notificationsActive = false;
    return this;
  }
  async startNotifications() {
    this.owner.order.push('start');
    assert.equal(this.owner.transport.connected, false, 'connected stays false during subscription setup');
    if (this.owner.startError) throw new Error('start failed');
    if (!this.owner.notificationsActive) { this.owner.notificationsActive = true; this.owner.notificationEpoch++; }
    return this;
  }
  async readValue() {
    this.owner.order.push('info');
    if (this.owner.authenticationError) throw new Error('Authentication failed');
    return withOffset(new TextEncoder().encode(JSON.stringify(this.owner.info)));
  }
  async writeValueWithResponse(value) {
    const owner = this.owner;
    assert.equal(this.kind, 'rx');
    assert.equal(++owner.writesInFlight, 1, 'GATT writes cannot overlap');
    await Promise.resolve();
    const bytes = new Uint8Array(value), view = new DataView(bytes.buffer);
    owner.frames.push(new Uint8Array(bytes));
    assert.ok(bytes.length <= (owner.info.maxFrame || 20));
    assert.equal(view.getUint8(0), 1); assert.equal(view.getUint8(1), 1);
    const id = view.getUint16(2, true), offset = view.getUint16(4, true), total = view.getUint16(6, true), count = view.getUint16(8, true);
    assert.equal(bytes.length, count + 10); assert.ok(id > 0);
    if (!offset) { assert.ok(!owner.receiving); owner.receiving = {id, bytes: new Uint8Array(total), received: 0}; }
    assert.equal(owner.receiving.id, id); assert.equal(owner.receiving.received, offset);
    owner.receiving.bytes.set(bytes.subarray(10), offset); owner.receiving.received += count;
    if (owner.receiving.received === total) {
      const text = new TextDecoder().decode(owner.receiving.bytes), mac = text.slice(0, 64), json = text.slice(64);
      assert.match(mac, /^[0-9a-f]{64}$/);
      const request = JSON.parse(json);
      const valid = mac === expectedMac(owner.key, owner.info.nonce, id, json);
      owner.requests.push({id, request, mac, valid}); owner.receiving = null;
      if (owner.autoReply || owner.delayedReply) (owner.delayedReply || owner.reply)(id, owner.replyBody);
    }
    owner.writesInFlight--;
  }
  notify(bytes) { this.value = withOffset(bytes); this.dispatchEvent(new Event('characteristicvaluechanged')); }
}

class Device extends EventTarget {
  constructor(owner) {
    super(); this.owner = owner;
    this.gatt = {
      connected: false,
      connect: async () => {
        owner.connections++; this.gatt.connected = true;
        owner.currentTx = new Characteristic(owner, 'tx'); owner.currentRx = new Characteristic(owner, 'rx');
        const info = new Characteristic(owner, 'info');
        return {getPrimaryService: async uuid => {
          assert.equal(uuid, UUIDS.service);
          return {getCharacteristic: async characteristic => {
            owner.discoveries.push(characteristic);
            return {[UUIDS.tx]: owner.currentTx, [UUIDS.rx]: owner.currentRx, [UUIDS.info]: info}[characteristic];
          }};
        }};
      },
      disconnect: () => { this.gatt.connected = false; this.dispatchEvent(new Event('gattserverdisconnected')); }
    };
  }
}

function fixture(info = {}, transportOptions = {}) {
  const owner = {
    info: {protocol: 2, auth: 'hmac-sha256', nonce: NONCE, maxFrame: 180, requestLimit: 2048, responseLimit: 6144, channels: 2, version: '1.4.0-ble', ...info},
    key: KEY,
    order: [], discoveries: [], choices: [], frames: [], requests: [], receiving: null, writesInFlight: 0, connections: 0,
    autoReply: true, authenticationError: false, stopError: false, startError: false, delayedReply: null,
    notificationsActive: true, notificationEpoch: 0,
    replyBody: {status: 200, body: {ok: true, label: 'Pára: őűá · terrárium'}}
  };
  owner.device = new Device(owner);
  owner.reply = (id, envelope = owner.replyBody, tx = owner.currentTx) => {
    const bytes = new TextEncoder().encode(JSON.stringify(envelope)), size = (owner.info.maxFrame || 20) - 10;
    for (let offset = 0; offset < bytes.length; offset += size) tx.notify(frame(id, offset, bytes.length, bytes.subarray(offset, offset + size)));
  };
  owner.replyOver = (id, envelope, duration, tx = owner.currentTx) => {
    const bytes = new TextEncoder().encode(JSON.stringify(envelope)), size = (owner.info.maxFrame || 20) - 10;
    const chunks = Math.ceil(bytes.length / size), pause = duration / chunks;
    for (let i = 0; i < chunks; i++) {
      const offset = i * size, chunk = bytes.subarray(offset, Math.min(offset + size, bytes.length));
      clock.set(() => tx.notify(frame(id, offset, bytes.length, chunk)), pause * (i + 1));
    }
  };
  const clock = new Clock();
  const bluetooth = {requestDevice: async options => { owner.choices.push(options); return owner.device; }};
  const transport = new BleTransport({bluetooth, secureContext: true, now: () => clock.time,
    setTimer: (callback, delay) => clock.set(callback, delay), clearTimer: id => clock.clear(id),
    storage: new MemoryStorage({[KEY_STORAGE]: KEY}), subtle: crypto.webcrypto.subtle, ...transportOptions});
  owner.transport = transport;
  return {owner, clock, transport};
}

async function protocolTests() {
  for (const channels of [1, 2]) {
    const {owner, transport} = fixture({channels});
    await assert.rejects(transport.connect(channels === 1 ? 2 : 1), /Másik vezérlőt/);
    assert.equal(transport.connected, false);
    assert.equal(owner.requests.length, 0);
    assert.equal(owner.frames.length, 0);
    await assert.rejects(transport.request('/api/time', {epoch: '1793100000'}), /Előbb csatlakozz/);
    await transport.connect(channels);
    assert.equal(transport.info.channels, channels);
    assert.deepEqual(owner.order, ['info', 'info', 'start', 'stop', 'start']);
    assert.equal(owner.notificationEpoch, 1, 'START alone reuses active context; STOP then START creates a fresh one');
    transport.disconnect();
  }
  for (const maxFrame of [20, 180, undefined]) {
    const {owner, transport} = fixture({maxFrame});
    await transport.connect();
    assert.deepEqual(owner.choices[0], {filters: [{services: [UUIDS.service]}], optionalManufacturerData: [0xFFFF]});
    assert.deepEqual(owner.order, ['info', 'start', 'stop', 'start']);
    assert.equal(transport.info.maxFrame, maxFrame || 20);
    const program = '0,0;60,1;120,5;240,8;360,15;480,30;600,50;720,65;840,70;960,60;1080,45;1200,30;1300,20;1350,10;1400,1;1439,0';
    const reply = await transport.request('/api/program', {warmPoints: program, coolPoints: program});
    assert.equal(reply.label, 'Pára: őűá · terrárium');
    assert.equal(owner.requests[0].request.method, 'POST');
    assert.equal(owner.requests[0].request.path, '/api/program');
    assert.deepEqual(Object.fromEntries(new URLSearchParams(owner.requests[0].request.form)), {warmPoints: program, coolPoints: program});
    assert.ok(owner.frames.length > 1); assert.ok(owner.frames.every(bytes => bytes.length <= (maxFrame || 20)));
    const requests = [transport.request('/api/state'), transport.request('/api/time', {epoch: '1793100000'})];
    await Promise.all(requests);
    assert.deepEqual(owner.requests.map(request => request.id), [1, 2, 3]);
    assert.equal(owner.writesInFlight, 0);
    await transport.request('/api/maintenance/ap', {});
    assert.equal(owner.requests.at(-1).request.path, '/api/maintenance/ap');
    assert.equal(owner.requests.at(-1).request.method, 'POST');
    assert.ok(owner.requests.every(request => request.valid), 'every request carries a MAC valid for this nonce and ID');
    const count = owner.frames.length;
    await assert.rejects(transport.request('/api/wifi', {password: 'never-sent'}), /nem érhető el/);
    await assert.rejects(transport.request('/api/program', {warmPoints: 'x'.repeat(3000)}), /túl hosszú/);
    assert.equal(owner.frames.length, count);
    transport.disconnect();
  }

  const auth = fixture(); auth.owner.authenticationError = true;
  await assert.rejects(auth.transport.connect(), /kapcsolódás nem sikerült/);
  assert.equal(auth.transport.connected, false); assert.equal(auth.owner.frames.length, 0);
  assert.equal(auth.owner.device.gatt.connected, false);
  const stopBeforeActive = fixture(); stopBeforeActive.owner.notificationsActive = false;
  const inactiveTx = new Characteristic(stopBeforeActive.owner, 'tx');
  await inactiveTx.stopNotifications();
  assert.equal(stopBeforeActive.owner.notificationsActive, false, 'STOP without active context is a no-op');
  for (const failure of ['stopError', 'startError']) {
    const subscription = fixture(); subscription.owner[failure] = true;
    await assert.rejects(subscription.transport.connect(), /kapcsolódás nem sikerült/);
    assert.equal(subscription.transport.connected, false);
    assert.deepEqual(subscription.owner.order, failure === 'stopError' ? ['info', 'start', 'stop'] : ['info', 'start']);
  }
  for (const info of [{protocol: 3}, {auth: 'none'}, {nonce: undefined}, {nonce: NONCE.toUpperCase()}, {nonce: NONCE + '0'},
    {maxFrame: 181}, {requestLimit: 65535}, {responseLimit: 65535}]) {
    const invalid = fixture(info); await assert.rejects(invalid.transport.connect(), /nem támogatott/);
    assert.equal(invalid.transport.connected, false);
  }
  const legacy = fixture({protocol: 1, auth: undefined, nonce: undefined});
  await assert.rejects(legacy.transport.connect(), /régi, PIN-es firmware/);

  // Unfiltered search lists every device but still asks for access to the lamp service.
  const unfiltered = fixture(); await unfiltered.transport.connect(2, {all: true});
  assert.deepEqual(unfiltered.owner.choices[0], {acceptAllDevices: true, optionalServices: [UUIDS.service], optionalManufacturerData: [0xFFFF]});
  assert.equal(unfiltered.transport.connected, true); unfiltered.transport.disconnect();

  // Cross-checked vector shared with the C++ adapter test and Python hmac.
  const vector = fixture(); await vector.transport.connect(); vector.transport.nextId = 0x0102;
  await vector.transport.request('/api/mode', {mode: 'auto'});
  assert.equal(vector.owner.requests[0].id, 0x0102);
  assert.equal(vector.owner.requests[0].mac, 'c9b46eb0e49daa5192805110edee2be394f83a222255e6d0f8b794aca2bf775c');
  // A new connection uses the new nonce.
  vector.transport.disconnect(); vector.owner.info.nonce = 'ff'.repeat(16); await vector.transport.connect();
  await vector.transport.request('/api/mode', {mode: 'off'});
  assert.ok(vector.owner.requests[1].valid); assert.notEqual(vector.owner.requests[1].mac, vector.owner.requests[0].mac);
  // A device holding another key sees an invalid MAC (the device then answers 401).
  vector.owner.key = 'ab'.repeat(16); await vector.transport.request('/api/mode', {mode: 'off'});
  assert.equal(vector.owner.requests[2].valid, false);

  // Without a key: reads are sent with an all-zero MAC, commands never leave the phone.
  const readOnly = fixture({}, {storage: new MemoryStorage()});
  assert.equal(readOnly.transport.hasKey, false); await readOnly.transport.connect();
  await readOnly.transport.request('/api/state');
  assert.equal(readOnly.owner.requests[0].mac, '0'.repeat(64));
  const framesBefore = readOnly.owner.frames.length;
  await assert.rejects(readOnly.transport.request('/api/mode', {mode: 'off'}), /PIN/);
  assert.equal(readOnly.owner.frames.length, framesBefore);

  // Key management: validation, normalization, persistence, setup-link import.
  const storage = new MemoryStorage(), keyEvents = [];
  const keys = new BleTransport({bluetooth: {requestDevice() {}}, secureContext: true, storage, subtle: crypto.webcrypto.subtle});
  keys.addEventListener('key', () => keyEvents.push(keys.hasKey));
  for (const bad of ['', 'xyz', KEY.slice(1), KEY + '0', '0'.repeat(32), KEY.replace('0', 'g'), null, 5])
    assert.equal(keys.setKey(bad), false);
  assert.equal(keys.hasKey, false); assert.equal(storage.getItem(KEY_STORAGE), null);
  assert.equal(keys.setKey(' 00010203-04050607-08090A0B-0C0D0E0F '), true);
  assert.equal(storage.getItem(KEY_STORAGE), KEY);
  keys.clearKey(); assert.equal(keys.hasKey, false); assert.equal(storage.getItem(KEY_STORAGE), null);
  const replaced = [];
  const history = {replaceState: (state, title, url) => replaced.push(url)};
  assert.equal(keys.importKeyFromLocation({hash: '#other', pathname: '/a/', search: ''}, history), false);
  assert.equal(keys.importKeyFromLocation({hash: '#k=' + KEY.slice(2), pathname: '/a/', search: ''}, history), false);
  assert.deepEqual(replaced, []);
  assert.equal(keys.importKeyFromLocation({hash: '#k=' + KEY.toUpperCase(), pathname: '/a/led-strip.html', search: '?x=1'}, history), true);
  assert.deepEqual(replaced, ['/a/led-strip.html?x=1']); assert.equal(storage.getItem(KEY_STORAGE), KEY);
  assert.deepEqual(keyEvents, [true, false, true]);
  assert.equal(new BleTransport({storage, subtle: crypto.webcrypto.subtle}).hasKey, true, 'stored key survives reload');
  // PIN: derived with PBKDF2 (same parameters as the firmware build tool); only the key is stored.
  const PIN_KEY = 'e6cc7d46ec8ec9687b19724fc46deda2'; // python hashlib.pbkdf2_hmac('sha256', b'1111', salt, 100000, 16)
  assert.equal(crypto.pbkdf2Sync('1111', PIN_SALT, PIN_ITERATIONS, 16, 'sha256').toString('hex'), PIN_KEY);
  const pinStorage = new MemoryStorage();
  const pinned = new BleTransport({bluetooth: {requestDevice() {}}, secureContext: true, storage: pinStorage, subtle: crypto.webcrypto.subtle});
  for (const bad of ['', '123', '1234567890123', 'abc1', '12 34', '1111x', null, 5]) assert.equal(await pinned.setSecret(bad), false, String(bad));
  assert.equal(pinned.hasKey, false); assert.equal(pinStorage.getItem(KEY_STORAGE), null);
  assert.equal(await pinned.setSecret(' 1111 '), true);
  assert.equal(pinStorage.getItem(KEY_STORAGE), PIN_KEY); assert.ok(![...pinStorage.values.values()].some(value => value.includes('1111') && value !== PIN_KEY));
  assert.equal(await pinned.setSecret(KEY), true); assert.equal(pinStorage.getItem(KEY_STORAGE), KEY, 'a 32-hex key is still accepted');
  const noCrypto = new BleTransport({storage: new MemoryStorage()}); noCrypto.subtle = null;
  assert.equal(await noCrypto.setSecret('1111'), false, 'no Web Crypto, no PIN');
  // A device built with the PIN-derived key accepts the page's signature.
  const pinDevice = fixture({}, {storage: new MemoryStorage({[KEY_STORAGE]: PIN_KEY})}); pinDevice.owner.key = PIN_KEY;
  await pinDevice.transport.connect(); await pinDevice.transport.request('/api/mode', {mode: 'auto'});
  assert.ok(pinDevice.owner.requests[0].valid);
  const broken = {getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); }, removeItem() { throw new Error('blocked'); }};
  const session = new BleTransport({storage: broken, subtle: crypto.webcrypto.subtle});
  assert.equal(session.hasKey, false); assert.equal(session.setKey(KEY), true); assert.equal(session.hasKey, true);

  const stale = fixture(); await stale.transport.connect(); stale.owner.autoReply = false;
  const first = stale.transport.request('/api/state'); await flush();
  stale.owner.reply(1); await first;
  let completed = false;
  const second = stale.transport.request('/api/state').then(reply => { completed = true; return reply; }); await flush();
  stale.owner.reply(1, {status: 200, body: {ok: true, stale: true}}); await flush();
  assert.equal(completed, false);
  stale.owner.reply(2, {status: 200, body: {ok: true, fresh: true}});
  assert.equal((await second).fresh, true);
  const oldTx = stale.owner.currentTx;
  stale.transport.disconnect(); await stale.transport.connect();
  assert.equal(stale.owner.connections, 2); assert.equal(stale.owner.discoveries.length, 6);
  assert.equal(stale.owner.notificationEpoch, 2, 'Reconnect refreshes a persisted active notification context');
  const afterReconnect = stale.transport.request('/api/state'); await flush();
  const oldBytes = new TextEncoder().encode(JSON.stringify({status: 200, body: {ok: true, stale: true}}));
  oldTx.value = withOffset(frame(1, 0, oldBytes.length, oldBytes));
  stale.transport.receive({target: oldTx}); // Already queued event from the old characteristic.
  stale.owner.reply(1, {status: 200, body: {ok: true, fresh: true}});
  assert.equal((await afterReconnect).fresh, true);

  const timeout = fixture(); await timeout.transport.connect(); timeout.owner.autoReply = false;
  const mutation = timeout.transport.request('/api/mode', {mode: 'off'});
  const mutationOutcome = mutation.then(() => null, error => error);
  const queued = timeout.transport.request('/api/state');
  let queuedDone = false; queued.catch(() => { queuedDone = true; });
  await until(() => timeout.owner.requests.length === 1);
  assert.ok(timeout.clock.delays.includes(20000)); assert.ok(timeout.clock.delays.includes(60000));
  await timeout.clock.advance(20001);
  assert.equal(queuedDone, true); assert.equal(timeout.transport.connected, true, 'queue expiry must not abort active request');
  await timeout.clock.advance(39999);
  assert.match((await mutationOutcome).message, /nem válaszolt időben/);
  assert.equal(timeout.transport.connected, false);
  await timeout.transport.connect();
  assert.equal(timeout.owner.requests.length, 1, 'Reconnect must never replay a mutation');

  const budget = fixture({}, {queueTimeoutMs: 90000, timeoutMs: 60000});
  await budget.transport.connect(); budget.owner.autoReply = false;
  const predecessor = budget.transport.request('/api/state');
  const follower = budget.transport.request('/api/state');
  await flush(); await budget.clock.advance(50000); budget.owner.reply(1); await predecessor; await flush();
  await budget.clock.advance(59000);
  budget.owner.reply(2); await follower;
  assert.deepEqual(budget.owner.requests.map(x => x.id), [1, 2]);
  assert.equal(budget.transport.connected, true, 'queued delay must not consume active timeout budget');

  const throttled = fixture({}, {queueTimeoutMs: 20000});
  await throttled.transport.connect(); throttled.owner.autoReply = false;
  const head = throttled.transport.request('/api/state');
  const expiredMutation = throttled.transport.request('/api/manual', {warm: '22', cool: '18'});
  const expiredResult = assert.rejects(expiredMutation, /várt a sorban/);
  await flush(); throttled.clock.time += 20001; // Simulate a background-tab timer that did not fire.
  throttled.owner.reply(1); await head; await expiredResult;
  assert.deepEqual(throttled.owner.requests.map(x => x.id), [1], 'expired queued mutation must never be sent');
  assert.equal(throttled.transport.connected, true);

  const slow = fixture({maxFrame: 20}); await slow.transport.connect(); slow.owner.autoReply = false;
  const prefix = JSON.stringify({status: 200, body: {ok: true, data: ''}});
  const longReply = {status: 200, body: {ok: true, data: 'x'.repeat(5546 - Buffer.byteLength(prefix))}};
  assert.equal(Buffer.byteLength(JSON.stringify(longReply)), 5546);
  slow.owner.delayedReply = id => slow.owner.replyOver(id, longReply, 25000);
  const slowRequest = slow.transport.request('/api/state');
  await until(() => slow.owner.requests.length === 1);
  await slow.clock.advance(25000);
  assert.equal((await slowRequest).data.length, longReply.body.data.length);
  assert.equal(slow.owner.requests.length, 1);
  assert.ok(slow.owner.currentTx); assert.equal(slow.transport.connected, true);

  const disconnected = fixture(); await disconnected.transport.connect(); disconnected.owner.autoReply = false;
  const inFlight = disconnected.transport.request('/api/manual', {warm: '23', cool: '18'});
  const inQueue = disconnected.transport.request('/api/state');
  const disconnectResults = Promise.allSettled([inFlight, inQueue]);
  await until(() => disconnected.owner.requests.length === 1); disconnected.owner.device.gatt.disconnect();
  assert.ok((await disconnectResults).every(result => result.status === 'rejected'));
  assert.equal(disconnected.owner.requests.length, 1);

  const bounded = fixture(); await bounded.transport.connect(); bounded.owner.autoReply = false;
  const accepted = Array.from({length: 4}, () => bounded.transport.request('/api/state'));
  const boundedSettled = Promise.allSettled(accepted);
  await assert.rejects(bounded.transport.request('/api/state'), /előző műveleteket/);
  bounded.transport.disconnect(); assert.equal((await boundedSettled).length, 4);

  for (const malformed of ['offset', 'length', 'limit']) {
    const invalid = fixture(); await invalid.transport.connect(); invalid.owner.autoReply = false;
    const request = invalid.transport.request('/api/state'); const rejection = assert.rejects(request, /válasz/); await flush();
    const bytes = frame(1, malformed === 'offset' ? 1 : 0, malformed === 'limit' ? 6145 : 3, new Uint8Array([1, 2, 3]));
    if (malformed === 'length') new DataView(bytes.buffer).setUint16(8, 4, true);
    invalid.owner.currentTx.notify(bytes); await rejection; assert.equal(invalid.transport.connected, false);
  }

  const failure = fixture(); await failure.transport.connect();
  failure.owner.replyBody = {status: 409, body: {ok: false, error: 'A kézi mód nincs bekapcsolva.'}};
  await assert.rejects(failure.transport.request('/api/manual', {warm: '2', cool: '3'}), /kézi mód/);
  assert.equal(failure.transport.connected, true);

  const exhausted = fixture(); await exhausted.transport.connect(); exhausted.transport.nextId = 65535;
  await exhausted.transport.request('/api/state');
  await assert.rejects(exhausted.transport.request('/api/state'), /azonosítók elfogytak/);
  assert.equal(exhausted.owner.requests.length, 1);
  console.log('PASS BLE transport: protocol 2 INFO/nonce, HMAC vector/reconnect/wrong key, read-only without key, key storage/import, 20/180B fragmentation, UTF-8, serialized GATT writes/IDs, reconnect, stale frames, limits, timeout/disconnect without mutation replay');
}

async function exportTests() {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'aqualight-ble-web-'));
  try {
    execFileSync('python3', ['tools/export_ble_ui.py', '--output', directory], {cwd: __dirname});
    // The root page is the overview of both lamps; each lamp has its own control page.
    const overviewPage = fs.readFileSync(path.join(directory, 'index.html'), 'utf8');
    assert.match(overviewPage, /id="card-terrarium"/); assert.match(overviewPage, /id="card-strip"/);
    assert.match(overviewPage, /<link rel="manifest" href="\.\/manifest\.webmanifest">/);
    const buildId = overviewPage.match(/id="appBuild">([a-f0-9]{16})<\/code>/)[1];
    assert.match(overviewPage, /data-prefix="AquaTerrarium"/); assert.match(overviewPage, /data-prefix="Aqua szalag"/);
    assert.match(overviewPage, /data-control="\.\/terrarium\.html"/); assert.match(overviewPage, /data-control="\.\/led-strip\.html"/);
    const broadcastScript = overviewPage.match(/src="(\.\/aqua_broadcast\.js\?v=[a-f0-9]{16})"/)[1];
    const overviewScript = overviewPage.match(/src="(\.\/overview\.js\?v=[a-f0-9]{16})"/)[1];
    const authScript = overviewPage.match(/src="(\.\/cloud_history\.js\?v=[a-f0-9]{16})"/)[1];
    assert.doesNotMatch(overviewPage, /ble_transport|AquaBleTransport/, 'the overview never connects to a lamp');
    assert.doesNotMatch(fs.readFileSync(path.join(directory, 'overview.js'), 'utf8') + fs.readFileSync(path.join(directory, 'aqua_broadcast.js'), 'utf8'),
      /\.gatt\b|connect\(|writeValue|startNotifications/, 'passive code only');
    const page = fs.readFileSync(path.join(directory, 'terrarium.html'), 'utf8');
    assert.match(page, /window\.AQUA_BLE_MODE = true/);
    assert.match(page, /id="graph"/); assert.match(page, /id="saveProgram"/); assert.match(page, /id="bleConnect"/);
    assert.match(page, /id="bleKeyInput"/); assert.match(page, /id="bleKeySave"/); assert.match(page, /id="bleKeyClear"/);
    assert.match(page, /name="viewport"/); assert.match(page, /manifest\.webmanifest/);
    assert.doesNotMatch(page, /(?:passkey|pin)\s*[:=]\s*['"]?\d{6}/i);
    const stripPage = fs.readFileSync(path.join(directory, 'led-strip.html'), 'utf8');
    assert.match(page, /data-channels="2"/); assert.match(stripPage, /data-channels="1"/);
    assert.match(page, /href=".\/led-strip.html"/); assert.match(stripPage, /href=".\/terrarium.html"/);
    assert.match(page, /href="\.\/">← Áttekintés/); assert.match(stripPage, /href="\.\/">← Áttekintés/);
    assert.match(stripPage, /window\.AQUA_BLE_MODE = true/);
    assert.doesNotMatch(stripPage, /#localAccessSection\s*[,\{]/);
    assert.match(stripPage, /id="maintenanceApName"/);
    assert.match(stripPage, /<title>AquaLight · led-szallag<\/title>/);
    assert.doesNotMatch(stripPage, /(?:passkey|pin)\s*[:=]\s*['"]?\d{6}/i);
    const manifest = JSON.parse(fs.readFileSync(path.join(directory, 'manifest.webmanifest'), 'utf8'));
    const stripManifest = JSON.parse(fs.readFileSync(path.join(directory, 'led-strip.webmanifest'), 'utf8'));
    assert.equal(stripManifest.start_url, './led-strip.html'); assert.equal(stripManifest.id, stripManifest.start_url);
    assert.match(stripManifest.name, /led-szallag/);
    assert.match(stripPage, /href=".\/led-strip.webmanifest"/);
    assert.equal(manifest.start_url, './'); assert.equal(manifest.id, manifest.start_url);
    assert.equal(manifest.display, 'standalone'); assert.equal(manifest.name, 'AquaLight');
    const worker = fs.readFileSync(path.join(directory, 'sw.js'), 'utf8'), handlers = {}, added = [], matched = [];
    assert.ok(worker.includes(`'${buildId}'`), 'visible build ID matches the service worker cache');
    const scope = 'https://aqualight.test/pilot/';
    const navigated = [], deleted = [];
    const refreshURL = scope + '?frissites=6272f2d98bbf2f9f';
    const clients = ['', 'index.html', '?frissites=6272f2d98bbf2f9f', '?sign-in=return', 'terrarium.html', 'led-strip.html'].map(name => ({
      url: scope + name, navigate: async url => navigated.push(url)
    }));
    let oldCaches = ['other-app', 'aqualight-ble-v6-previous'];
    const self = {location: {origin: 'https://aqualight.test'}, registration: {scope},
      addEventListener: (name, callback) => handlers[name] = callback, skipWaiting: async () => {},
      clients: {claim: async () => {}, matchAll: async () => clients}};
    const cache = {addAll: async paths => added.push(...paths), match: async request => { matched.push(request.url); return {cached: true}; }};
    let online = true;
    vm.runInNewContext(worker, {self, URL, AbortSignal, caches: {open: async () => cache, keys: async () => oldCaches,
      delete: async name => deleted.push(name)}, fetch: async () => {
      if (!online) throw new Error('offline');
      return {network: true};
    }});
    let pending;
    handlers.install({waitUntil: promise => pending = promise}); await pending;
    for (const asset of ['./index.html', './terrarium.html', './led-strip.html', './ble_transport.js', broadcastScript, overviewScript, authScript])
      assert.ok(added.includes(asset), asset);
    assert.ok(added.every(asset => !asset.includes('/api/') && !asset.includes('state')));
    handlers.activate({waitUntil: promise => pending = promise}); await pending;
    assert.deepEqual(deleted, ['aqualight-ble-v6-previous']);
    assert.deepEqual(navigated, [scope, scope + 'index.html', refreshURL], 'refresh overview pages and explicit update links');
    oldCaches = ['aqualight-ble-v7-previous'];
    handlers.activate({waitUntil: promise => pending = promise}); await pending;
    assert.equal(navigated.length, 3, 'subsequent releases do not interrupt open pages');
    for (const [url, method, allowed] of [
      ['https://aqualight.test/pilot/index.html', 'GET', true],
      ['https://aqualight.test/pilot/led-strip.html', 'GET', true],
      [new URL(authScript, scope).href, 'GET', true],
      [scope + 'cloud_history.js?v=stale', 'GET', false],
      [scope + '?frissites=1', 'GET', false],
      ['https://aqualight.test/api/state', 'GET', false],
      ['https://aqualight.test/__/firebase/init.json', 'GET', false],
      [scope + 'firebase-sdk.local.json', 'GET', false],
      ['https://aqualight.test/__/auth/handler?state=oauth', 'GET', false],
      ['https://aqualight.test/pilot/index.html?pin=123456', 'GET', false],
      ['https://other.test/pilot/index.html', 'GET', false],
      ['https://aqualight.test/pilot/index.html', 'POST', false]
    ]) {
      let intercepted = false;
      handlers.fetch({request: {url, method}, respondWith: promise => { intercepted = true; pending = promise; }});
      assert.equal(intercepted, allowed); if (intercepted) await pending;
    }
    assert.deepEqual(matched, [scope + 'index.html', scope + 'led-strip.html', new URL(authScript, scope).href]);
    const openOverview = () => handlers.fetch({request: {url: scope, method: 'GET', mode: 'navigate'},
      respondWith: promise => { pending = promise; }});
    openOverview();
    assert.equal((await pending).network, true, 'online overview loads the current deployment');
    online = false;
    openOverview();
    assert.equal((await pending).cached, true, 'offline overview remains available');
    console.log('PASS BLE static export: PWA update from legacy cache, current online overview, offline fallback, and OAuth routes bypass the cache');
  } finally { fs.rmSync(directory, {recursive: true, force: true}); }
}

let suiteCompleted = false;
process.on('beforeExit', () => {
  if (!suiteCompleted) { console.error('FAIL BLE tests ended with an unresolved test promise'); process.exitCode = 1; }
});
(async () => { await protocolTests(); await exportTests(); })()
  .catch(error => { console.error(error); process.exitCode = 1; })
  .finally(() => { suiteCompleted = true; });
