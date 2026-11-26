#!/bin/bash
# LED-szalag frissítése helyi OTA-val a szalag karbantartási hotspotján.
#
# Előtte: indítsd el a hotspotot, és csatlakozz rá a Mac Wi-Fijével
# (az internet-kapcsolat addig megszakad, utána csatlakozz vissza).
# Futtatás a repository gyökeréből:   tools/strip_ota.sh
#
# A szkript semmit nem tölt fel megerősítés nélkül, és hiba esetén megáll.
set -u
cd "$(dirname "$0")/.." || exit 2

IP=192.168.4.1
IMAGE=.pio/build/aqualight1ch/firmware.bin
STAMP=$(date +%Y%m%d-%H%M%S)
SNAPSHOT="diagnostics/before-strip-ota-$STAMP.json"
EXPECTED_VERSION=$(sed -n 's/.*-DLED_CONTROL_VERSION=\\"\([0-9.]*\)\\".*/\1/p' platformio.ini | head -1)

die() { echo; echo "HIBA: $*" >&2; exit 1; }
state() { curl -s -m 6 "http://$IP/api/state"; }
field() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)" 2>/dev/null; }

echo "== 1. Elérhető-e a szalag ($IP)?"
STATE=$(state)
[ -n "$STATE" ] || die "A $IP nem válaszol. Csatlakoztál a szalag hotspotjára? (A hotspot 10 percig marad nyitva, ha nincs kliens.)"
CHANNELS=$(echo "$STATE" | field "d['channels']")
[ "$CHANNELS" = "1" ] || die "Ez nem az egycsatornás szalag (channels=$CHANNELS). Másik eszközhöz csatlakoztál?"
BEFORE=$(echo "$STATE" | field "d['maintenance']['version']")
echo "   Szalag verziója: $BEFORE · mód: $(echo "$STATE" | field "d['mode']") · feszültség/PWM ok: $(echo "$STATE" | field "d['pwmOk']")"
echo "   Helyi OTA kész: $(echo "$STATE" | field "d['maintenance']['localOtaReady']")"
[ "$(echo "$STATE" | field "d['maintenance']['localOtaReady']")" = "True" ] || die "A helyi OTA most nem érhető el a szalagon."

echo "== 2. A feltöltendő kép"
[ -f "$IMAGE" ] || die "Nincs kép: $IMAGE. Előbb: ~/.platformio/penv/bin/pio run -e aqualight1ch"
for f in src/*.h src/*.cpp platformio.ini; do
  [ "$f" -nt "$IMAGE" ] && die "A kép régebbi, mint a forrás ($f). Fordítsd újra: ~/.platformio/penv/bin/pio run -e aqualight1ch"
done
grep -a -q "$EXPECTED_VERSION" "$IMAGE" || die "A képben nem találom a $EXPECTED_VERSION verziót."
echo "   $IMAGE · $(wc -c < "$IMAGE" | tr -d ' ') bájt · verzió: $EXPECTED_VERSION"
echo "   SHA256: $(shasum -a 256 "$IMAGE" | cut -d' ' -f1)"
[ "$BEFORE" = "$EXPECTED_VERSION" ] && echo "   Figyelem: a szalag már ezt a verziót futtatja."

echo "== 3. Előellenőrzés (nem módosít)"
python3 tools/upload_local_ota.py --board 1ch --ip "$IP" --image "$IMAGE" --snapshot "$SNAPSHOT" || die "Az előellenőrzés nem sikerült."

echo
echo "Feltöltés: szalag $BEFORE  ->  $EXPECTED_VERSION  (kb. 90 másodperc, közben ne szakítsd meg és ne válts hálózatot)."
read -r -p "Indulhat? [i/N] " ANSWER
[ "$ANSWER" = "i" ] || [ "$ANSWER" = "I" ] || die "Megszakítva, nem történt feltöltés."

echo "== 4. Feltöltés"
python3 tools/upload_local_ota.py --board 1ch --ip "$IP" --image "$IMAGE" --snapshot "diagnostics/before-strip-ota-$STAMP-upload.json" --upload \
  | grep -v "^Upload: " || die "A feltöltés nem sikerült. A szalag a régi képpel marad (az új kép csak teljes átvitel után kerül kiválasztásra)."

echo "== 5. Újraindulás és ellenőrzés (a hotspot újraindulás után újra megnyílik)"
sleep 12
OK=0
for i in $(seq 1 40); do
  STATE=$(state)
  if [ -n "$STATE" ] && [ "$(echo "$STATE" | field "d['uptime']")" != "" ]; then
    UP=$(echo "$STATE" | field "d['uptime']")
    echo "   üzemidő: ${UP}s · verzió: $(echo "$STATE" | field "d['maintenance']['version']") · mód: $(echo "$STATE" | field "d['mode']") · PWM ok: $(echo "$STATE" | field "d['pwmOk']") · szenzor ok: $(echo "$STATE" | field "d['sensorOk']")"
    # A rollback-határidő 60 s: ennél tovább futó új kép elfogadottnak tekinthető.
    if [ "${UP:-0}" -gt 75 ]; then OK=1; break; fi
  else
    echo "   (még nem válaszol, újraindul…)"
  fi
  sleep 5
done
[ "$OK" = "1" ] || die "Az újraindulás utáni állapotot nem tudtam megerősíteni. Nézd meg a szalagot, és csatlakozz újra a hotspotra."

AFTER=$(echo "$STATE" | field "d['maintenance']['version']")
echo
if [ "$AFTER" = "$EXPECTED_VERSION" ]; then
  echo "KÉSZ: a szalag $AFTER-t futtat, és túljutott a 60 másodperces rollback-határidőn."
else
  echo "FIGYELEM: a szalag verziója $AFTER, nem $EXPECTED_VERSION. Lehet, hogy az új kép visszagörgetődött."
fi
echo "Most csatlakozz vissza az otthoni Wi-Fire."
