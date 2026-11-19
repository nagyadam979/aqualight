# LED-szalag – kábel nélküli karbantartás

> Történeti jelentés, az adott telepítési lépés állapotáról. A jelenlegi telepítés: terrárium 1.4.0, LED-szalag 1.4.2. [Aktuális eredmények](TELEPITES-1.4.2.md) · [Napzáró átadás](NAPZARO-2026-11-19.md).

2026. november 19. **A felhasználó későbbi jóváhagyásával telepítve.** A LED-szalag most 1.4.1-et, a terrárium 1.4.0-t futtat. Az alábbi előellenőrzések még a korábbi 1.3.2-n történtek. A felhasználó csatlakoztatta a gépet a szalag hotspotjára; a gazdagép hálózati beállításait nem módosítottuk.

## Az 1.4.1 működése

- A LED-szalag telefonos BLE-felületén a „Karbantartási hotspot indítása” gomb megnyitja a saját, jelszavas Wi-Fi-hálózatot. A felület kiírja annak nevét és címét.
- Újraindulás után tíz percig automatikusan elérhető a hotspot. Csatlakozott kliens mellett tovább működik. A tízperces ablakban kliens nélkül sem keres másik rádiócsatornát.
- A helyi ArduinoOTA megmarad a `192.168.4.1:3232` címen, a meglévő AP-/OTA-jelszóval. A BLE itt a hotspot bekapcsolására szolgál; a firmware Wi-Fi-n érkezik.
- Az indulási elfogadás feltétele a helyi OTA inicializálása is. Ez szoftveres állapotjelző, nem az UDP-port tényleges elérhetőségének bizonyítéka.

## Elvégzett ellenőrzések

A jelenlegi eszköz egycsatornás, AP-neve `AquaLight-<eszközazonosító>`, címe `192.168.4.1`. Tárolója rendben, nincs függő mentése. A mentett karbantartási jelszót a Telnet belépés elfogadta; csak állapotlekérés történt.

A helyi OTA-szolgáltatás két egymást követő UDP-próbában érvényes hitelesítési kihívást küldött. Mindkét kör hitelesítés nélkül, a várakozás törlésével zárult. Nem indult TCP-adatátvitel, és egyetlen firmware-bájt sem került elküldésre. Az utólagos állapot 1.3.2-t, növekvő üzemidőt, OTA-készültséget és függő újraindítás nélküli működést mutatott. Ez a szolgáltatás válaszkészségét igazolja, nem egy teljes frissítést.

Mind a 23 Python-tesztprogram és a három JavaScript-futtatás sikeres. A tesztek ellenőrzik a BLE-parancs jogosultságát, az AP időzítését és számlálóátfordulását, a kliens megtartását, valamint az írás nélküli OTA-próba működését. Mindkét üzemi 1.4.1 build sikeres, az alkalmazásképek beleférnek a változatlan OTA-partícióba. A generált egycsatornás BLE-oldal hotspotgombját JavaScript-teszt is ellenőrizte; vizuális böngészőpróba nem állt rendelkezésre.

Bizonyítékok: `diagnostics/led-strip-140/ota-preflight-telnet.json`, `ota-service-probe.json`, `after-ota-probe.json`; a jelölt képek, hashértékek és buildnaplók: `diagnostics/led-strip-141/`, `diagnostics/terrarium-141/`. A képek privát adatokat tartalmazhatnak, nem kerülnek a nyilvános kezelőfelületre.

## A jóváhagyás előtti hardveres próbaterv

A felhasználó kérésére az előellenőrzés során nem történt flashírás. Az új firmware alatti OTA tényleges működését előre, annak telepítése nélkül nem lehet igazolni. A következő, külön egyeztetendő lépések:

1. Az ellenőrzött egycsatornás 1.4.1 alkalmazáskép telepítése a jelenlegi helyi OTA-n, a beállítások megtartásával.
2. Újraindulás után ugyanazon hotspot elérése; verzió, BLE, szabad memória, tároló, program és OTA-készültség ellenőrzése.
3. A hotspot BLE-ről történő indításának telefonos ellenőrzése.
4. Második teljes OTA az új firmware-ről, majd ismételt állapot- és beállításellenőrzés. Ez igazolja a frissítés utáni kábel nélküli frissíthetőséget.

A firmware-, UI- és OTA-próba részfeladatait három célzott, takarékos alágens készítette; az integráció és a valódi eszköz írás nélküli ellenőrzése az orkestrátornál történt.

## Jóváhagyott telepítés és ismételt OTA eredménye

A felhasználó „igen, mehet” válasza után az 1.3.2 → 1.4.1 helyi OTA sikeres volt. Az új firmware automatikusan visszahozta a saját hotspotját. A mentett napi görbe, az AUTO mód és a kézi értékek változatlanok, a szenzor, PWM, tároló és óra működött; a BLE szolgáltatás készen állt.

A következő, már 1.4.1-ről indított próba a régi feltöltővel megszakadt: a minimális szabad heap 56 bájtra esett, az eszköz azonban tovább működött és elérhető maradt. A feltöltő korábbi 64 KiB-os küldése helyett 1024 bájtos darabokat, legalább 20 ms szünetet és kisebb TCP-küldőpuffert használunk. A válaszok olvasása külön szálon maradt. Az eszközt hitelesített, a beállítások mentését megváró paranccsal újraindítottuk, majd a javított feltöltővel megismételtük a próbát.

**Az ismételt teljes 1.4.1 → 1.4.1 OTA sikeres.** A teljes 1 798 160 bájtos képet az eszköz elfogadta, újraindult, a hotspot ismét elérhető lett. Az állapot `healthy`, a helyi OTA és a BLE készen áll. A program, az AUTO mód és a kézi értékek ismét változatlanok. Ez ténylegesen igazolja az új firmware alatti kábel nélküli frissítést a javított feltöltővel, telefonos BLE-kapcsolat nélkül. Az AP-gomb telefonos próbája még folyamatban; kikapcsolt hotspotból történő visszakapcsolást eddig nem mértünk hardveren.

A feltöltő módosítását célzott alágens készítette; az orkestrátor átnézte és hardveren ellenőrizte. Egy másik alágens a memóriahasználatot vizsgálta, firmware-módosítást nem végzett. A feltöltő és az írás nélküli előpróba mind a 9 tesztje sikeres. Új firmware-build nem kellett, az alkalmazáskép változatlan.

További bizonyítékok: `first-ota.log`, `after-first-ota.json`, `second-ota.log` (a sikertelen próba), `after-second-attempt.json`, `paced-ota.log`, `after-paced-ota.json` a `diagnostics/led-strip-141/` könyvtárban. A jövőbeli helyi feltöltésekhez a javított `tools/upload_local_ota.py` használandó.
