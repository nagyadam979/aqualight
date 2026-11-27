#!/usr/bin/env node
'use strict';

const assert = require('node:assert/strict');
const {range, measurements, series, start, LIMIT, REFRESH_INTERVAL_MS} = require('./ble-web/cloud_history.js');
const PROJECT = 'demo-aqualight';

const now = 1782345600190;
const period = range(now);
assert.equal(period.end, 1782345600);
assert.equal(period.end - period.start, 48 * 3600);
assert.equal(LIMIT, 289);

const sample = (elapsed, temperatureC, humidityPct) => ({
  windowStart: period.start + elapsed, temperatureC, humidityPct, sampleCount: 30
});
const first = sample(0, 23, 0);
const second = sample(600, 25, 50);
const third = sample(1800, 24, 100);
const rows = measurements([third, second, first, sample(-600, 20, 50), sample(48 * 3600 + 10, 20, 50),
  sample(3000, NaN, 60), sample(3490, 23, 110), {...sample(3600, 24, 48), sampleCount: 0}, null], period);
assert.deepEqual(rows, [first, second, third]);

const temperature = series(rows, 'temperatureC', period);
assert.equal((temperature.path.match(/M/g) || []).length, 2, 'start a new line after more than 10 minutes');
assert.equal((temperature.path.match(/L/g) || []).length, 1, 'join adjacent 10-minute windows');
assert.match(temperature.path, /h0\.5$/, 'show a stand-alone measurement');
assert.ok(!/NaN|Infinity/.test(temperature.path));
assert.deepEqual(temperature.ticks, [25.5, 24.75, 24, 23.25, 22.5]);
assert.deepEqual(series(rows, 'humidityPct', period).ticks, [100, 75, 50, 25, 0]);
for (const humidity of [0, 100]) {
  const edge = series([sample(0, 20, humidity)], 'humidityPct', period);
  assert.ok(!/NaN|Infinity/.test(edge.path));
  assert.equal(edge.ticks.length, 5);
  assert.ok(edge.ticks.every((value, index) => value >= 0 && value <= 100 && (!index || value < edge.ticks[index - 1])));
}

class Element extends EventTarget {
  hidden = true;
  disabled = false;
  attributes = new Map();
  children = [];
  style = {};
  setAttribute(name, value) { this.attributes.set(name, value); }
  removeAttribute(name) { this.attributes.delete(name); }
  replaceChildren(...children) { this.children = children; }
}

const settle = () => new Promise(resolve => setImmediate(resolve));

function mockOverview(rememberedUser, {returnedUser, redirectError, startError, host = 'aqualight.test'} = {}) {
  const byId = Object.fromEntries(['cloudHistory', 'historyStatus', 'historyPlots', 'historySignIn', 'historySignOut', 'historyReload',
    'temperatureHistory', 'humidityHistory'].map(id => [id, new Element()]));
  for (const id of ['temperatureHistory', 'humidityHistory']) {
    const parts = Object.fromEntries(['.history-line', '.history-gridlines', '.history-y', '.history-x', 'svg'].map(selector => [selector, new Element()]));
    byId[id].querySelector = selector => parts[selector];
  }
  byId.historyPlots.querySelectorAll = () => [byId.temperatureHistory, byId.humidityHistory];
  const doc = Object.assign(new EventTarget(), {hidden: false, getElementById: id => byId[id], createElement: () => new Element()});
  const config = {projectId: PROJECT, authDomain: 'firebase.test', apiKey: 'fake-api-key'};
  const sdkBase = new URL('/sdk/', 'https://' + host).href;
  const browser = Object.assign(new EventTarget(), {
    location: new URL('https://' + host + '/'),
    navigator: {onLine: true},
    async fetch(url) {
      if (url === './firebase-sdk.local.json') return {ok: true, json: async () => ({sdkBase})};
      assert.equal(url, '/__/firebase/init.json');
      return {ok: true, json: async () => config};
    }
  });
  const auth = {};
  let user = rememberedUser;
  let onAuthChanged, signInCount = 0, clock = now, pendingRead;
  const requests = [];
  const latest = {windowStart: period.end - 600, temperatureC: 24, humidityPct: 56, sampleCount: 45, uploadedAt: {toMillis: () => now}};
  let latestRows = [latest];
  const appSdk = {initializeApp(options) {
    assert.equal(options.authDomain, browser.location.hostname);
    return options;
  }};
  class GoogleProvider {}
  const authSdk = {
    getAuth: () => auth,
    async getRedirectResult(client) {
      assert.equal(client, auth);
      if (redirectError) throw redirectError;
      if (returnedUser) user = returnedUser;
      return returnedUser ? {user} : null;
    },
    onAuthStateChanged(_auth, observer) { onAuthChanged = observer; queueMicrotask(() => observer(user)); },
    GoogleAuthProvider: GoogleProvider,
    async signInWithRedirect(client, provider) {
      assert.equal(client, auth);
      assert.ok(provider instanceof GoogleProvider);
      signInCount++;
      if (startError) throw startError;
    },
    async signOut() { onAuthChanged(null); }
  };
  const firestore = {
    getFirestore: app => app.projectId,
    collection: (...args) => args,
    where: (...args) => args,
    orderBy: (...args) => args,
    limit: size => size,
    query: (...args) => args,
    async getDocs(query) {
      requests.push(query);
      const results = pendingRead ? await pendingRead : latestRows;
      return {docs: results.map(data => ({data: () => data}))};
    }
  };
  const modules = {'firebase-app.js': appSdk, 'firebase-auth.js': authSdk, 'firebase-firestore-lite.js': firestore};
  return {
    byId, doc, browser, requests, signInCount: () => signInCount,
    updateRows: rows => { latestRows = rows; },
    moveClock: milliseconds => { clock += milliseconds; },
    deferRead: () => { let finish; pendingRead = new Promise(resolve => { finish = resolve; }); return () => finish([latest]); },
    open: async () => {
      await start(doc, browser, {importModule: async url => {
        assert.ok(url.startsWith(sdkBase), 'SDK module comes from the local deployment configuration');
        const module = modules[url.split('/').at(-1)];
        assert.ok(module, 'unexpected module ' + url);
        return module;
      }, now: () => clock});
      await settle();
    }
  };
}

async function startupTests() {
  const remembered = mockOverview({uid: 'owner'});
  const {byId, doc, browser, requests} = remembered;
  await remembered.open();
  assert.equal(remembered.signInCount(), 0);
  assert.equal(byId.historySignIn.hidden, true);
  assert.equal(byId.historyPlots.hidden, false);
  assert.match(byId.historyStatus.textContent, /A legutóbbi mérés feltöltve/);
  assert.match(byId.temperatureHistory.querySelector('.history-line').attributes.get('d'), /^M/);
  assert.match(byId.humidityHistory.querySelector('.history-line').attributes.get('d'), /^M/);
  for (const plot of [byId.temperatureHistory, byId.humidityHistory]) {
    const yLabels = plot.querySelector('.history-y').children;
    assert.equal(new Set(yLabels.map(label => label.textContent)).size, 5);
    assert.deepEqual(yLabels.map(label => label.style.top), ['1%', '25.5%', '50%', '74.5%', '99%']);
    const grid = plot.querySelector('.history-gridlines').attributes.get('d');
    assert.deepEqual([...grid.matchAll(/M0 (\S+)H600/g)].map(match => match[1] + '%'), yLabels.map(label => label.style.top));
  }
  assert.deepEqual(requests, [[[PROJECT, 'aqualightTerrariumMeasurements'], ['windowStart', '>=', period.start],
    ['windowStart', '<=', period.end], ['windowStart', 'desc'], LIMIT]]);

  browser.dispatchEvent(new Event('focus'));
  await settle();
  assert.equal(requests.length, 1, 'recent readings need no extra Firestore request on return');
  remembered.moveClock(REFRESH_INTERVAL_MS);
  doc.hidden = true;
  doc.dispatchEvent(new Event('visibilitychange'));
  await settle();
  assert.equal(requests.length, 1, 'a hidden tab does not refresh');
  doc.hidden = false;
  doc.dispatchEvent(new Event('visibilitychange'));
  browser.dispatchEvent(new Event('focus'));
  await settle();
  assert.equal(requests.length, 2, 'consecutive foreground events coalesce into one read');
  assert.equal(requests[1][2][2], period.end + REFRESH_INTERVAL_MS / 1000);

  remembered.moveClock(REFRESH_INTERVAL_MS);
  remembered.updateRows([]);
  browser.dispatchEvent(Object.assign(new Event('pageshow'), {persisted: true}));
  await settle();
  assert.equal(requests.length, 3, 'returning via the back-forward cache refreshes');
  assert.equal(byId.historyPlots.hidden, true);
  assert.equal(byId.temperatureHistory.querySelector('.history-line').attributes.has('d'), false);
  assert.match(byId.historyStatus.textContent, /nincs feltöltött mérés/);

  const unremembered = mockOverview(null);
  await unremembered.open();
  assert.equal(unremembered.byId.historySignIn.hidden, false);
  assert.equal(unremembered.requests.length, 0, 'do not read Firestore before the first sign-in');
  unremembered.byId.historySignIn.dispatchEvent(new Event('click'));
  await settle();
  assert.equal(unremembered.signInCount(), 1);
  assert.equal(unremembered.byId.historySignIn.disabled, true);
  assert.equal(unremembered.byId.historyPlots.hidden, true);
  assert.match(unremembered.byId.historyStatus.textContent, /Átirányítás/);
  unremembered.browser.dispatchEvent(Object.assign(new Event('pageshow'), {persisted: true}));
  assert.equal(unremembered.byId.historySignIn.disabled, false, 'back navigation releases a cancelled redirect');

  const returned = mockOverview(null, {returnedUser: {uid: 'owner'}});
  await returned.open();
  assert.equal(returned.byId.historyPlots.hidden, false, 'the Google return automatically loads history');
  assert.equal(returned.requests.length, 1);

  const completeRead = returned.deferRead();
  returned.byId.historyReload.dispatchEvent(new Event('click'));
  await settle();
  assert.equal(returned.requests.length, 2);
  returned.byId.historySignOut.dispatchEvent(new Event('click'));
  completeRead();
  await settle();
  assert.equal(returned.byId.historyPlots.hidden, true, 'late responses must never redraw after sign-out');
  assert.equal(returned.byId.humidityHistory.querySelector('.history-line').attributes.has('d'), false);
  assert.match(returned.byId.historyStatus.textContent, /jelentkezz be Google-fiókkal/);

  const failed = mockOverview(null, {redirectError: {code: 'auth/internal-error'}, startError: {code: 'auth/unauthorized-domain'}});
  await failed.open();
  assert.match(failed.byId.historyStatus.textContent, /auth\/internal-error/);
  assert.equal(failed.byId.historySignIn.disabled, false);
  failed.byId.historySignIn.dispatchEvent(new Event('click'));
  await settle();
  assert.match(failed.byId.historyStatus.textContent, /ehhez a webcímhez nincs engedélyezve/);
  assert.match(failed.byId.historyStatus.textContent, /aqualight\.test/);
  assert.equal(failed.byId.historySignIn.disabled, false);

  const alias = mockOverview(null, {host: 'other-aqualight.test', returnedUser: {uid: 'owner'}});
  await alias.open();
  assert.equal(alias.byId.historyPlots.hidden, false, 'the alternate Hosting domain uses its own redirect helper');
}

startupTests().then(() => {
  console.log('PASS cloud history: startup, same-origin Google redirect and return, cancellation and errors, 48-hour charts and refresh');
}).catch(error => { console.error(error); process.exitCode = 1; });
