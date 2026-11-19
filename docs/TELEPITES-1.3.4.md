# Terrárium 1.3.4 – ellenőrzött telepítés

> Történeti jelentés, az adott telepítési lépés állapotáról. A jelenlegi telepítés: terrárium 1.4.0, LED-szalag 1.4.2. [Aktuális eredmények](TELEPITES-1.4.2.md) · [Napzáró átadás](NAPZARO-2026-11-19.md).

2026. november 19. USB-n telepítve; a gép Wi-Fi-kapcsolatát nem módosítottuk.

- Mindkét üzemi profilban az AUTO érvényes idő után az aznapi programot folytatja. A külön kompatibilitási profil azonos működésű alias.
- A szenzorhiba utáni külön I²C-címpróba kikerült. A korábbi összeomlás nyoma a natív I²C fogadó megszakításkezelőjére mutatott; a driver forrásában a címpróba régi fogadási állapotot használhatott.
- A teljes 4 MiB flash mentése elkészült. A partíciós tábla egyezett; a feltöltő csak a 0x10000 címen levő alkalmazást írta, és visszaellenőrizte a hashét.
- A mód, mindkét görbe és a kézi fényerők az élő API összehasonlítása szerint megmaradtak.
- 183 másodperces USB-megfigyelés alatt nem történt újraindulás. A záró API üzemideje 211 másodperc; 43 sikeres mérési alkalom, nulla sikertelen és nulla kihagyott alkalom. Két kezdeti foglalt szenzorjelzésből az újrapróbálás helyreállt.
- 22 Python-tesztprogram, három JavaScript-futtatás és mindkét üzemi build sikeres. A szenzor regressziós tesztje a végleges módosítás után ismét sikeres.
- Három gpt-6.1-sol alágens dolgozott elkülönített feladatokon; az integráció és az élő ellenőrzés az orkestrátornál történt.

A próba rövid működési ellenőrzés, nem tartóssági mérés. A PWM célüteme 100 ms; a hálózati háttérmunka idején a mért legnagyobb ciklusköz 1004 ms volt, ezért a korábbi terv 103 ms-os felső korlátja nem igazolt. A jelenlegi javítás ezt nem ígéri.

A LED-szalag képe lefordult, de arra nem történt feltöltés. Az integrált BLE-kezelés, az óránkénti felhős szinkron és a BLE-s frissítés további fejlesztés. A következő munka az [egyszerűsített tervet](../KOMMUNIKACIOS_TERV.md) kövesse; az eredeti terv az archívumban megmaradt.

Részletes helyi bizonyítékok: `diagnostics/usb-master-134/verification.json`, `after-status.jsonl`, `after-state.json`, `flash.log`. A flashmentés és a firmware-ek privát fájlok, nem publikálhatók.
