#!/usr/bin/env python3
"""USB host tool tests with a fake port; no real board is opened."""
import contextlib
import io
import types
import unittest
from unittest.mock import Mock, patch

from tools import usb_status


class FakePort:
    def __init__(self, data=b""):
        self.data = iter(bytes([byte]) for byte in data)
        self.closed = False
        self.writes = []

    def open(self):
        assert self.dtr is False and self.rts is False

    def write(self, data):
        self.writes.append(data)

    def read(self, count):
        return next(self.data, b"")

    def close(self):
        self.closed = True


class UsbStatusToolTests(unittest.TestCase):
    def setUp(self):
        platform = patch.object(usb_status.sys, "platform", "linux")
        platform.start()
        self.addCleanup(platform.stop)

    def test_macos_uses_raw_io_without_serial_or_modem_configuration(self):
        serial = types.SimpleNamespace(Serial=Mock())
        with patch.object(usb_status.sys, "platform", "darwin"), \
                patch.object(usb_status.os, "open", return_value=42) as opened, \
                patch.object(usb_status.os, "close") as closed, \
                patch.object(usb_status.os, "write", return_value=7) as written, \
                patch.object(usb_status.os, "read", side_effect=[b'log\n{"usbStatus":', b'1,"bleReady":1,"bleConnected":0}\n']) as read, \
                patch.object(usb_status.select, "select", side_effect=[([], [42], []), ([42], [], []), ([42], [], [])]):
            self.assertEqual(usb_status.query_status(serial, "fake", 1),
                             {"usbStatus": 1, "bleReady": 1, "bleConnected": 0})
        serial.Serial.assert_not_called()
        opened.assert_called_once_with("fake", usb_status.os.O_RDWR | usb_status.os.O_NOCTTY | usb_status.os.O_NONBLOCK)
        written.assert_called_once_with(42, b"status\n")
        self.assertEqual(read.call_count, 2)
        closed.assert_called_once_with(42)

    def test_macos_timeout_is_finite_and_closes_descriptor(self):
        serial = types.SimpleNamespace(Serial=Mock())
        with patch.object(usb_status.sys, "platform", "darwin"), \
                patch.object(usb_status.os, "open", return_value=42), \
                patch.object(usb_status.os, "close") as closed, \
                patch.object(usb_status.os, "write", return_value=7), \
                patch.object(usb_status.os, "read") as read, \
                patch.object(usb_status.select, "select", side_effect=[([], [42], []), ([], [], [])]) as selected, \
                patch.object(usb_status.time, "monotonic", side_effect=[0, 0, 0, 0.1, 0.1, 2]):
            self.assertIsNone(usb_status.query_status(serial, "fake", 1))
        self.assertAlmostEqual(selected.call_args.args[3], 0.9)
        read.assert_not_called()
        serial.Serial.assert_not_called()
        closed.assert_called_once_with(42)

    def test_macos_partial_writes_and_read_error_close_descriptor(self):
        serial = types.SimpleNamespace(Serial=Mock())
        with patch.object(usb_status.sys, "platform", "darwin"), \
                patch.object(usb_status.os, "open", return_value=42), \
                patch.object(usb_status.os, "close") as closed, \
                patch.object(usb_status.os, "write", side_effect=[BlockingIOError(), 3, 4]) as written, \
                patch.object(usb_status.os, "read", side_effect=OSError("disconnected")), \
                patch.object(usb_status.select, "select", side_effect=[([], [42], [])] * 3 + [([42], [], [])]):
            with self.assertRaises(OSError):
                usb_status.query_status(serial, "fake", 1)
        self.assertEqual([call.args[1] for call in written.call_args_list], [b"status\n", b"status\n", b"tus\n"])
        closed.assert_called_once_with(42)

    def test_status_only_and_control_lines_inactive_before_open(self):
        connection = FakePort(b'boot log\n{"usbStatus":1,"version":"test","bleReady":1,"bleConnected":0,"password":"hidden"}\n')
        serial = types.SimpleNamespace(Serial=Mock(return_value=connection))
        self.assertEqual(usb_status.query_status(serial, "fake", 1),
                         {"usbStatus": 1, "version": "test", "bleReady": 1, "bleConnected": 0})
        self.assertEqual(connection.writes, [b"status\n"])
        serial.Serial.assert_called_once_with(port=None, baudrate=115200,
                                             timeout=0.2, write_timeout=1)
        self.assertTrue(connection.closed)

    def test_oversized_and_invalid_lines_do_not_hide_next_status(self):
        connection = FakePort(b"x" * 5000 + b'\n{"other":1}\n{"usbStatus":1,"up":12}\n')
        serial = types.SimpleNamespace(Serial=lambda **kwargs: connection)
        self.assertEqual(usb_status.query_status(serial, "fake", 1), {"usbStatus": 1, "up": 12})

    def test_open_error_still_closes_port(self):
        connection = FakePort()
        connection.open = Mock(side_effect=OSError("unavailable"))
        serial = types.SimpleNamespace(Serial=lambda **kwargs: connection)
        with self.assertRaises(OSError):
            usb_status.query_status(serial, "fake", 1)
        self.assertTrue(connection.closed)

    def test_timeout_closes_port(self):
        connection = FakePort()
        serial = types.SimpleNamespace(Serial=lambda **kwargs: connection)
        with patch.object(usb_status.time, "monotonic", side_effect=[0, 0.1, 0.2, 2]):
            self.assertIsNone(usb_status.query_status(serial, "fake", 1))
        self.assertTrue(connection.closed)

    def test_missing_port_lists_devices_without_open(self):
        serial = types.ModuleType("serial")
        serial.SerialException = OSError
        tools = types.ModuleType("serial.tools")
        tools.list_ports = types.SimpleNamespace(comports=lambda: [types.SimpleNamespace(device="/dev/cu.Bluetooth", vid=None)])
        with patch.dict("sys.modules", {"serial": serial, "serial.tools": tools}):
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                self.assertEqual(usb_status.main(["/dev/cu.missing"]), 1)
            self.assertIn("/dev/cu.Bluetooth", output.getvalue())
            self.assertNotIn("Traceback", output.getvalue())


if __name__ == "__main__":
    unittest.main()
