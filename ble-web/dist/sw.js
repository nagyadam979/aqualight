'use strict';
const CACHE_PREFIX = 'aqualight-ble-';
const VERSION_PREFIX = CACHE_PREFIX + 'v7-';
const CACHE = VERSION_PREFIX + 'f9de385c6e735f55';
const ASSETS = ["./", "./index.html", "./terrarium.html", "./led-strip.html", "./ble_transport.js", "./aqua_broadcast.js?v=eaaefe6d36bb6192", "./overview.js?v=c96be7a8d4a114bd", "./cloud_history.js?v=f496dc5a07e354e5", "./manifest.webmanifest", "./led-strip.webmanifest", "./icon.svg"];
const overviewPage = url => ['./', './index.html'].some(path => new URL(path, self.registration.scope).href === url.href);
function refreshableOverview(url) {
  if (/^[?]frissites=[a-f0-9]{16}$/.test(url.search)) url.search = '';
  return overviewPage(url);
}
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(ASSETS)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    const previous = (await caches.keys()).filter(name => name.startsWith(CACHE_PREFIX) && name !== CACHE);
    await Promise.all(previous.map(name => caches.delete(name)));
    await self.clients.claim();
    if (previous.some(name => !name.startsWith(VERSION_PREFIX))) {
      for (const client of await self.clients.matchAll({type: 'window'})) {
        // Reload the old overview once. The control pages can have open drafts.
        // A navigation can finish only after this activation is complete.
        if (refreshableOverview(new URL(client.url))) client.navigate(client.url).catch(() => {});
      }
    }
  })());
});
self.addEventListener('fetch', event => {
  const {request} = event;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  const allowed = ASSETS.some(path => new URL(path, self.registration.scope).href === url.href);
  if (!allowed) return; // Never cache API data, arbitrary URLs or credentials.
  const cached = () => caches.open(CACHE).then(cache => cache.match(request));
  if (request.mode === 'navigate' && overviewPage(url)) {
    event.respondWith(fetch(request, {signal: AbortSignal.timeout(2500)}).catch(async error => {
      const response = await cached();
      if (response) return response;
      throw error;
    }));
  } else event.respondWith(cached().then(response => response || fetch(request)));
});
