# Terrárium 1.4.0 – integrált BLE

> Történeti jelentés, az adott telepítési lépés állapotáról. A jelenlegi telepítés: terrárium 1.4.0, LED-szalag 1.4.2. [Aktuális eredmények](TELEPITES-1.4.2.md) · [Napzáró átadás](NAPZARO-2026-11-19.md).

2026. november 19. A terráriumra USB-n felkerült a normál Wi-Fi/ESP-NOW firmware BLE-kezeléssel bővített változata. A feltöltő visszaellenőrizte az alkalmazás hashét. A korábbi flashmentés és az 1.3.4 képe megmaradt. A mód, a két görbe és a kézi fényerők az API összehasonlítása szerint változatlanok.

## Használat

[Terrárium](https://aqualight-ble-20261118.info302269.chatgpt.site/) · [LED-szalag](https://aqualight-ble-20261118.info302269.chatgpt.site/led-strip.html)

Android Chrome-ban Csatlakozás, majd **AquaLight terrarium**. A hatjegyű párosítási kód a helyi `.ota-credentials-ble.json` fájlban van; nem szerepel a publikált oldalon. A felület állapotot olvas, a telefonról időt állít, majd elérhető a mód, kézi fényerő és napi görbe szerkesztése, valamint az élő mérés.

Egyszerre egy telefon kapcsolódhat. A csatornaszám ellenőrzése megelőzi a célboard módosítását. Mindkét oldal offline gyorsítótárazható az első betöltés után. A LED-szalag új képe lefordult, de nincs azon telepítve.

## Ellenőrzés és korlátok

- USB-n és LAN-on igazolt 1.4.0, BLE-ready állapot. Az utolsó mentett LAN-állapot üzemideje 173 másodperc, szenzora működik, a PWM-ciklusszámláló növekszik.
- Nyolc egymást követő LAN-állapotlekérés sikeres, újraindulás nélkül; az utolsó értékben 35 sikeres mérési alkalom szerepel.
- 22 Python-tesztprogram és három JavaScript-futtatás sikeres; mindkét üzemi build elkészült. A BLE-parancsok, hitelesítési kapuk, hibás célpont elutasítása és a 6144 bájtos válaszkeret szoftveresen ellenőrzött.
- A felhasználó később visszaigazolta: a terrárium telefonról működik. A Mac CoreBluetooth keresése nem indult el ebben a környezetben. A böngészővezérlő elérhetetlensége miatt vizuális böngészőpróba sem készült; a felület tényleges JavaScriptje tesztelve, a Sites 2. verziójának telepítése sikeres.
- Az ismételt nyers USB-státuszlekérések közül csak az elsőre jött válasz; ezt nem tekintjük sikeres USB-terhelési próbának. A független LAN-ellenőrzés közben folyamatos működést igazolt. A macOS USB-eszközlekérdező már nem állítja a resetet kiváltó modemvezérlő jeleket.

## Egyszerűsítés

A NimBLE egy kapcsolatra korlátozott; a nem használt central/observer szerepek kikapcsoltak. A párosítás titkosítása és a kötési adatok megőrzése változatlan. A BLE-s üzemi profilokon a régi automatikus felhős **firmware-kereső** nem indul, így felszabadul a munkaszálának 12 KiB memóriája és nincs vele versengő TLS-letöltés. A helyi ArduinoOTA, az USB, a Wi-Fi-s felület és az ESP-NOW megmarad. A telefonkapcsolat nem feltétele a firmware indulási elfogadásának; a BLE szolgáltatás sikeres indulása igen.

A hátralévő mérésfeltöltés és BLE-s firmware-frissítés ettől külön fejlesztés. A gazdagép Wi-Fi-beállításait nem módosítottuk. Az implementációt két gpt-6.1-sol alágens készítette; két további célzott alágensi feladat a helyi BLE-keresőt és USB-diagnosztikát vizsgálta. Az integráció, felülvizsgálat és telepítés az orkestrátornál történt.

Helyi bizonyítékok: `diagnostics/usb-master-140/verification.json`, `after-state.json`, `http-soak.jsonl`, `flash-final.log`, `build.log`. A firmware és a flashmentés privát adatokat tartalmazhat; ezek nem részei a publikált Sites-oldalnak.
