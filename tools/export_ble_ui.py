#!/usr/bin/env python3
"""Export the overview page plus the terrarium and LED-strip UIs as an offline-capable BLE-only web app.

This writes static UI assets only. Pairing PINs, device identifiers, hardware
state and credentials are never read by the exporter or cached by the worker.
"""
from pathlib import Path
import argparse
import hashlib
import importlib.util
import json
import shutil
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("generate_web_assets", ROOT / "tools/generate_web_assets.py")
assets = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(assets)

ICON = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192"><rect width="192" height="192" rx="38" fill="#0b1116"/><g fill="none" stroke-width="10" stroke-linecap="round"><path d="M48 88a48 48 0 0 1 96 0" stroke="#d898f4"/><path d="M30 120c26-24 44 24 70 0s44 24 70 0M48 151c20-18 38 18 58 0s38 18 58 0" stroke="#81cdec"/></g></svg>'''


def export(output: Path) -> dict:
    source = (ROOT / "src/web_ui.h").read_text(encoding="utf-8")
    head = '''<link rel="manifest" href="./manifest.webmanifest">
<link rel="icon" href="./icon.svg" type="image/svg+xml">
<meta name="mobile-web-app-capable" content="yes">
<script>window.AQUA_BLE_MODE = true; document.documentElement.dataset.transport = 'ble';</script>
<script src="./ble_transport.js"></script>
<style>html[data-transport="ble"] #networkSettings,html[data-transport="ble"] #firmwareUpdateSection,html[data-transport="ble"] .localTelnet,html[data-transport="ble"] #meshSection{display:none!important}</style>
'''
    worker_registration = '''<script>
if ('serviceWorker' in navigator) window.addEventListener('load', () => {
  navigator.serviceWorker.register('./sw.js', {updateViaCache: 'none'}).then(async () => {
    await navigator.serviceWorker.ready;
    const status = document.getElementById('bleOfflineReady');
    if (status) status.textContent = 'A felület az első betöltés után internet nélkül is megnyitható. A vezérléshez Bluetooth-kapcsolat szükséges.';
  }).catch(() => {
    const status = document.getElementById('bleOfflineReady');
    if (status) status.textContent = 'Az offline felület még nem készült el. A következő megnyitáshoz internet szükséges.';
  });
});
</script>
'''
    manifest = {
        "name": "AquaLight", "short_name": "AquaLight", "lang": "hu",
        "id": "./", "start_url": "./", "scope": "./", "display": "standalone",
        "background_color": "#0b1116", "theme_color": "#0b1116",
        "icons": [{"src": "icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}],
    }
    output.mkdir(parents=True, exist_ok=True)
    sdk_source = ROOT / "ble-web/firebase-sdk.local.json"
    if sdk_source.is_file():
        sdk_config = json.loads(sdk_source.read_text(encoding="utf-8"))
        base = sdk_config.get("sdkBase") if isinstance(sdk_config, dict) else None
        url = urlsplit(base) if isinstance(base, str) else None
        if (not url or sdk_config.keys() != {"sdkBase"} or url.scheme != "https" or not url.hostname
                or url.username or url.password or url.query or url.fragment or not url.path.endswith("/")):
            raise ValueError("Invalid public Firebase SDK configuration")
        (output / sdk_source.name).write_text(json.dumps({"sdkBase": base}) + "\n", encoding="utf-8")
    for channels, filename, other, label in [
        (2, "terrarium.html", "led-strip.html", "led-szallag · 1 csatorna"),
        (1, "led-strip.html", "terrarium.html", "terrárium · 2 csatorna"),
    ]:
        page = assets.render_asset(source, "INDEX_HTML", channels, "led-control").decode("utf-8")
        target_head = head if channels == 2 else head.replace('manifest.webmanifest', 'led-strip.webmanifest')
        page = page.replace("</head>", target_head + "</head>", 1)
        switch = (f'<p class="subtle"><a href="./">← Áttekintés: mindkét lámpa élő állapota</a> · Másik vezérlő: <a href="./{other}">{label}</a>. '
                  'Váltás előtt mentsd a programot, hogy a szerkesztés megmaradjon.</p>')
        page = page.replace('<p id="bleOfflineReady"', switch + '<p id="bleOfflineReady"', 1)
        page = page.replace("</body>", worker_registration + "</body>", 1)
        (output / filename).write_text(page, encoding="utf-8")
    (output / "manifest.webmanifest").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    strip_manifest = {**manifest, "name": "AquaLight · led-szallag", "short_name": "led-szallag",
                      "id": "./led-strip.html", "start_url": "./led-strip.html"}
    (output / "led-strip.webmanifest").write_text(json.dumps(strip_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "icon.svg").write_text(ICON, encoding="utf-8")
    # The root page is the overview: both lamps' passive status, and links to each control page.
    overview_scripts = ["aqua_broadcast.js", "overview.js", "cloud_history.js"]
    scripts = ["ble_transport.js", *overview_scripts]
    for name in scripts:
        shutil.copyfile(ROOT / "ble-web" / name, output / name)
    overview = (ROOT / "ble-web/overview.html").read_text(encoding="utf-8")
    overview_urls = {}
    for name in overview_scripts:
        version = hashlib.sha256((output / name).read_bytes()).hexdigest()[:16]
        overview_urls[name] = f"./{name}?v={version}"
        overview = overview.replace(f'src="./{name}"', f'src="{overview_urls[name]}"')
    public_files = ["index.html", "terrarium.html", "led-strip.html", *scripts,
                    "manifest.webmanifest", "led-strip.webmanifest", "icon.svg"]
    cache_urls = ["./", *(overview_urls.get(name, "./" + name) for name in public_files)]
    digest = hashlib.sha256(overview.encode("utf-8") + b"".join(
        (output / name).read_bytes() for name in public_files if name != "index.html"
    )).hexdigest()[:16]
    (output / "index.html").write_text(overview.replace("__AQUA_BUILD__", digest), encoding="utf-8")
    worker = ''''use strict';
const CACHE_PREFIX = 'aqualight-ble-';
const VERSION_PREFIX = CACHE_PREFIX + 'v7-';
const CACHE = VERSION_PREFIX + '__HASH__';
const ASSETS = __ASSETS__;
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
'''.replace("__HASH__", digest).replace("__ASSETS__", json.dumps(cache_urls))
    (output / "sw.js").write_text(worker, encoding="utf-8")
    return {"directory": str(output), "cacheVersion": digest,
            "files": {name: (output / name).stat().st_size for name in public_files + ["sw.js"]}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "ble-web/dist")
    args = parser.parse_args()
    print(json.dumps(export(args.output), ensure_ascii=False, indent=2))
