#!/usr/bin/env node
'use strict';
// Broadcast decoding, the passive watcher and the overview rendering. No radio, no DOM.
const assert = require('assert/strict');
const {decode, BroadcastWatcher, SERVICE, COMPANY_ID} = require('./ble-web/aqua_broadcast.js');
const overview = require('./ble-web/overview.js');

const bytes = hex => Uint8Array.from(hex.match(/../g), x => parseInt(x, 16));
// Same vector as test_ble_broadcast.py (firmware encoder output, company ID removed).
const TYPICAL = '012f740e040a660d32280251';

class FakeDevice extends EventTarget {
  constructor(name, options = {}) { super(); this.name = name; this.watched = 0; this.unwatched = 0; this.options = options; }
  async watchAdvertisements() { if (this.options.failWatch) throw new Error('watch failed'); ++this.watched; }
  unwatchAdvertisements() { ++this.unwatched; }
  advertise(hex, rssi = -66, company = COMPANY_ID) {
    const event = new Event('advertisementreceived');
    const data = new DataView(bytes(hex).buffer);
    Object.assign(event, {manufacturerData: new Map([[company, data]]), rssi, name: this.name});
    this.dispatchEvent(event);
  }
}

function decodeTests() {
  assert.deepEqual({...decode(bytes(TYPICAL))}, {clockValid: true, sensorOk: true, pwmOk: true, storageOk: true, mode: 'auto',
    uptimeSec: 3700, temperature: 25.64, humidity: 34.3, warm: 50, cool: 40, sensorAgeSec: 2, chipTemperature: 41});
  assert.deepEqual({...decode(bytes('010000000080ffff0000ffff'))}, {clockValid: false, sensorOk: false, pwmOk: false, storageOk: false,
    mode: 'off', uptimeSec: 0, temperature: null, humidity: null, warm: 0, cool: 0, sensorAgeSec: null, chipTemperature: null});
  assert.equal(decode(bytes('012f740e040a660d322802')), null, 'too short');
  assert.equal(decode(bytes(TYPICAL + '00')), null, 'too long');
  assert.equal(decode(bytes('022f740e040a660d32280251')), null, 'unknown format');
  assert.equal(decode(bytes('012f740e040a660d65280251')), null, 'warm above 100 %');
  assert.equal(decode(bytes('012f740e040a660d32650251')), null, 'cool above 100 %');
  assert.equal(decode(null), null);
  // Mode is flags bits 4-5: 0 off, 1 manual, 2 auto, 3 unknown.
  for (const [flags, mode] of [[0x00, 'off'], [0x10, 'manual'], [0x20, 'auto'], [0x30, 'unknown'], [0x1f, 'manual']])
    assert.equal(decode(Uint8Array.from([1, flags, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])).mode, mode, String(flags));
}

async function watcherTests() {
  let now = 1000, requested = [];
  const device = new FakeDevice('AquaTerrarium');
  const bluetooth = {requestDevice: async options => { requested.push(options); return device; }};
  const watcher = new BroadcastWatcher({namePrefix: 'AquaTerrarium', bluetooth, now: () => now, canWatch: true});
  assert.equal(watcher.supported, true); assert.equal(watcher.ageSeconds(), null);
  await watcher.choose();
  // The company ID must be requested or Chrome hides the manufacturer data.
  assert.deepEqual(requested[0], {filters: [{services: [SERVICE], namePrefix: 'AquaTerrarium'}], optionalManufacturerData: [0xFFFF]});
  assert.equal(watcher.watching, true); assert.equal(device.watched, 1);
  await watcher.choose(true);
  assert.deepEqual(requested[1], {acceptAllDevices: true, optionalManufacturerData: [0xFFFF]}, 'unfiltered search');
  const updates = []; watcher.addEventListener('update', () => updates.push(watcher.last.status.temperature));
  device.advertise(TYPICAL); assert.deepEqual(updates, [25.64]);
  assert.equal(watcher.last.rssi, -66); assert.equal(watcher.last.name, 'AquaTerrarium');
  now += 4400; assert.equal(watcher.ageSeconds(), 4);
  device.advertise('01000000000000000000000000'.slice(0, 24), -70, 0x004C); // Other company: ignored.
  device.advertise('02ffffff', -60); device.advertise(TYPICAL.slice(0, 20)); // Invalid payloads: ignored.
  assert.equal(updates.length, 1);
  // Choosing again replaces the old device and stops listening to it.
  const other = new FakeDevice('AquaTerrarium'); bluetooth.requestDevice = async () => other;
  await watcher.choose(); device.advertise(TYPICAL); assert.equal(updates.length, 1); other.advertise(TYPICAL); assert.equal(updates.length, 2);
  watcher.stop(); other.advertise(TYPICAL); assert.equal(updates.length, 2); assert.equal(other.unwatched, 1); assert.equal(watcher.watching, false);

  // A failing watchAdvertisements leaves nothing half-attached.
  const broken = new FakeDevice('AquaTerrarium', {failWatch: true}); bluetooth.requestDevice = async () => broken;
  await assert.rejects(watcher.choose(), /watch failed/); assert.equal(watcher.watching, false);
  broken.advertise(TYPICAL); assert.equal(updates.length, 2);
  // No support for watching in this browser.
  bluetooth.requestDevice = async () => ({name: 'AquaTerrarium', addEventListener() {}, removeEventListener() {}});
  await assert.rejects(watcher.choose(), /nem tudja figyelni/);
  assert.equal(new BroadcastWatcher({namePrefix: 'x', bluetooth: null}).supported, false);
  await assert.rejects(new BroadcastWatcher({namePrefix: 'x', bluetooth: null}).choose(), /Android Chrome/);

  // Resume: previously granted devices are picked by name; failures are quiet.
  const granted = new FakeDevice('Aqua szalag'), terrarium = new FakeDevice('AquaTerrarium');
  const resumable = new BroadcastWatcher({namePrefix: 'Aqua szalag', now: () => now, canWatch: true,
    bluetooth: {requestDevice() {}, getDevices: async () => [terrarium, granted]}});
  assert.equal(await resumable.resume(), true); assert.equal(granted.watched, 1); assert.equal(terrarium.watched, 0);
  assert.equal(await new BroadcastWatcher({namePrefix: 'zzz', bluetooth: {requestDevice() {}, getDevices: async () => [granted]}}).resume(), false);
  assert.equal(await new BroadcastWatcher({namePrefix: 'x', bluetooth: {requestDevice() {}}}).resume(), false, 'getDevices unavailable');
  assert.equal(await new BroadcastWatcher({namePrefix: 'x', bluetooth: {requestDevice() {}, getDevices: async () => { throw new Error('no'); }}}).resume(), false);
  assert.equal(await new BroadcastWatcher({namePrefix: 'Aqua', canWatch: true, bluetooth: {requestDevice() {}, getDevices: async () => [new FakeDevice('Aqua x', {failWatch: true})]}}).resume(), false);
}

function viewTests() {
  let now = 0;
  const device = new FakeDevice('AquaTerrarium');
  const watcher = new BroadcastWatcher({namePrefix: 'AquaTerrarium', now: () => now, bluetooth: {requestDevice: async () => device}, canWatch: true});
  assert.equal(overview.view(new BroadcastWatcher({namePrefix: 'x', bluetooth: null}), false).pill, 'Nem támogatott');
  assert.equal(overview.view(watcher, false).pill, 'Nincs kiválasztva');
  return watcher.choose().then(() => {
    let v = overview.view(watcher, false);
    assert.equal(v.pill, 'Várakozás…'); assert.match(v.note, /nem hirdet/); assert.equal(v.values, null);
    device.advertise(TYPICAL, -64); now += 3000;
    v = overview.view(watcher, false);
    assert.equal(v.pill, 'Élő · 3 mp'); assert.equal(v.pillClass, 'live'); assert.equal(v.note, '');
    assert.deepEqual({...v.values}, {temperature: '25.6 °C', humidity: '34 %', mode: 'Automata', warm: '50 %', cool: ' · 40 %',
      health: 'Rendben', healthBad: false, chip: '41 °C', uptime: '1 ó 1 p', rssi: '-64 dBm'});
    assert.equal(overview.view(watcher, true).values.cool, '', 'the strip has no cool channel');
    now += 21000; v = overview.view(watcher, false);
    assert.equal(v.pill, 'Nem hirdet · 24 mp'); assert.equal(v.pillClass, 'stale'); assert.equal(v.stale, true);
    assert.match(v.note, /utolsó ismert értékek/); assert.equal(v.values.temperature, '25.6 °C', 'last known values stay visible');
    device.advertise('010000000080ffff0000ffff'); now += 0;
    v = overview.view(watcher, false);
    assert.equal(v.values.temperature, '—'); assert.equal(v.values.humidity, '—'); assert.equal(v.values.chip, '—'); assert.equal(v.values.mode, 'Kikapcsolva');
    assert.equal(v.values.health, 'Hiba: szenzor, PWM, tároló, óra'); assert.equal(v.values.healthBad, true);
  });
}

async function flagTests() {
  // Without the Chrome flag watchAdvertisements() does not exist: say so up front, never open the chooser.
  let asked = 0;
  const blocked = new BroadcastWatcher({namePrefix: 'AquaTerrarium', canWatch: false, bluetooth: {requestDevice: async () => { ++asked; }}});
  const v = overview.view(blocked, false);
  assert.equal(v.blocked, true); assert.match(v.note, /enable-experimental-web-platform-features/); assert.match(v.note, /vezérlés enélkül is működik/);
  await assert.rejects(blocked.choose(), /enable-experimental-web-platform-features/); assert.equal(asked, 0);
  assert.equal(await new BroadcastWatcher({namePrefix: 'Aqua szalag', canWatch: false, bluetooth: {requestDevice() {}, getDevices: async () => [new FakeDevice('Aqua szalag')]}}).resume(), false);
  // Errors survive the once-a-second re-render; closing the chooser is not an error.
  const failing = new BroadcastWatcher({namePrefix: 'AquaTerrarium', canWatch: true, bluetooth: {requestDevice: async () => new FakeDevice('AquaTerrarium', {failWatch: true})}});
  await assert.rejects(failing.choose(), /watch failed/);
  assert.equal(overview.view(failing, false).note, 'watch failed'); assert.equal(overview.view(failing, false).note, 'watch failed');
  const closed = new BroadcastWatcher({namePrefix: 'AquaTerrarium', canWatch: true, bluetooth: {requestDevice: async () => { const e = new Error('x'); e.name = 'NotFoundError'; throw e; }}});
  await assert.rejects(closed.choose()); assert.equal(closed.lastError, '');
}

(async () => {
  await flagTests();
  decodeTests(); await watcherTests(); await viewTests();
  assert.equal(overview.uptimeText(59), '0 p'); assert.equal(overview.uptimeText(3661), '1 ó 1 p'); assert.match(overview.uptimeText(65400), /körbefordulhat/);
  console.log('PASS overview: firmware-vector decode and rejects, requested company ID, watcher attach/replace/stop/resume/failures, live/stale/invalid rendering');
})().catch(error => { console.error(error); process.exitCode = 1; });
