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
- **Kulcs.** 128 bites véletlen kulcs, a két lámpa közös. Helye a `.ota-credentials-ble.json` `commandKey` mezője, `0600` jogosultsággal. A régi `passkey` mező átmenetileg megmarad, a firmware már nem használja.
- **Telefon.** A kulcsot az oldal a böngésző `localStorage`-ában tárolja. Kétféleképpen adható meg: egyszer megnyitott beállító linkkel (`…#k=<kulcs>`, a fragment nem jut el a szerverig, az oldal betöltéskor törli a címsorból), vagy kézzel a „Kulcs mentése” mezőben. Kulcs nélkül az oldal csak olvas, az órát sem állítja.

Megosztott, egymástól független ellenőrző vektor: Python `hmac`, C++ `aqua::HmacSha256` és Web Crypto (`test_ble_link.py`, `test_ble_ui.cjs`).

## Bevezetési sorrend

Az új oldal az 1.4.x firmware-rel nem tud kommunikálni (a „régi, PIN-es firmware” üzenetet adja). A szalag csak a BLE-ről indított hotspoton át frissíthető. Ezért a sorrend kötött:

1. **Terrárium, USB:** `pio run -e aqualight -t upload`. Ellenőrzés: verzió 1.5.0, növekvő üzemidő, PWM-ciklusok, AUTO.
2. **Próba a Macen, az oldal közzététele előtt:** `python3 -m http.server -d ble-web/dist 8000`, majd a Mac Chrome-ban a `http://localhost:8000/#k=…` cím. A localhost biztonságos környezet, a Web Bluetooth működik. Ellenőrizni: a csatlakozás PIN nélkül megy; kulcs nélkül olvasás igen, parancs nem (401); kulccsal mód, idő és program állítható; 120 másodperc csend után a firmware bont.
3. **Szalag, OTA:** a **még közzétett régi oldallal** indítsd a karbantartási hotspotot, és töltsd fel az 1.5.0-s `aqualight1ch` képet. Ezt az új oldal közzététele előtt kell megtenni.
4. **Az oldal közzététele** (`ble-web/dist`).
5. **Telefon:** az Android Bluetooth-beállításaiban felejtsd el a két AquaLight-eszközt, mert a régi bond már felesleges. Utána nyisd meg egyszer a beállító linket:
   `python3 tools/generate_ble_config.py --pairing-link ~/aqualight-beallito.txt`
   A fájl `0600` jogosultságú, a kulcsot a parancs nem írja ki. Megnyitás után töröld.

A régi `passkey` mezőt csak akkor töröld, ha mindkét eszköz már 1.5.0-t futtat.

## Állapot-hirdetés (broadcast) és Mac-es naplózó

Állapot (2026. november 26.): a forrás és a tesztek készen vannak, a firmware mindhárom profilra lefordul. **Eszközön még nem igazolt**, a Mac-es naplózót valódi hirdetéssel még nem próbáltuk.

A lámpa a scan response-ban, a név mellett 13 bájt gyártói adatot hirdet (`src/ble_broadcast.h`, cég-azonosító `0xFFFF`, 5 másodpercenként frissítve). Kapcsolat, kulcs és Wi-Fi nélkül olvasható:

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

A 31 bájtos scan response miatt az eszköznevek 14 karakterre rövidültek: **Aqua terrarium** és **Aqua szalag**. A napi görbe nem fér bele, az továbbra is kapcsolaton olvasható. **Kapcsolódott telefon mellett a lámpa nem hirdet**, ilyenkor a napló „gapSec” hézagot jelez.

Mac-es naplózó (csak figyel, sosem kapcsolódik, így nem foglalja el a lámpa egyetlen kapcsolati helyét):

```sh
swiftc -O tools/ble_log.swift -o /tmp/ble_log
/tmp/ble_log --output diagnostics/ble-log.jsonl          # Ctrl+C-ig fut
/tmp/ble_log --decode ffff012f740e040a660d322802         # egy csomag dekódolása, Bluetooth nélkül
```

Soronként egy JSON. Új sor készül, ha a mód, a mérés, a kimenet vagy valamelyik jelző változik, 60 másodpercenként (`--every`) életjelként, 30 másodpercnél hosszabb kimaradás után (`gapSec`), és ha az üzemidő visszafelé ugrik (`resetSuspected`, a körbefordulás kizárva). A terminálnak Bluetooth-engedély kell. Egy éjszakai futtatáshoz használj `caffeinate -i`-t, hogy a gép ne aludjon el.
