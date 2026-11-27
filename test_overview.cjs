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
  constructor(name, options = {}) {
    super(); this.name = name; this.id = options.id; this.watched = 0; this.unwatched = 0; this.options = options;
    this.watchingAdvertisements = false;
  }
  async watchAdvertisements({signal}) {
    if (this.options.failWatch) throw new Error('watch failed');
    ++this.watched;
    this.watchingAdvertisements = true;
    signal.addEventListener('abort', () => { ++this.unwatched; this.watchingAdvertisements = false; }, {once: true});
  }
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
  assert.deepEqual(requested[1], {acceptAllDevices: true, optionalServices: [SERVICE], optionalManufacturerData: [0xFFFF]}, 'unfiltered search');
  const updates = []; watcher.addEventListener('update', () => updates.push(watcher.last.status.temperature));
  device.advertise(TYPICAL); assert.deepEqual(updates, [25.64]);
  assert.equal(watcher.last.rssi, -66); assert.equal(watcher.last.name, 'AquaTerrarium');
  now += 4400; assert.equal(watcher.ageSeconds(), 4);
  device.advertise('01000000000000000000000000'.slice(0, 24), -70, 0x004C); // Other company: ignored.
  device.advertise('02ffffff', -60); device.advertise(TYPICAL.slice(0, 20)); // Invalid payloads: ignored.
  assert.equal(updates.length, 1);
  // Choosing again replaces the old device and stops listening to it.
  const other = new FakeDevice('AquaTerrarium'); bluetooth.requestDevice = async () => other;
  await watcher.choose(); assert.equal(watcher.last, null, 'a replacement does not display a different device’s last packet');
  device.advertise(TYPICAL); assert.equal(updates.length, 1); other.advertise(TYPICAL); assert.equal(updates.length, 2);
  const wrong = new FakeDevice('Aqua szalag'); bluetooth.requestDevice = async () => wrong;
  await assert.rejects(watcher.choose(true), /AquaTerrarium/);
  assert.equal(wrong.watched, 0); assert.equal(watcher.device, other);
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

  let finishLookup;
  const previouslyGranted = new Promise(resolve => { finishLookup = resolve; });
  const manual = new BroadcastWatcher({namePrefix: 'AquaTerrarium', canWatch: true,
    bluetooth: {requestDevice: async () => other, getDevices: () => previouslyGranted}});
  const resume = manual.resume();
  await manual.choose();
  finishLookup([terrarium]);
  assert.equal(await resume, false);
  assert.equal(terrarium.watched, 0, 'a delayed permission lookup must not replace a manual choice');
  assert.equal(manual.device, other);
  manual.stop();
}

async function savedChoiceTests() {
  const selections = new Map();
  const storage = {
    getItem: key => selections.get(key),
    setItem: (key, value) => selections.set(key, value)
  };
  const names = ['AquaTerrarium', 'Aqua szalag'];
  const picked = names.map((name, index) => new FakeDevice(name, {id: 'grant-' + index}));
  const bluetooth = {requestDevice: async () => picked.shift()};
  const watcher = namePrefix => new BroadcastWatcher({namePrefix, bluetooth, storage, canWatch: true});
  for (const name of names) {
    const first = watcher(name);
    await first.choose();
    first.stop();
  }
  const granted = names.map((_, index) => new FakeDevice(undefined, {id: 'grant-' + index}));
  const duplicate = new FakeDevice(names[0], {id: 'unrelated-grant'});
  bluetooth.requestDevice = () => assert.fail('Reload must not prompt for Bluetooth');
  bluetooth.getDevices = async () => [duplicate, ...granted.slice().reverse()];
  const reopened = names.map(watcher);
  assert.deepEqual(await Promise.all(reopened.map(item => item.resume())), [true, true]);
  assert.deepEqual(reopened.map(item => item.device), granted, 'use the original device per card even when Chrome omits names');
  assert.equal(duplicate.watched, 0);
  reopened.forEach(item => item.pause());
  bluetooth.getDevices = async () => [duplicate];
  assert.equal(await reopened[0].resume(), false);
  assert.match(overview.view(reopened[0], false).note, /másik azonosítóval/);
  assert.equal(duplicate.watched, 0, 'do not substitute a different same-name device after revocation');
  bluetooth.getDevices = async () => [];
  assert.equal(await reopened[0].resume(), false);
  assert.match(overview.view(reopened[0], false).note, /nem adott vissza mentett Bluetooth-engedélyt/);
}

function viewTests() {
  let now = 0;
  const device = new FakeDevice('AquaTerrarium');
  const watcher = new BroadcastWatcher({namePrefix: 'AquaTerrarium', now: () => now, bluetooth: {requestDevice: async () => device}, canWatch: true});
  assert.equal(overview.view(new BroadcastWatcher({namePrefix: 'x', bluetooth: null}), false).pill, 'Nem támogatott');
  assert.equal(overview.view(watcher, false).pill, 'Nincs kiválasztva');
  return watcher.choose().then(() => {
    let v = overview.view(watcher, false);
    assert.equal(v.pill, 'Várakozás…'); assert.match(v.note, /nincs hozzá Bluetooth-kapcsolat/); assert.equal(v.values, null);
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
  assert.equal(v.blocked, true); assert.match(v.note, /enable-web-bluetooth-new-permissions-backend/);
  await assert.rejects(blocked.choose(), /enable-web-bluetooth-new-permissions-backend/); assert.equal(asked, 0);
  assert.equal(await new BroadcastWatcher({namePrefix: 'Aqua szalag', canWatch: false, bluetooth: {requestDevice() {}, getDevices: async () => [new FakeDevice('Aqua szalag')]}}).resume(), false);
  // Errors survive the once-a-second re-render; closing the chooser is not an error.
  const failing = new BroadcastWatcher({namePrefix: 'AquaTerrarium', canWatch: true, bluetooth: {requestDevice: async () => new FakeDevice('AquaTerrarium', {failWatch: true})}});
  await assert.rejects(failing.choose(), /watch failed/);
  assert.equal(overview.view(failing, false).note, 'watch failed'); assert.equal(overview.view(failing, false).note, 'watch failed');
  const closed = new BroadcastWatcher({namePrefix: 'AquaTerrarium', canWatch: true, bluetooth: {requestDevice: async () => { const e = new Error('x'); e.name = 'NotFoundError'; throw e; }}});
  await assert.rejects(closed.choose()); assert.equal(closed.lastError, '');
}

async function startupTests() {
  const terrarium = new FakeDevice('AquaTerrarium'), strip = new FakeDevice('Aqua szalag');
  function card(prefix) {
    const parts = new Map();
    const part = role => {
      if (!parts.has(role)) parts.set(role, Object.assign(new EventTarget(), {classList: {toggle() {}}}));
      return parts.get(role);
    };
    return {dataset: {prefix, control: '#'}, part, querySelector: selector => part(selector.split('"')[1])};
  }
  const terrariumCard = card(terrarium.name), stripCard = card(strip.name);
  const elements = {'card-terrarium': terrariumCard, 'card-strip': stripCard, unsupported: {}, appOrigin: {}, appMode: {}, appGrants: {}};
  const document = Object.assign(new EventTarget(), {hidden: false, hasFocus: () => false, getElementById: id => elements[id]});
  const windowEvents = new EventTarget();
  const intervals = new Map(), timeouts = new Map();
  let timerId = 0, lookups = 0;
  const testGlobals = {BluetoothDevice: FakeDevice, addEventListener: windowEvents.addEventListener.bind(windowEvents),
    location: {origin: 'https://aqualight.test'}, matchMedia: query => ({matches: query === '(display-mode: standalone)'}),
    setInterval: (callback, delay) => intervals.set(delay, callback),
    setTimeout: callback => { timeouts.set(++timerId, callback); return timerId; },
    clearTimeout: id => timeouts.delete(id)};
  const previous = Object.fromEntries(Object.keys(testGlobals).map(key => [key, globalThis[key]]));
  Object.assign(globalThis, testGlobals);
  try {
    let visibleDevices = [];
    const bluetooth = {requestDevice() { assert.fail('startup opens no chooser'); }, getDevices: async () => { ++lookups; return visibleDevices; }};
    assert.deepEqual(await overview.start(document, bluetooth), [false, false]);
    assert.equal(elements.appGrants.textContent, '0 eszköz');
    assert.equal(elements.appOrigin.textContent, 'https://aqualight.test');
    assert.equal(elements.appMode.textContent, 'Telepített app');
    assert.equal(lookups, 1, 'a visible standalone launch can restore grants before its document receives focus');
    visibleDevices = [strip, terrarium];
    await timeouts.get(timerId)();
    assert.equal(elements.appGrants.textContent, '2 eszköz');
    assert.equal(lookups, 2, 'one automatic retry covers a slow browser Bluetooth startup');
    assert.equal(terrarium.watched, 1); assert.equal(strip.watched, 1);
    terrarium.advertise(TYPICAL); strip.advertise(TYPICAL);
    assert.match(terrariumCard.part('pill').textContent, /Élő/);
    assert.match(stripCard.part('pill').textContent, /Élő/);
    assert.equal(terrariumCard.part('cool').textContent, ' · 40 %');
    assert.equal(stripCard.part('cool').textContent, '');
    windowEvents.dispatchEvent(new Event('blur'));
    assert.equal(terrarium.unwatched, 1); assert.equal(strip.unwatched, 1);
    windowEvents.dispatchEvent(new Event('focus'));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(terrarium.watched, 2); assert.equal(strip.watched, 2);
    terrarium.watchingAdvertisements = false;
    intervals.get(4000)();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(terrarium.watched, 3, 'reattach when Chrome silently ends the receiver');
    assert.equal(strip.watched, 2, 'leave the other receiver active');
    document.hidden = true;
    document.dispatchEvent(new Event('visibilitychange'));
    const beforeHidden = lookups;
    windowEvents.dispatchEvent(new Event('pageshow'));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(lookups, beforeHidden, 'a hidden document does not look up or watch Bluetooth devices');
  } finally {
    Object.assign(globalThis, previous);
  }
}

(async () => {
  await flagTests();
  decodeTests(); await watcherTests(); await savedChoiceTests(); await viewTests(); await startupTests();
  assert.equal(overview.uptimeText(59), '0 p'); assert.equal(overview.uptimeText(3661), '1 ó 1 p'); assert.match(overview.uptimeText(65400), /körbefordulhat/);
  console.log('PASS overview: firmware vectors, saved per-board grants, visible standalone startup before focus, silent scan recovery and live rendering');
})().catch(error => { console.error(error); process.exitCode = 1; });
