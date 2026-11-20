#!/usr/bin/env python3
"""Authenticated local OTA with a continuous TCP stream and drained replies.

Uses the installed Arduino espota.py invitation/authentication implementation.
The device still validates its complete application image before selecting it.
Passwords are read from the ignored credential file, never command arguments.
Default: HTTP/image preflight only. --probe-ota tests the separately verified
password-gated UDP listener without authentication, TCP or an image transfer.
"""
import argparse
import hashlib
import importlib.util
import json
import logging
from pathlib import Path
import re
import socket
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def probe_ota(ip):
    """Probe a separately verified password-gated listener, never authenticate.

    ArduinoOTA WAITAUTH returns to IDLE on command 999 (not U_AUTH).
    Dummy metadata requests only a challenge; no image or password is read.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
        for _ in range(2):
            deadline = time.monotonic() + 3
            try:
                connection.settimeout(3)
                connection.sendto(b"0 0 0 " + b"0" * 32 + b"\n", (ip, 3232))
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("OTA probe timed out")
                    connection.settimeout(remaining)
                    reply, sender = connection.recvfrom(256)
                    if sender != (ip, 3232):
                        continue
                    if not re.fullmatch(rb"AUTH (?:[0-9a-fA-F]{32}|[0-9a-fA-F]{64})\s*", reply):
                        raise ValueError("Expected a password-protected OTA challenge")
                    break
            finally:
                # Never send U_AUTH, even an invalid authentication response.
                connection.sendto(b"999\n", (ip, 3232))
    return {"authenticatedChallenge": True, "rounds": 2, "cleanupSent": True,
            "imageTransferred": False}


def stream_image(connection, firmware, progress=lambda value: None, trace_callback=None):
    """Pace a continuous stream while separately draining unframed byte ACKs.

    ArduinoOTA ACK numbers can merge and repeat, so they cannot safely drive
    per-packet flow control. Keep sends small and spaced to limit RX heap use.
    """
    replies = bytearray()
    errors = []
    connection.settimeout(10)
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 2048)
    if connection.family in (socket.AF_INET, socket.AF_INET6):
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    receiver_done = threading.Event()

    def trace(event):
        if trace_callback is None:
            return
        try:
            trace_callback(event)
        except Exception:
            # Diagnostics must never interrupt the transfer, including in the
            # background receive thread.
            pass

    def receive():
        trace("reader_start")
        try:
            while True:
                chunk = connection.recv(4096)
                if not chunk:
                    trace("eof")
                    break
                replies.extend(chunk)
                if len(replies) > 8192:
                    del replies[:-4096]
        except OSError as error:
            errors.append(type(error).__name__)
            trace("stream_error")
        finally:
            receiver_done.set()

    reader = threading.Thread(target=receive, daemon=True)
    reader.start()
    sent = 0
    size = Path(firmware).stat().st_size
    next_send = time.monotonic()
    try:
        with Path(firmware).open("rb") as source:
            while True:
                chunk = source.read(1024)
                if not chunk:
                    break
                delay = next_send - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                if receiver_done.is_set():
                    errors.append("receiver_closed_early")
                    trace("stream_error")
                    break
                if sent == 0:
                    trace("first_send_begin")
                connection.sendall(chunk)
                if sent == 0:
                    trace("first_send_end")
                # Schedule from this send, never catch up with a burst after a
                # blocked send or flash erase. About 50 KiB/s at most.
                next_send = time.monotonic() + 0.02
                sent += len(chunk)
                progress(int(sent * 100 / size))
        reader.join(20)
        if reader.is_alive():
            errors.append("final_reply_timeout")
            trace("stream_error")
    except OSError as error:
        errors.append(type(error).__name__)
        trace("stream_error")
    finally:
        connection.close()
        reader.join(1)
    okay = not errors and sent == size and b"OK" in replies
    diagnostic = bytes(replies[-256:])
    if not okay:
        diagnostic += ("\nHost: sent %d/%d bytes; %s" % (sent, size, ", ".join(errors) or "missing final OK")).encode("ascii")
    return okay, diagnostic


def authenticated_upload(ip, firmware, password):
    """Transfer an application image after the caller has verified target/storage readiness."""
    trace_origin = time.monotonic()

    def trace(event):
        # Event names are fixed constants; never include credential, peer text,
        # or arbitrary socket exception strings in the trace.
        try:
            elapsed_ms = int((time.monotonic() - trace_origin) * 1000)
            print("OTA host +%dms %s" % (elapsed_ms, event), flush=True)
        except Exception:
            pass

    firmware = Path(firmware).resolve()
    path = Path.home() / ".platformio/packages/framework-arduinoespressif32/tools/espota.py"
    spec = importlib.util.spec_from_file_location("arduino_espota", path)
    ota = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ota)
    ota.TIMEOUT = 4
    logging.basicConfig(level=logging.WARNING)
    digest = hashlib.md5(firmware.read_bytes()).hexdigest()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("0.0.0.0", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        okay, reply, error = ota.send_invitation_and_get_auth_challenge(ip, 3232, f"0 {port} {firmware.stat().st_size} {digest}\n")
        if not okay:
            raise SystemExit("OTA invitation failed: " + str(error))
        if not reply.startswith("AUTH "):
            raise SystemExit("Expected authenticated OTA challenge; refusing unauthenticated transfer")
        nonce = reply.split()[1]
        if len(nonce) not in (32, 64):
            raise SystemExit("Unsupported OTA authentication challenge")
        okay, error = ota.authenticate(ip, 3232, password, False, len(nonce) == 32,
                                       str(firmware), firmware.stat().st_size, digest, nonce)
        if not okay:
            raise SystemExit("OTA authentication failed: " + str(error))
        trace("auth_ok")
        print("Authenticated; waiting for device TCP connection.", flush=True)
        listener.settimeout(10)
        connection, address = listener.accept()
        if address[0] != ip:
            connection.close()
            raise SystemExit("Unexpected OTA TCP peer")
        trace("tcp_accept")
        previous = [-10]

        def progress(value):
            if value >= previous[0] + 10 or value == 100:
                print("Upload:", value, "%", flush=True)
                previous[0] = value

        okay, reply = stream_image(connection, firmware, progress, trace)
        if not okay:
            raise SystemExit("OTA transfer was not confirmed: " + reply.decode("ascii", "replace"))
        print("Device confirmed the complete image; reboot pending.", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--board", required=True, choices=("2ch", "1ch"))
    parser.add_argument("--ip", required=True)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--upload", action="store_true", help="Perform the authenticated update; default is preflight only")
    action.add_argument("--probe-ota", action="store_true", help="Probe the verified password-gated listener without authentication or image transfer")
    args = parser.parse_args(argv)
    ip = socket.gethostbyname(args.ip)
    with urllib.request.urlopen("http://" + ip + "/api/state", timeout=30) as response:
        state = json.load(response)
    expected_channels = 2 if args.board == "2ch" else 1
    if state.get("channels") != expected_channels:
        raise SystemExit("Wrong board: refusing upload")
    maintenance = state.get("maintenance", {})
    if not state.get("storageOk") or state.get("savePending") or maintenance.get("localOtaBusy") or not maintenance.get("localOtaReady"):
        raise SystemExit("Board storage or OTA is not ready")
    args.snapshot.parent.mkdir(parents=True, exist_ok=True)
    args.snapshot.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    firmware = args.image.resolve()
    content = firmware.read_bytes()
    if (len(content) < 288 or len(content) > 0x1E0000 or content[0] != 0xE9 or
            int.from_bytes(content[32:36], "little") != 0xABCD5432):
        raise SystemExit("Not a supported application image")
    print("Target:", args.board, ip, "previous version:", maintenance.get("version"), flush=True)
    print("Image bytes:", len(content), "SHA256:", hashlib.sha256(content).hexdigest(), flush=True)
    if args.probe_ota:
        # The challenge request is safe only with independently verified OTA
        # password protection: an unprotected listener could start Update.begin.
        if (args.board != "1ch" or ip != "192.168.4.1" or
                maintenance.get("version") not in ("1.3.2", "1.4.0", "1.4.1", "1.4.2", "1.4.3")):
            raise SystemExit("OTA probe refused: password protection is not verified for this target")
        try:
            result = probe_ota(ip)
        except (OSError, ValueError):
            state["otaProbe"] = {"ok": False, "imageTransferred": False}
            args.snapshot.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
            raise SystemExit("OTA service probe failed; no authentication or image transfer was attempted")
        state["otaProbe"] = {"ok": True, **result}
        args.snapshot.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
        print("OTA service probe passed twice; cleanup sent. This proves neither the password nor a complete image update.")
        return
    if not args.upload:
        print("Preflight only; no update was started.")
        return
    credentials_path = ROOT / ".ota-credentials.json"
    if credentials_path.stat().st_mode & 0o077:
        raise SystemExit("Credential file must have mode 0600")
    password = json.loads(credentials_path.read_text())[args.board]
    authenticated_upload(ip, firmware, password)


if __name__ == "__main__":
    main()
