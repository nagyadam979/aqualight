'use strict';
const CACHE = 'aqualight-ble-89e35f2ae2762c9d';
const ASSETS = ['./', './index.html', './terrarium.html', './led-strip.html', './ble_transport.js', './aqua_broadcast.js', './overview.js', './manifest.webmanifest', './led-strip.webmanifest', './icon.svg'];
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(ASSETS)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(names => Promise.all(names.filter(name => name.startsWith('aqualight-ble-') && name !== CACHE).map(name => caches.delete(name)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', event => {
  if (event.request.method !== 'GET') return;
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin || url.search) return;
  const allowed = ASSETS.some(path => new URL(path, self.registration.scope).href === url.href);
  if (!allowed) return; // Never cache API data, arbitrary URLs or credentials.
  event.respondWith(caches.open(CACHE).then(async cache => (await cache.match(event.request)) || fetch(event.request)));
});
