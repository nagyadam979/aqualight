#!/usr/bin/env python3
"""Egyszeri, csak olvasási USB status lekérdezés (115200 baud).

Használat: python3 tools/usb_status.py [PORT] [--timeout 5]
A --list csak felsorolja a portokat. Függőség: pyserial.
"""
import argparse
import json
import math
import os
import select
import sys
import time


STATUS_FIELDS = frozenset("usbStatus version up net ip sta reason ch peer ap clock bleReady bleConnected ticks age gap lateUs http reads errors validSlots failedSlots missedSlots heap radio warm cool".split())


def _read_status(read, deadline):
    pending = bytearray()
    overflow = False
    while time.monotonic() < deadline:
        chunk = read(max(0, deadline - time.monotonic()))
        for byte in chunk:
            if byte == 10:
                if not overflow:
                    try:
                        status = json.loads(pending)
                    except (ValueError, UnicodeDecodeError):
                        status = None
                    if isinstance(status, dict) and status.get("usbStatus") == 1:
                        return {key: value for key, value in status.items() if key in STATUS_FIELDS}
                pending.clear()
                overflow = False
            elif len(pending) < 4096:
                pending.append(byte)
            else:
                overflow = True
    return None


def _query_macos(port, timeout):
    # Native USB CDC needs no baud/modem configuration. pyserial.open() changes
    # modem lines even with dtr/rts=False and resets this ESP32-C3 on macOS.
    # Keep the existing terminal configuration; never issue control-line ioctls.
    deadline = time.monotonic() + timeout
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        command = b"status\n"
        while command and time.monotonic() < deadline:
            _, writable, _ = select.select([], [fd], [], max(0, deadline - time.monotonic()))
            if writable:
                try:
                    command = command[os.write(fd, command):]
                except BlockingIOError:
                    continue
        if command:
            return None

        def read(remaining):
            readable, _, _ = select.select([fd], [], [], remaining)
            if readable:
                try:
                    return os.read(fd, 4096)
                except BlockingIOError:
                    pass
            return b""

        return _read_status(read, deadline)
    finally:
        os.close(fd)


def query_status(serial_module, port, timeout):
    if sys.platform == "darwin":
        return _query_macos(port, timeout)
    # On other platforms configure inactive lines before opening; never pulse.
    connection = serial_module.Serial(port=None, baudrate=115200,
                                      timeout=min(timeout, 0.2), write_timeout=timeout)
    connection.dtr = False
    connection.rts = False
    connection.port = port
    deadline = time.monotonic() + timeout
    try:
        connection.open()
        connection.write(b"status\n")

        def read(remaining):
            connection.timeout = min(0.2, remaining)
            return connection.read(1)

        return _read_status(read, deadline)
    finally:
        connection.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", nargs="?", help="pl. /dev/cu.usbmodem1101")
    parser.add_argument("--list", action="store_true", help="portok felsorolása, megnyitás nélkül")
    parser.add_argument("--timeout", type=float, default=5, help="várakozás másodpercben (0–60, alapérték: 5)")
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout) or not 0 < args.timeout <= 60:
        parser.error("a --timeout értéke 0-nál nagyobb, legfeljebb 60 legyen")
    try:
        import serial
        from serial.tools import list_ports
    except ImportError:
        print("Hiányzik a pyserial. Telepítés: python3 -m pip install pyserial", file=sys.stderr)
        return 1
    try:
        ports = sorted(list_ports.comports(), key=lambda item: item.device)
        if args.list:
            for item in ports:
                print(item.device)
            if not ports:
                print("Nincs soros port. Ellenőrizd az USB-adatkábelt és a csatlakozást.")
            return 0
        candidates = [item for item in ports if item.vid is not None]
        port = args.port or (candidates[0].device if len(candidates) == 1 else None)
        if port is None or port not in {item.device for item in ports}:
            print("Az USB-eszköz portja nem található vagy nem egyértelmű. Ellenőrizd az USB-adatkábelt; a portot add meg argumentumként.", file=sys.stderr)
            print("Elérhető portok: " + (", ".join(item.device for item in ports) or "nincs"), file=sys.stderr)
            return 1
        status = query_status(serial, port, args.timeout)
        if status is None:
            print("Nem érkezett USB status válasz a megadott időn belül. Ellenőrizd a portot és a firmware status támogatását.", file=sys.stderr)
            return 1
        print(json.dumps(status, ensure_ascii=False))
        return 0
    except (serial.SerialException, OSError):
        print("Az USB-port nem olvasható. Zárd be a soros monitort, és ellenőrizd a csatlakozást (--list).", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
