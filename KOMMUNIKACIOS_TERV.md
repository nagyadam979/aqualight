# AquaLight – egyszerű működési terv

**Aktuális átadás (2026. november 22.):** [teljes állapot, nyitott hibák és folytatás](docs/ATADAS-2026-11-22.md). Az utolsó igazolt verziók: terrárium 1.4.10, szalag 1.4.3; a GPIO-s szenzorkontroll nincs telepítve.

Frissítve: 2026. november 20.

## Alapelv

Mindkét lámpa önállóan vezérli a saját világítását és méri a saját szenzorát. A telefon, a másik lámpa vagy az internet kiesése nem állítja meg a már működő napi programot.

- A mentett AUTO program újraindulás után, érvényes idő birtokában az aznapi görbe aktuális pontján folytatódik. Ezt a felhasználó kifejezetten jóváhagyta.
- Idő nélkül az AUTO kimenet 0%. OFF módban kikapcsolva marad. A kézi felülbírálás az üzemi profilokon újraindulásig tart; a fényerőértékek megmaradnak.
- A PWM saját feladatának célüteme 100 ms; az AHT20 külön feladatban 5 másodpercenként mér. A hálózati várakozás nem kerül ezekbe a feladatokba.
- Megmaradnak a beállítások, a meglévő fényerő-kalibráció és a helyi tízperces mérési összesítések.
- Nincs világos szakaszonkénti flashengedély, kétpéldányos szakasznapló vagy egész napos újraindítási tiltás. Ezek a korábbi tervből kikerültek.

## Ami most működik, és amit javítunk

A november 20-i, tartós BLE-eltűnést és elmaradt reggeli világítást külön [incidensjelentés](docs/INCIDENS-2026-11-20.md) rögzíti. Az 1.4.3 a szalagon OTA-n telepítve; a leállt BLE-hirdetés újrapróbálását és a bontási diagnosztikát javítja. Az ismételt OTA és a mesh-idővel történő AUTO-folytatás igazolt. Az éjszakai hiba oka továbbra sem bizonyított.

A közvetlen Mac-es BLE-vizsgálat november 20-án mindkét eszközön reprodukált néma válaszokat. Explicit értesítési újrafeliratkozás után 13-13 teljes állapotlekérés sikerült egy-egy körülbelül 68 másodperces kapcsolaton. Elkészült a kizárólag olvasási `tools/ble_status.swift` segéd; a telefonos oldal 4. kiadása friss feliratkozást és a firmware keretéhez igazított klienshatáridőt ad. Ez nem igazol tartós stabilitást. A terrárium HTTP-válaszhiánya és többórás szenzorkiesése szintén nyitott; firmware-frissítés ebben a vizsgálatban nem történt.

A jelenlegi üzemi rendszer a terrárium Wi-Fi-s webfelületét és a két board közötti ESP-NOW kapcsolatot használja. Az 1.4.0-ban a BLE-kezelés is ebben az üzemi firmware-ben fut; a külön BLE-only pilot regressziós alap marad.

Az 1.3.4 forrásában mindkét üzemi profil ugyanazt a működő AUTO szabályt használja. Az `aqualight_compat` név visszafelé kompatibilis alias; nincs eltérő automata működése. A fordítás és a tényleges telepítés külön ellenőrzési lépés.

Az 1.3.4 USB-n a terráriumra került, a mentett program és fényerők megőrzésével. A szenzorhiba utáni külön I²C-címpróbát kivettük az összeomlási nyom alapján. Az élő állapot újra AUTO-működést és szenzorméréseket mutat; a hosszabb távú megfigyelés ettől külön feladat. Ez a korábbi 1.3.4-es lépés eredménye. Az aktuális telepítés a terráriumon 1.4.0, a LED-szalagon 1.4.3; részletek a [napzáró átadásban](docs/NAPZARO-2026-11-19.md).

## A következő fejlesztések sorrendje

**Döntés (2026. november 23.):** a BLE-kezelés rendszerpárosítás nélküli, aláírt parancsos 2. protokollra vált; az olvasás szabad, csak a vezérléshez kell a kulcs. A forrás és a tesztek készen vannak, eszközre még nem került. Bevezetési sorrend: [BLE 2. protokoll](docs/BLE-PROTOKOLL-2.md).

**Elsőbbségi nyitott hiba:** a felhasználó napzárás utáni pontosítása szerint a BLE-kapcsolat gyorsan megszakad. A kapcsolat nem tekinthető stabilnak. A következő munkamenet első feladata a megszakadás reprodukálása és javítása; addig a további funkciók fejlesztése hátrébb kerül.

1. **Stabil helyi alap:** napi program, OFF/kézi mód, mérés, USB-állapotlekérdezés. Mindkét profil forduljon, a csatlakoztatott terráriumon legyen ellenőrzött működés.
2. **Közvetlen telefonos kezelés:** az 1.4.0-ban integrálva, külön két- és egycsatornás oldallal, téves célpont elleni ellenőrzéssel. A terráriumon telepítve, a telefonos működést a felhasználó visszaigazolta; a szalagon az 1.4.3 OTA-n telepítve, ismételt OTA-val ellenőrizve. Egyszerre egy telefonos kapcsolat. A felhős firmware-kereső kikerült a tervből; USB/helyi OTA marad.
3. **Idő és rövid hálózati szinkron:** az ESP-NOW megtartása, majd a terrárium óránkénti routerkapcsolata. A routercsatorna és a rádiók együttműködése valódi eszközös próba tárgya.
4. **Mérési előzmények:** a meglévő tízperces adatok hosszabb megőrzése és grafikon. Felhős feltöltés nincs; az adat az eszközön marad, BLE-n vagy helyi HTTP-n olvasható. A mérések BLE-hirdetésben is kiadhatók, így a Mac kapcsolat nélkül naplózhatja őket. Még nincs megvalósítva.

**Kivett tervpontok (2026. november 23., felhasználói döntés):** nincs felhős mérésfeltöltés, nincs felhős firmware-frissítés és nincs telefonos (BLE-s) firmware-frissítés. Firmware-frissítés: USB, helyi ArduinoOTA, a szalagon a BLE-ről indított karbantartási hotspoton át. Az OTA utáni rollback-ellenőrzés és a flash-zár megmarad.

Minden lépés önmagában használható eredményt adjon. A következő funkció ne legyen feltétele az alapvilágítás működésének.

A LED-szalaghoz később nem lesz USB-hozzáférés. Az OTA-n telepített 1.4.3 ezért BLE-ről indítható, jelszavas karbantartási hotspotot ad, és újrainduláskor tíz percre automatikusan megnyitja. Csatlakozott kliens mellett nyitva marad; a karbantartási ablakban és csatlakozott kliens mellett nem keres másik rádiócsatornát. A felhasználó jóváhagyása után az új firmware-ről egy második teljes OTA és újraindulás is sikeres volt a javított, ütemezett adatküldésű feltöltővel. A BLE-hotspot gomb első visszaigazolása elmaradt; újracsatlakozás után a felhasználó szerint működik. A megszakadás pontos oka nem bizonyított. A hotspot ekkor már aktív volt; kikapcsolt állapotból történő BLE-s bekapcsolást még nem teszteltünk.

## Fejlesztési és ellenőrzési szabályok

- A fejlesztőgép internetet adó Wi-Fi-kapcsolatát nem módosítjuk. Kábeles diagnosztikát vagy a már elérhető LAN-t használjuk.
- A meglévő beállításokat és méréseket megőrizzük; a telepítés nem formázza a tárat.
- USB-állapot: `python3 tools/usb_status.py [PORT]`. Portlista: `--list`. A parancs csak `status` lekérdezést küld.
- A gazdagépes tesztek mellett mindkét üzemi firmware-t lefordítjuk. Telepítés után verziót, növekvő üzemidőt, PWM-ciklusokat és szenzorállapotot ellenőrzünk.
- A régi terv modelljei a régi követelményeket vizsgálják; nem az új, egyszerűsített működés elfogadási feltételei.

A korábbi részletes terv változatlan szövege az [archívumban](docs/archiv/KOMMUNIKACIOS_TERV-2026-11-19.md) megmaradt. Az archívum korábbi követelményei helyett ez a dokumentum az irányadó.
