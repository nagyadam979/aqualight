/* Read-only history for the signed-in owner. The BLE overview runs independently. */
(function (root) {
  'use strict';
  const COLLECTION = 'aqualightTerrariumMeasurements';
  const HOURS = 48, WINDOW_SECONDS = 600, LIMIT = HOURS * 3600 / WINDOW_SECONDS + 1;
  const REFRESH_INTERVAL_MS = 5 * 60 * 1000;
  const PLOT_TOP = 1, PLOT_HEIGHT = 98;
  const Y_FRACTIONS = [0, 0.25, 0.5, 0.75, 1];
  const Y_POSITIONS = Y_FRACTIONS.map(fraction => PLOT_TOP + PLOT_HEIGHT * fraction);
  const GRID_LINES = Y_POSITIONS.map(y => 'M0 ' + y + 'H600').join(' ') + ' M300 1V99';
  const number = new Intl.NumberFormat('hu-HU', {maximumFractionDigits: 1});
  const axisTime = new Intl.DateTimeFormat('hu-HU', {month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'});
  const uploadTime = new Intl.DateTimeFormat('hu-HU', {dateStyle: 'short', timeStyle: 'short'});

  function range(now = Date.now()) {
    const end = Math.floor(now / 1000);
    return {start: end - HOURS * 3600, end};
  }

  function measurements(values, period) {
    return values.filter(row => Number.isSafeInteger(row?.windowStart) && row.windowStart >= period.start && row.windowStart <= period.end &&
      Number.isFinite(row.temperatureC) && Number.isFinite(row.humidityPct) && row.humidityPct >= 0 && row.humidityPct <= 100 &&
      Number.isSafeInteger(row.sampleCount) && row.sampleCount > 0)
      .sort((a, b) => a.windowStart - b.windowStart);
  }

  function series(rows, field, period) {
    const values = rows.map(row => row[field]);
    const step = field === 'temperatureC' ? 0.5 : 2;
    const minValue = Math.min(...values), maxValue = Math.max(...values);
    let bottom = Math.floor((minValue - step / 2) / step) * step;
    let top = Math.ceil((maxValue + step / 2) / step) * step;
    if (field === 'humidityPct') { bottom = Math.max(0, bottom); top = Math.min(100, top); }
    const path = [];
    for (let i = 0; i < rows.length; i++) {
      const row = rows[i];
      const starts = i === 0 || row.windowStart - rows[i - 1].windowStart > WINDOW_SECONDS;
      const ends = i === rows.length - 1 || rows[i + 1].windowStart - row.windowStart > WINDOW_SECONDS;
      const x = 1 + 598 * (row.windowStart - period.start) / (period.end - period.start);
      const y = PLOT_TOP + PLOT_HEIGHT * (top - row[field]) / (top - bottom);
      path.push((starts ? 'M' : 'L') + x.toFixed(2) + ' ' + y.toFixed(2));
      if (starts && ends) path.push('h0.5');  // Show a single isolated sample as a rounded dot.
    }
    return {path: path.join(' '), ticks: Y_FRACTIONS.map(fraction => top - (top - bottom) * fraction)};
  }

  function draw(doc, id, rows, field, period) {
    const plot = doc.getElementById(id);
    const line = series(rows, field, period);
    const labels = (selector, values) => {
      const elements = values.map(value => {
        const label = doc.createElement('span');
        label.textContent = value;
        return label;
      });
      plot.querySelector(selector).replaceChildren(...elements);
      return elements;
    };
    labels('.history-y', line.ticks.map(value => number.format(value))).forEach((label, index) => {
      label.style.top = Y_POSITIONS[index] + '%';
    });
    labels('.history-x', [period.start, (period.start + period.end) / 2, period.end]
      .map(value => axisTime.format(value * 1000)));
    plot.querySelector('.history-gridlines').setAttribute('d', GRID_LINES);
    plot.querySelector('.history-line').setAttribute('d', line.path);
    const newest = rows[rows.length - 1][field];
    plot.querySelector('svg').setAttribute('aria-label', (field === 'temperatureC' ? 'Hőmérséklet' : 'Páratartalom') +
      ', 48 órás idősor. Legutóbbi érték ' + number.format(newest) + (field === 'temperatureC' ? ' Celsius-fok.' : ' százalék.'));
  }

  function start(doc, browser = root, {importModule = url => import(url), now = Date.now} = {}) {
    const get = id => doc.getElementById(id);
    const panel = get('cloudHistory');
    if (!panel) return;
    const status = get('historyStatus'), plots = get('historyPlots');
    const signIn = get('historySignIn'), signOut = get('historySignOut'), reload = get('historyReload');
    let client, user, connecting = false, redirecting = false, revision = 0, nextAutoReadAt = 0;
    const message = text => { status.textContent = text; };
    const offline = () => browser.navigator.onLine === false;
    const readError = error => error?.code === 'permission-denied'
      ? 'Az előzmények a terrárium tulajdonosának Google-fiókjával érhetők el.'
      : 'Az előzményeket most nem sikerült letölteni.';
    const loginError = error => {
      if (error?.code === 'auth/unauthorized-domain') {
        const host = browser.location?.hostname;
        return 'A Google-belépés ehhez a webcímhez nincs engedélyezve' + (host ? ' (' + host + ').' : '.');
      }
      if (error?.code === 'auth/web-storage-unsupported') return 'A Google-belépéshez engedélyezd a webhelyadatok tárolását a böngészőben.';
      const code = /^auth\/[a-z-]+$/.test(error?.code) ? ' (' + error.code + ')' : '';
      return 'A Google-belépés most nem sikerült' + code + '.';
    };

    function clearPlots() {
      plots.hidden = true;
      for (const plot of plots.querySelectorAll('figure')) {
        plot.querySelector('.history-line').removeAttribute('d');
        plot.querySelector('svg').removeAttribute('aria-label');
        plot.querySelector('.history-y').replaceChildren();
        plot.querySelector('.history-x').replaceChildren();
      }
    }

    async function readHistory() {
      if (!user) return;
      const request = ++revision;
      message('Előzmények betöltése…');
      reload.disabled = true;
      try {
        if (offline()) throw new Error('offline');
        nextAutoReadAt = now() + REFRESH_INTERVAL_MS;
        const dbSdk = await importModule(client.sdkBase + 'firebase-firestore-lite.js');
        if (request !== revision) return;
        const period = range(now());
        const target = dbSdk.collection(dbSdk.getFirestore(client.app), COLLECTION);
        const query = dbSdk.query(target, dbSdk.where('windowStart', '>=', period.start), dbSdk.where('windowStart', '<=', period.end),
          dbSdk.orderBy('windowStart', 'desc'), dbSdk.limit(LIMIT));
        const result = await dbSdk.getDocs(query);
        if (request !== revision) return;
        const rows = measurements(result.docs.map(doc => doc.data()), period);
        if (!rows.length) {
          clearPlots();
          message('Az elmúlt 48 órából még nincs feltöltött mérés.');
          return;
        }
        draw(doc, 'temperatureHistory', rows, 'temperatureC', period);
        draw(doc, 'humidityHistory', rows, 'humidityPct', period);
        plots.hidden = false;
        const latestUpload = rows[rows.length - 1].uploadedAt?.toMillis?.();
        message(Number.isFinite(latestUpload) ? 'A legutóbbi mérés feltöltve: ' + uploadTime.format(latestUpload) : 'A legutóbbi mérés feltöltési ideje nem érhető el.');
      } catch (error) {
        if (request !== revision) return;
        if (error?.code === 'permission-denied') clearPlots();
        if (offline()) nextAutoReadAt = 0; // Reconnecting should retry an offline read immediately.
        const detail = offline() ? 'Az előzményekhez internetkapcsolat szükséges.' : readError(error);
        message(detail + (plots.hidden ? '' : ' Az utolsó letöltés látható.'));
      } finally {
        if (request === revision) reload.disabled = false;
      }
    }

    function authChanged(current, redirectError) {
      ++revision;
      user = current;
      redirecting = false;
      clearPlots();
      signIn.hidden = !!user;
      signIn.disabled = false;
      signOut.hidden = !user;
      reload.hidden = !user;
      reload.disabled = false;
      if (user) readHistory();
      else if (redirectError) message(loginError(redirectError));
      else message('A hőmérséklet és a páratartalom előzményeihez jelentkezz be Google-fiókkal.');
    }

    async function connect() {
      if (connecting || client) return;
      if (offline()) {
        message('Az előzményekhez internetkapcsolat szükséges.');
        return;
      }
      connecting = true;
      reload.hidden = true;
      message('Előzmények betöltése…');
      try {
        const signal = AbortSignal.timeout(10000);
        const [response, runtime] = await Promise.all([
          browser.fetch('/__/firebase/init.json', {signal}),
          browser.fetch('./firebase-sdk.local.json', {signal})
        ]);
        if (!response.ok || !runtime.ok) throw new Error('Firebase Hosting configuration unavailable');
        const config = await response.json();
        const {sdkBase} = await runtime.json();
        const sdk = new URL(sdkBase);
        if (sdk.protocol !== 'https:' || sdk.username || sdk.password || sdk.search || sdk.hash || !sdk.pathname.endsWith('/'))
          throw new Error('Invalid Firebase SDK base');
        if (!config.projectId || !config.authDomain || !config.apiKey) throw new Error('Firebase Hosting configuration incomplete');
        // Hosting serves the Firebase auth helper at the app's origin, so the
        // redirect can complete without third-party browser storage.
        if (browser.location?.protocol === 'https:' && browser.location.hostname) {
          config.authDomain = browser.location.hostname;
        }
        const [appSdk, authSdk] = await Promise.all([importModule(sdk.href + 'firebase-app.js'), importModule(sdk.href + 'firebase-auth.js')]);
        const app = appSdk.initializeApp(config);
        const auth = authSdk.getAuth(app);
        // Firebase Auth persists the session locally by default in supporting browsers.
        client = {app, auth, authSdk, sdkBase: sdk.href};
        let redirectError;
        try { await authSdk.getRedirectResult(auth); }
        catch (error) { redirectError = error; }
        authSdk.onAuthStateChanged(auth, current => {
          authChanged(current, redirectError);
          redirectError = undefined;
        });
      } catch {
        message(offline() ? 'Az előzményekhez internetkapcsolat szükséges.' : 'Az előzmények szolgáltatása most nem érhető el.');
        reload.hidden = false;
      } finally {
        connecting = false;
      }
    }

    signIn.addEventListener('click', async () => {
      if (!client || redirecting) return;
      const {auth, authSdk} = client;
      redirecting = true;
      signIn.disabled = true;
      message('Átirányítás a Google-belépéshez…');
      try { await authSdk.signInWithRedirect(auth, new authSdk.GoogleAuthProvider()); }
      catch (error) {
        redirecting = false;
        signIn.disabled = false;
        message(loginError(error));
      }
    });
    signOut.addEventListener('click', async () => {
      if (!client) return;
      signOut.disabled = true;
      try { await client.authSdk.signOut(client.auth); }
      catch { message('A kijelentkezés most nem sikerült.'); }
      finally { signOut.disabled = false; }
    });
    reload.addEventListener('click', () => { if (client) readHistory(); else connect(); });
    const refreshIfDue = () => {
      if (user && !doc.hidden && !reload.disabled && !offline() && now() >= nextAutoReadAt) readHistory();
    };
    doc.addEventListener('visibilitychange', refreshIfDue);
    browser.addEventListener('focus', refreshIfDue);
    browser.addEventListener('pageshow', event => {
      if (!event.persisted) return;
      if (redirecting) {
        redirecting = false;
        signIn.disabled = false;
        message('A Google-belépés megszakadt. Újra megpróbálhatod.');
      }
      refreshIfDue();
    });
    browser.addEventListener('online', () => { if (client) refreshIfDue(); else connect(); });
    return connect();
  }

  if (typeof module !== 'undefined' && module.exports) module.exports = {range, measurements, series, start, LIMIT, REFRESH_INTERVAL_MS};
  else if (root.document) start(root.document);
})(typeof window !== 'undefined' ? window : globalThis);
