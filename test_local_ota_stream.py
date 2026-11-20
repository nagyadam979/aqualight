#!/usr/bin/env python3
"""Exercise the OTA TCP stream with local socket pairs, never a real board."""
import importlib.util
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("ota_stream", ROOT / "tools/upload_local_ota.py")
uploader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(uploader)


class StreamTests(unittest.TestCase):
    def test_sender_respects_small_receiver_burst_and_rate_budget(self):
        # A receiver with a 1 KiB burst budget rejects flooding. Virtual sender
        # time keeps this deterministic; the ACK reader still runs separately.
        clock = [0.0]
        complete = threading.Event()
        received = bytearray()

        class LimitedReceiver:
            family = socket.AF_INET
            last_send = None
            closed = False

            def settimeout(self, seconds):
                pass

            def setsockopt(self, *args):
                pass

            def sendall(self, chunk):
                if len(chunk) > 1024:
                    raise OSError("RX burst budget exceeded")
                if self.last_send is not None and clock[0] - self.last_send < 0.019:
                    raise OSError("RX rate budget exceeded")
                self.last_send = clock[0]
                received.extend(chunk)
                if len(received) == 4096:
                    complete.set()

            def recv(self, size):
                if not complete.wait(2):
                    raise TimeoutError("sender stalled waiting for an ACK")
                if getattr(self, "replied", False):
                    return b""
                self.replied = True
                return b"1024102410241024OK"

            def close(self):
                self.closed = True

        connection = LimitedReceiver()
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "firmware.bin"
            content = bytes(range(256)) * 16
            image.write_bytes(content)
            with patch.object(uploader.time, "monotonic", side_effect=lambda: clock[0]), \
                    patch.object(uploader.time, "sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)):
                okay, reply = uploader.stream_image(connection, image)
        self.assertTrue(okay, reply)
        self.assertEqual(received, content)
        self.assertTrue(connection.closed)

    def run_transfer(self, final):
        content = bytes(range(256)) * 1024
        received = bytearray()
        events = []
        host, device = socket.socketpair()
        host.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        device.settimeout(3)

        def emulate_device():
            try:
                while len(received) < len(content):
                    chunk = device.recv(1460)
                    if not chunk:
                        return
                    received.extend(chunk)
                    device.sendall(str(len(chunk)).encode())
                device.sendall(final)
            finally:
                device.close()

        thread = threading.Thread(target=emulate_device)
        thread.start()
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "firmware.bin"
            image.write_bytes(content)
            okay, reply = uploader.stream_image(host, image, trace_callback=events.append)
        thread.join(4)
        self.assertFalse(thread.is_alive())
        self.assertEqual(bytes(received), content)
        return okay, reply, events

    def test_backpressured_stream_drains_all_device_replies(self):
        okay, reply, events = self.run_transfer(b"OK")
        self.assertTrue(okay)
        self.assertTrue(reply.endswith(b"OK"))
        self.assertLess(events.index("reader_start"), events.index("first_send_begin"))
        self.assertLess(events.index("first_send_begin"), events.index("first_send_end"))
        self.assertLess(events.index("first_send_end"), events.index("eof"))

    def test_complete_transfer_without_device_validation_is_failure(self):
        okay, reply, _ = self.run_transfer(b"ERROR: image rejected")
        self.assertFalse(okay)
        self.assertIn(b"image rejected", reply)

    def test_early_eof_is_traced_before_first_send(self):
        events = []

        class ClosedReceiver:
            family = socket.AF_INET

            def settimeout(self, seconds):
                pass

            def setsockopt(self, *args):
                pass

            def recv(self, size):
                return b""

            def sendall(self, chunk):
                raise AssertionError("must not send after early EOF")

            def close(self):
                pass

        class ImmediateThread:
            def __init__(self, target, daemon):
                self.target = target

            def start(self):
                self.target()

            def join(self, timeout=None):
                pass

            def is_alive(self):
                return False

        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "firmware.bin"
            image.write_bytes(b"image")
            with patch.object(uploader.threading, "Thread", ImmediateThread):
                okay, reply = uploader.stream_image(ClosedReceiver(), image, trace_callback=events.append)
        self.assertFalse(okay)
        self.assertIn(b"receiver_closed_early", reply)
        self.assertLess(events.index("reader_start"), events.index("eof"))
        self.assertNotIn("first_send_begin", events)


if __name__ == "__main__":
    unittest.main()
