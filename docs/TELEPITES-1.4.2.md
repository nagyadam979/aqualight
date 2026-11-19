# LED-szalag 1.4.2 – webes válaszpufferek felszabadítása

**Utolsó felhasználói visszajelzés:** a BLE-kapcsolat nem jó, gyorsan megszakad. Ez nyitott stabilitási hiba. Az alább rögzített sikeres pillanatnyi próbák és a nulla hibaszámlálók nem cáfolják; az ismételt OTA igazolása ettől külön eredmény. A kiváltó ok nincs azonosítva.

Az 1.4.1-ről végzett ismételt OTA a javított, ütemezett feltöltővel már sikeres volt. Az utólagos vizsgálat egy külön memóriahibát talált: az ESP32 Arduino `String` üres értékre mozgatása megtartja a korábbi puffer kapacitását. Emiatt a lezárt HTTP-kapcsolat válasza és fejlécei tovább foglaltak memóriát.

Az 1.4.2 kizárólag a lezárt HTTP-kapcsolatok ezen puffereinek tényleges felszabadítását javítja. A null mutatóval történő értékadás a telepített Arduino String-implementációban felszabadítja a tárolót. A BLE, a hotspot, a világításprogram és az OTA protokollja változatlan.

A célzott regressziós próba a tényleges lezárási függvényt futtatja az ESP32 String memóriakezelését modellező környezetben: négy klienshely húsz újrafelhasználási ciklus után is visszaadja a válasz- és fejlécpuffereket. Az aktív kérés élettartama megmarad. A meglévő HTTP-tesztek ASan/UBSan ellenőrzéssel is sikeresek.

## Telepítési eredmények

Mindkét üzemi profil sikeresen lefordult. A LED-szalagra helyi OTA-val felkerült az 1.4.2, majd erről ugyanaz a kép újabb teljes OTA-val is sikeresen települt. A második átvitel indulásakor a telefon BLE-n csatlakozott. Mindkét alkalommal az eszköz elfogadta a teljes képet, újraindult, a saját hotspotján elérhető lett, és `healthy` állapotot jelzett. A terráriumon továbbra is a korábbi 1.4.0 fut.

A szalag szenzora, PWM-je és tárolója működik; a helyi OTA és a BLE készen áll. A mentett görbék és kézi fényerőértékek megmaradtak. Az utolsó újraindulás után OFF módot jelzett; a felhasználó visszaigazolta, hogy a telefonos próba közben módot váltott. Nem írtuk felül ezt a felhasználói változtatást.

A telefonos BLE-kapcsolat, állapotlekérés és időszinkron hardveren is működött. A feltöltés előtti állapotban 16 fogadott és 256 küldött keret szerepelt, hibás vagy eldobott keret, válaszidőtúllépés és alkalmazásválasz-hiba nélkül. A felhasználó szerint a kapcsolódás többedik próbálkozásra sikerült; ennek pontos oka nem bizonyított, a próba idején OTA miatti újraindulások is történtek. A hotspotgomb első próbájánál hiányzott a visszaigazolás; a felhasználó szerint megszakadt a BLE, majd újracsatlakozás után működött. Az első hiba utáni állapotban a BLE lekapcsolt, a parancsszámlálók változatlanok voltak. Az újabb állapotban a BLE csatlakozott, a konfigurációverzió 1-ről 3-ra, a fogadott keretek száma 10-ről 26-ra nőtt, minden BLE-hibaszámláló nulla. A hotspot aktív, az OTA készen áll. A megszakadás pontos oka nem bizonyított. Két célzott, csak olvasó alágensi vizsgálat nem talált üres űrlap- vagy parserhibát; újabb kódmódosítás vagy flash nem történt. Kikapcsolt hotspotból történő visszakapcsolást eddig nem mértünk hardveren.

A memóriajavítást célzott alágens készítette, az orkestrátor átnézte, lefordította és OTA-val telepítette. A korábbi feltöltőjavítás 9 tesztje, az új memóriatakarítási próba és a meglévő HTTP-tesztek sikeresek. Hardveren több HTTP-állapotlekérés is sikeres volt aktív BLE mellett.

Bizonyítékok: `diagnostics/led-strip-142/first-ota.log`, `after-first-ota.jsonl`, `before-second-ota.json`, `second-ota.log`, `after-second-ota.json`. A helyi OTA-feltöltő 1024 bájtos adagokat és legalább 20 ms szünetet használ. A firmware-kép SHA256 értéke: `b46227c456d34ada3b27cd23a2bb682c133a955e206b518bfb9149a0eea53c68`.
