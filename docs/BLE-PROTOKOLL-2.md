# BLE 2. protokoll – aláírt parancsok, rendszerpárosítás nélkül

Állapot (2026. november 23.): a forrás elkészült, a gazdagépes tesztek és mindhárom profil fordítása sikeres (1.5.0, 1.5.0-ble). **Eszközre még nem került, a weboldal nincs közzétéve.**

## Miért

Az 1. protokoll hitelesített, PIN-es Android-párosítást kért. A PIN-ablak, az elavult bond-adat és a firmware 45 másodperces párosítási határideje a „gyorsan megszakad” jelenség lehetséges okai közé tartozik. A 2. protokoll ezért teljesen elhagyja a rendszerszintű párosítást.

## Működés

- **Nincs párosítás.** A GATT-jellemzők nyitottak: INFO és TX olvasható, RX írható.
- **Az olvasás szabad.** A `GET /api/state` kulcs nélkül is válaszol. Az állapotban a Wi-Fi-hálózat neve és a LAN-cím szerepel, jelszó nem.
- **Minden parancs aláírt.** A kérés törzse 64 kisbetűs hexa karakter, utána a JSON-boríték. Az aláírás:
  `HMAC-SHA256(commandKey, "AquaLight-BLE-2" || nonce || kérésazonosító (uint16 LE) || JSON)`.
  Aláírás nélküli vagy hibás POST esetén 401 a válasz, végrehajtás nincs.
- **Visszajátszás elleni védelem.** A `nonce` 16 véletlen bájt, kapcsolatonként új, és az INFO-ban olvasható. Egy kapcsolaton belül a kérésazonosító csak nőhet; ezt az 1. protokoll is így kezelte. Egy elfogott parancs így más kapcsolaton nem érvényes.
- **A foglalt hely felszabadul.** Mivel bárki kapcsolódhat, a firmware bont, ha 120 másodpercig egyetlen keret sem érkezik. A felület 2 másodpercenként kérdez, így ez a rendes használatot nem zavarja.
- **Kulcs.** 128 bites, a két lámpa közös. Vagy véletlen (`commandKey`), vagy egy rövid számjegyű **PIN-ből levezetett** (`pin`, PBKDF2-HMAC-SHA256, 100 000 kör, só: `AquaLight-BLE-2 PIN`). Helye a `.ota-credentials-ble.json`, `0600` jogosultsággal. A régi `passkey` mező átmenetileg megmarad, a firmware már nem használja.
- **PIN (jelenleg: 1111).** Beállítása: `python3 tools/generate_ble_config.py --set-pin 1111`, majd **mindkét lámpát újra kell fordítani és fel kell tölteni**, hogy érvénybe lépjen. **Gyenge:** 4 számjegy csak 10 000 lehetőség. Aki a lámpa közelében rögzít egy aláírt parancsot, a PIN-t gépi találgatással kikövetkeztetheti; a lassú levezetés csak a költségét növeli, nem akadályozza meg. Egy terráriumlámpánál ez vállalt kockázat. Erősebb védelem: hosszabb PIN (legfeljebb 12 számjegy) vagy véletlen kulcs (`--add-command-key`).
- **Telefon.** Az oldalon a „PIN mentése” mezőbe kell beírni a PIN-t (vagy a 32 hexa karakteres kulcsot). Az oldal a PIN-ből ugyanazt a kulcsot vezeti le, és **csak a levezetett kulcsot** tárolja a böngésző `localStorage`-ában, a PIN-t nem. Egyszer megnyitott beállító link is használható (`…#k=<kulcs>`, a fragment nem jut el a szerverig, és betöltéskor törlődik a címsorból). PIN nélkül az oldal csak olvas, az órát sem állítja.

Megosztott, egymástól független ellenőrző vektor: Python `hmac`, C++ `aqua::HmacSha256` és Web Crypto (`test_ble_link.py`, `test_ble_ui.cjs`).

## Bevezetési sorrend

Az új oldal az 1.4.x firmware-rel nem tud kommunikálni (a „régi, PIN-es firmware” üzenetet adja). A szalag csak a BLE-ről indított hotspoton át frissíthető. Ezért a sorrend kötött:

1. **Terrárium, USB:** `pio run -e aqualight -t upload`. Ellenőrzés: verzió 1.5.0, növekvő üzemidő, PWM-ciklusok, AUTO.
2. **Próba a Macen, az oldal közzététele előtt:** `python3 -m http.server -d ble-web/dist 8000`, majd a Mac Chrome-ban a `http://localhost:8000/#k=…` cím. A localhost biztonságos környezet, a Web Bluetooth működik. Ellenőrizni: a csatlakozás PIN nélkül megy; kulcs nélkül olvasás igen, parancs nem (401); kulccsal mód, idő és program állítható; 120 másodperc csend után a firmware bont.
3. **Szalag, OTA:** a **még közzétett régi oldallal** indítsd a karbantartási hotspotot, és töltsd fel az 1.5.0-s `aqualight1ch` képet. Ezt az új oldal közzététele előtt kell megtenni.
4. **Az oldal közzététele** (`ble-web/dist`).
5. **Telefon:** az Android Bluetooth-beállításaiban felejtsd el a két AquaLight-eszközt, mert a régi bond már felesleges. Utána az oldalon írd be egyszer a PIN-t.

A régi `passkey` mezőt csak akkor töröld, ha mindkét eszköz már 1.5.0-t futtat.

## Állapot-hirdetés (broadcast) és Mac-es naplózó

Állapot (2026. november 26.): a terrárium **1.5.0 helyi OTA-val felkerült**, és a hirdetés valódi eszközön igazolt: a Mac-es naplózó látta az `AquaTerrarium` eszközt, a csomag mezői (mód, hőmérséklet, páratartalom, kimenet, jelzők, üzemidő, chiphőmérséklet) megegyeztek az `/api/state` értékeivel. A szalag még 1.4.3, rajta a hirdetés és a 2. protokoll nincs.

A lámpa a scan response-ban, a név mellett 14 bájt gyártói adatot hirdet (`src/ble_broadcast.h`, cég-azonosító `0xFFFF`, 5 másodpercenként frissítve). Kapcsolat, kulcs és Wi-Fi nélkül olvasható:

| Bájt | Tartalom |
|---|---|
| 0–1 | cég-azonosító `0xFFFF` |
| 2 | formátum (1) |
| 3 | jelzők: óra érvényes, szenzor ok, PWM ok, tároló ok; a 4–5. biten a mód (0 OFF, 1 kézi, 2 AUTO) |
| 4–5 | üzemidő másodpercben (16 bit, 65536 mp után körbefordul) |
| 6–7 | hőmérséklet, 0,01 °C (`0x8000` = nincs érvényes mérés) |
| 8–9 | páratartalom, 0,01 % (`0xFFFF` = nincs érvényes mérés) |
| 10–11 | meleg és hideg csatorna kimenete, % |
| 12 | az utolsó szenzormintától eltelt idő mp-ben (255 = még nem volt) |
| 13 | az ESP32-C3 beépített (lapka-)hőmérője, egész °C + 40 (255 = nem elérhető) |

A 31 bájtos scan response miatt az eszköznevek 13 karakterre rövidültek: **AquaTerrarium** és **Aqua szalag**. A napi görbe nem fér bele, az továbbra is kapcsolaton olvasható. **Kapcsolódott telefon mellett a lámpa nem hirdet**, ilyenkor a napló „gapSec” hézagot jelez.

Mac-es naplózó (csak figyel, sosem kapcsolódik, így nem foglalja el a lámpa egyetlen kapcsolati helyét):

```sh
swiftc -O tools/ble_log.swift -o /tmp/ble_log
/tmp/ble_log --output diagnostics/ble-log.jsonl          # Ctrl+C-ig fut
/tmp/ble_log --decode ffff012f740e040a660d32280251  # egy csomag dekódolása, Bluetooth nélkül
```

Soronként egy JSON. Új sor készül, ha a mód, a mérés, a kimenet vagy valamelyik jelző változik, 60 másodpercenként (`--every`) életjelként, 30 másodpercnél hosszabb kimaradás után (`gapSec`), és ha az üzemidő visszafelé ugrik (`resetSuspected`, a körbefordulás kizárva). A terminálnak Bluetooth-engedély kell. Egy éjszakai futtatáshoz használj `caffeinate -i`-t, hogy a gép ne aludjon el.

**A beépített hőmérő** a lapka (die) hőmérsékletét adja, nem a levegőét: rádiózás és terhelés közben a levegőnél több fokkal melegebb, pontossága kb. 1–2 °C. Egész fokra kerekítve szerepel a hirdetésben és a naplóban, a `/api/state` `chipTemperature` mezőjében tizedekkel (`null`, ha nem olvasható). Nem helyettesíti az AHT20-at; a lapka melegedésének és a terhelésnek a jelzésére való. A kiolvasás 5 másodpercre gyorsítótárazott, és csak a főciklusból történik.

## Wi-Fi ablak a terráriumon, takarékos rádió

Állapot (2026. november 26.): a forrás és a tesztek készen vannak, **a terráriumra még nincs feltöltve**.

A terrárium már nem tart folyamatos router-kapcsolatot, mert ez melegítette a boardot (a Wi-Fi modem-alvás ki volt kapcsolva). A router-kapcsolat csak ablakokban él (`StaWindowPolicy`, `src/board_policy.h`):
- **indulás után 10 percig** (ekkor jut NTP-hez, és ekkor érhető el a webfelület, a helyi OTA és a telnet),
- **a telefonos oldal „Karbantartási ablak indítása” gombjára** 10 percre (ugyanaz a `POST /api/maintenance/ap`, mint a szalagnál, de a terráriumon nem hotspotot, hanem Wi-Fi ablakot nyit); aktív feltöltés mellett tovább nyitva marad,
- **ha nincs érvényes óra**, addig, amíg az NTP vagy a telefon be nem állítja,
- **naponta egyszer** legfeljebb 3 percre az óra újraszinkronizálásához (ha nem sikerül, egy óra múlva újra).

Közben az ESP-NOW (szalag) és a BLE változatlanul működik, a világítást ez nem érinti. A szándékos Wi-Fi-szünet nem számít kimaradásnak: nincs helyreállító újraindítás, és a szalag nem nyitja meg a tartalék hotspotját (a master ilyenkor „hálózat rendben”-nek jelenti magát, ha van beállított Wi-Fi).

Egyéb rádiós/hő csökkentés: a CPU 80 MHz-en jár (korábban 160), a BLE-hirdetés 250–300 ms-onként történik (korábban a NimBLE alapértelmezett 30–60 ms-e; az 1 s-os próba túl lassúnak bizonyult, a friss állapot csak 1–1,5 percenként ért át), és a hirdetés csak a változatlan, 5 másodpercenkénti csomagot frissíti.

**Amit ez nem szüntet meg:** az ESP-NOW miatt a rádió vevője folyamatosan figyel. Ennek csökkentése (ébrenléti ablakok) a protokoll átszervezését igényli, külön terv és mérés kell hozzá.

## Közzététel és áttekintő oldal

Az oldal a **https://led-control-terrarium1.web.app/** címen érhető el (Firebase Hosting, `terrarium1` projekt, `led-control-terrarium1` oldal; a `firebase.json` csak ezt az oldalt célozza, a projekt többi erőforrását és a BeeScale oldalát nem érinti). Közzététel: `python3 tools/export_ble_ui.py` majd `firebase deploy --only hosting --project terrarium1`.

- `/` **áttekintés:** mindkét lámpa hirdetett állapota kapcsolódás nélkül. Mindkét lámpát egyszer ki kell választani (`watchAdvertisements()`); ahol a böngésző engedi (`getDevices()`), a következő megnyitáskor magától folytatja.
- `/terrarium.html`, `/led-strip.html`: vezérlés (PIN, mód, program, óra, karbantartás).
- **Egyszerre egy kapcsolat:** a lámpa csatlakoztatott telefon mellett nem hirdet, ezért amíg az egyik lámpát vezérled, annak a kártyája az áttekintőn elhallgat; a másik lámpáé tovább él, ha külön böngészőlapon nyitva marad.
- A régi, `chatgpt.site` alatti oldal a PIN-es protokollt beszéli, a 1.5.0-s lámpákkal nem működik.

### Mérés, 2026. november 26. (terrárium az ablakos firmware-rel)

- A Wi-Fi-ablak 10 perc után tervezetten bezárult; a LAN-elérés megszűnt, az ESP-NOW és a BLE tovább ment.
- A chiphőmérséklet az ablak bezárulása előtt és után is 74–78 °C volt 77 %-os fényerőnél. A szalag (router nélkül, 160 MHz) ugyanekkor 69–78 °C-ot mért 98 %-on. **A lapka melegét nem a Wi-Fi és nem a CPU adja**, hanem valószínűleg a lámpa háza és a LED-meghajtók. Ellenőrzés: éjszakai napló, amikor az AUTO 0 %-on tartja a fényt.
- A szalag a terrárium újraindulása után a 11-es csatornán ragadt (a terrárium a 4-esen), mert a tartalék hotspotja rögzítette a rádiót. Javítás: a csatornakeresés a hotspotot is viszi, és egy csatlakozott kliens legfeljebb 10 percig tarthatja vissza (`ChannelSearchPolicy::CLIENT_HOLD_MS`). A szalagon csak az új firmware után él.
