#!/usr/bin/env python3
"""OTA service probe tests: fake UDP only, never contact a board."""
import contextlib
import io
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools import upload_local_ota as uploader


class FakeUdp:
    def __init__(self, reply=None):
        self.state = "idle"
        self.sent = []
        self.timeouts = []
        self.reply = reply or b"AUTH " + b"a" * 64
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def settimeout(self, seconds):
        assert 0 < seconds <= 3
        self.timeouts.append(seconds)

    def sendto(self, data, address):
        self.sent.append(data)
        assert address == ("192.168.4.1", 3232)
        if data == b"999\n":
            self.state = "idle"
        else:
            assert self.state == "idle", "Previous probe did not clean up WAITAUTH"
            assert data == b"0 0 0 " + b"0" * 32 + b"\n"
            self.state = "waitauth"

    def recvfrom(self, size):
        assert self.state == "waitauth"
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply, ("192.168.4.1", 3232)


class ProbeTests(unittest.TestCase):
    def test_two_challenges_cleanup_and_udp_only(self):
        udp = FakeUdp()
        with patch.object(uploader.socket, "socket", return_value=udp) as factory, \
                patch.object(uploader, "authenticated_upload") as upload:
            result = uploader.probe_ota("192.168.4.1")
        factory.assert_called_once_with(socket.AF_INET, socket.SOCK_DGRAM)
        upload.assert_not_called()
        self.assertEqual(result["rounds"], 2)
        self.assertFalse(result["imageTransferred"])
        self.assertEqual(udp.sent[1::2], [b"999\n", b"999\n"])
        self.assertEqual(udp.state, "idle")
        self.assertTrue(udp.closed)
        self.assertNotIn("a" * 64, json.dumps(result))

    def test_unprotected_or_malformed_reply_fails_and_cleans_up(self):
        for reply in (b"OK", b"AUTH invalid", b"AUTH " + b"a" * 33):
            with self.subTest(reply=reply):
                udp = FakeUdp(reply)
                with patch.object(uploader.socket, "socket", return_value=udp):
                    with self.assertRaises(ValueError):
                        uploader.probe_ota("192.168.4.1")
                self.assertEqual(udp.sent[-1], b"999\n")
                self.assertTrue(udp.closed)

    def test_timeout_still_cleans_up(self):
        udp = FakeUdp(socket.timeout())
        with patch.object(uploader.socket, "socket", return_value=udp):
            with self.assertRaises(socket.timeout):
                uploader.probe_ota("192.168.4.1")
        self.assertEqual(udp.sent[-1], b"999\n")
        self.assertEqual(udp.state, "idle")
        self.assertTrue(udp.closed)

    def test_deadline_stops_before_receive_and_still_cleans_up(self):
        udp = FakeUdp()
        with patch.object(uploader.socket, "socket", return_value=udp), \
                patch.object(uploader.time, "monotonic", side_effect=[0, 4]):
            with self.assertRaises(TimeoutError):
                uploader.probe_ota("192.168.4.1")
        self.assertEqual(udp.sent[-1], b"999\n")

    def test_upload_and_probe_are_mutually_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            uploader.main(["--board", "1ch", "--ip", "192.168.4.1", "--image", "unused",
                           "--snapshot", "unused", "--upload", "--probe-ota"])
        self.assertEqual(error.exception.code, 2)

    def test_default_preflight_never_probes_and_unknown_target_is_refused(self):
        state = {"channels": 1, "storageOk": True,
                 "maintenance": {"version": "unknown", "localOtaReady": True}}
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "image.bin"
            content = bytearray(288)
            content[0] = 0xE9
            content[32:36] = bytes.fromhex("3254cdab")
            image.write_bytes(content)
            response = Mock()
            response.__enter__ = Mock(return_value=io.StringIO(json.dumps(state)))
            response.__exit__ = Mock(return_value=False)
            args = ["--board", "1ch", "--ip", "192.168.4.1", "--image", str(image),
                    "--snapshot", str(Path(directory) / "snapshot.json")]
            with patch.object(uploader.socket, "gethostbyname", return_value="192.168.4.1"), \
                    patch.object(uploader.urllib.request, "urlopen", return_value=response), \
                    patch.object(uploader, "probe_ota") as probe, \
                    contextlib.redirect_stdout(io.StringIO()):
                uploader.main(args)
                response.__enter__.return_value = io.StringIO(json.dumps(state))
                with self.assertRaisesRegex(SystemExit, "password protection is not verified"):
                    uploader.main(args + ["--probe-ota"])
                probe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
