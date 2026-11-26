/* DOM binding of the overview page: one card per lamp, each fed by a passive
 * BroadcastWatcher. Rendering is a pure function so it can be tested without a DOM. */
(function (root) {
  'use strict';
  const MODE_LABELS = {off: 'Kikapcsolva', manual: 'Kézi', auto: 'Automata', unknown: 'Ismeretlen'};
  const STALE_AFTER_SECONDS = 20;

  const number = (value, digits, unit) => value === null ? '—' : value.toFixed(digits) + unit;
  function uptimeText(seconds) {
    // The lamp reports uptime modulo 65536 s (about 18 h).
    const hours = Math.floor(seconds / 3600), minutes = Math.floor(seconds % 3600 / 60);
    return (hours ? hours + ' ó ' : '') + minutes + ' p' + (seconds >= 65000 ? ' (körbefordulhat)' : '');
  }
  function healthText(status) {
    const problems = [];
    if (!status.sensorOk) problems.push('szenzor');
    if (!status.pwmOk) problems.push('PWM');
    if (!status.storageOk) problems.push('tároló');
    if (!status.clockValid) problems.push('óra');
    return problems.length ? 'Hiba: ' + problems.join(', ') : 'Rendben';
  }

  // Everything the card shows, derived from the watcher state. `single` hides the cool channel.
  function view(watcher, single) {
    if (!watcher.supported) return {pill: 'Nem támogatott', pillClass: '', values: null, note: 'Ez a böngésző nem tud Bluetooth-eszközt figyelni.'};
    if (!watcher.canWatch) return {pill: 'Chrome-beállítás kell', pillClass: 'stale', values: null, blocked: true,
      note: root.AquaBroadcast.FLAG_HINT + ' A vezérlés enélkül is működik.'};
    if (!watcher.watching) return {pill: 'Nincs kiválasztva', pillClass: '', values: null,
      note: watcher.lastError || 'Válaszd ki a lámpát egyszer, utána az oldal figyeli.'};
    const last = watcher.last;
    if (!last) return {pill: 'Várakozás…', pillClass: '', values: null,
      note: 'Még nem érkezett hirdetés. Ha a lámpához éppen csatlakoztatva van egy telefon, az nem hirdet.'};
    const age = watcher.ageSeconds(), stale = age > STALE_AFTER_SECONDS, s = last.status;
    return {
      pill: stale ? 'Nem hirdet · ' + age + ' mp' : 'Élő · ' + age + ' mp', pillClass: stale ? 'stale' : 'live', stale,
      note: stale ? 'A lámpa nem hirdet: lehet, hogy csatlakoztatva van, ki van kapcsolva, vagy nincs hatótávolságban. Az utolsó ismert értékek láthatók.' : '',
      values: {
        temperature: number(s.temperature, 1, ' °C'), humidity: number(s.humidity, 0, ' %'),
        mode: MODE_LABELS[s.mode] || '—', warm: s.warm + ' %', cool: single ? '' : ' · ' + s.cool + ' %',
        health: healthText(s), healthBad: healthText(s) !== 'Rendben',
        chip: number(s.chipTemperature, 0, ' °C'), uptime: uptimeText(s.uptimeSec),
        rssi: last.rssi === null ? '—' : last.rssi + ' dBm'
      }
    };
  }

  function bind(card, watcher, options) {
    const part = name => card.querySelector('[data-role="' + name + '"]');
    const single = !!options.single;
    part('control').href = card.dataset.control;
    const render = () => {
      const v = view(watcher, single);
      part('pill').textContent = v.pill; part('pill').className = 'pill' + (v.pillClass ? ' ' + v.pillClass : '');
      part('note').textContent = v.note; part('note').hidden = !v.note;
      part('values').hidden = !v.values;
      part('values').classList.toggle('stale-values', !!v.stale);
      if (v.values) {
        for (const key of ['temperature', 'humidity', 'mode', 'warm', 'chip', 'uptime', 'rssi', 'health']) part(key).textContent = v.values[key];
        part('health').classList.toggle('bad', v.values.healthBad);
        part('cool').textContent = v.values.cool;
      }
      part('choose').textContent = watcher.watching ? 'Másik eszköz kiválasztása' : 'Eszköz kiválasztása és figyelés';
      part('choose').disabled = !!v.blocked;
      if (part('chooseAll')) part('chooseAll').disabled = !!v.blocked;
    };
    watcher.addEventListener('update', render);
    watcher.addEventListener('state', render);
    // Errors are kept by the watcher (lastError) so the periodic render shows them.
    const choose = all => async () => { try { await watcher.choose(all); } catch { render(); } };
    part('choose').addEventListener('click', choose(false));
    if (part('chooseAll')) part('chooseAll').addEventListener('click', choose(true));
    options.setInterval(render, 1000); // Keeps "N mp" and the stale state current.
    render();
    return render;
  }

  function start(doc, bluetooth) {
    const lamps = [['card-terrarium', false], ['card-strip', true]];
    const supported = !!(bluetooth && typeof bluetooth.requestDevice === 'function') && root.isSecureContext !== false;
    doc.getElementById('unsupported').hidden = supported;
    for (const [id, single] of lamps) {
      const card = doc.getElementById(id);
      const watcher = new root.AquaBroadcast.BroadcastWatcher({namePrefix: card.dataset.prefix, bluetooth: supported ? bluetooth : null});
      bind(card, watcher, {single, setInterval: (fn, ms) => root.setInterval(fn, ms)});
      if (supported) watcher.resume();
    }
  }

  root.AquaOverview = {view, healthText, uptimeText, bind, start, STALE_AFTER_SECONDS};
  if (typeof module !== 'undefined' && module.exports) module.exports = root.AquaOverview;
  else if (root.document) start(root.document, root.navigator && root.navigator.bluetooth);
})(typeof window !== 'undefined' ? window : globalThis);
