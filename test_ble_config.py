#!/usr/bin/env python3
"""Test private BLE command-key configuration with isolated synthetic credentials."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "tools/generate_ble_config.py"
spec = importlib.util.spec_from_file_location("ble_config_generator", SCRIPT)
generator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generator)


class FakeEnv(dict):
    def __init__(self, project, name="aqualight", defines=(), build_defines=()):
        super().__init__(PIOENV=name, CPPDEFINES=list(defines), BUILD_FLAGS=[])
        self.project = Path(project)
        self.build = self.project / ".pio/build" / name
        self.build_defines = list(build_defines)
        self.includes = []

    def subst(self, expression):
        return {"$PROJECT_DIR": str(self.project), "$BUILD_DIR": str(self.build)}[expression]

    def ParseFlags(self, _flags):
        return {"CPPDEFINES": self.build_defines}

    def Append(self, **values):
        self.includes.extend(values.get("CPPPATH", []))


KEY = "00112233445566778899aabbccddeeff"
PIN_1111_KEY = "e6cc7d46ec8ec9687b19724fc46deda2"  # pbkdf2-hmac-sha256("1111", "AquaLight-BLE-2 PIN", 100000, 16)


class BleConfigTests(unittest.TestCase):
    def private(self, path, value=KEY, **extra):
        if path.exists():
            path.chmod(0o600)
        path.write_text(json.dumps({"commandKey": value, **extra}), encoding="utf-8")
        path.chmod(0o600)

    def raw(self, path, config):
        if path.exists():
            path.chmod(0o600)
        path.write_text(json.dumps(config), encoding="utf-8")
        path.chmod(0o600)

    def cli(self, *args, cwd=None):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], cwd=cwd,
                              capture_output=True, text=True, check=False)

    def test_valid_limits_header_and_private_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "private.json"
            output = Path(directory) / "generated/ble_config.h"
            for key, extra in ((KEY, {}), ("ff" * 16, {"passkey": 234567}), ("0" * 31 + "1", {"passkey": 999999})):
                self.private(source, key, **extra)
                console = io.StringIO()
                with contextlib.redirect_stdout(console), contextlib.redirect_stderr(console):
                    generator.generate(source, output)
                self.assertEqual(console.getvalue(), "")
                self.assertEqual(generator.load_config(source), bytes.fromhex(key))
                header = output.read_text()
                self.assertIn("constexpr uint8_t commandKey[16] = {" + ", ".join("0x" + key[i:i + 2] for i in range(0, 32, 2)) + "};", header)
                self.assertNotIn("passkey", header)
                self.assertIn("namespace bleconfig", header)
                self.assertEqual(output.stat().st_mode & 0o777, 0o600)
                before = output.stat().st_mtime_ns
                generator.generate(source, output)
                self.assertEqual(output.stat().st_mtime_ns, before)
                output.chmod(0o644)
                generator.generate(source, output)
                self.assertEqual(output.stat().st_mode & 0o777, 0o600)

    def test_invalid_permissions_types_fields_and_json(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / "private.json", Path(directory) / "header.h"
            for value in (True, None, 123, "short", KEY.upper(), "0" * 32, KEY + "0", KEY[:-1] + "g", [], {}):
                self.private(source, value)
                with self.subTest(value=value), self.assertRaises(ValueError):
                    generator.generate(source, output)
                self.assertFalse(output.exists())
            for passkey in (True, "234567", 99999, 1000000):
                self.private(source, KEY, passkey=passkey)
                with self.subTest(passkey=passkey), self.assertRaises(ValueError):
                    generator.generate(source, output)
            self.raw(source, {"passkey": 234567})
            with self.assertRaisesRegex(ValueError, "add-command-key"):
                generator.generate(source, output)
            for mode in (0o400, 0o640, 0o644, 0o660, 0o700):
                self.private(source)
                source.chmod(mode)
                with self.subTest(mode=mode), self.assertRaises(ValueError):
                    generator.generate(source, output)
            for text in ('{}', '[]', '{"commandKey":"%s","extra":0}' % KEY,
                         '{"commandKey":"%s","commandKey":"%s"}' % (KEY, KEY), '{bad'):
                source.write_text(text); source.chmod(0o600)
                with self.subTest(text=text), self.assertRaises(ValueError):
                    generator.generate(source, output)
            self.assertFalse(output.exists())

    def test_pin_derived_key_header_and_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / "private.json", Path(directory) / "header.h"
            self.raw(source, {"passkey": 234567, "pin": "1111"})
            self.assertEqual(generator.load_config(source).hex(), PIN_1111_KEY)
            generator.generate(source, output)
            self.assertIn(", ".join("0x" + PIN_1111_KEY[i:i + 2] for i in range(0, 32, 2)), output.read_text())
            self.assertNotIn("1111", output.read_text())
            for bad in ("", "123", "1" * 13, "12a4", 1111, None, True):
                self.raw(source, {"pin": bad})
                with self.subTest(pin=bad), self.assertRaises(ValueError):
                    generator.load_config(source)
            self.raw(source, {"pin": "1111", "commandKey": KEY})
            with self.assertRaisesRegex(ValueError, "not both"):
                generator.load_config(source)

    def test_set_pin_replaces_key_keeps_passkey_and_cli_stays_quiet(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source, output = folder / "private.json", folder / "header.h"
            self.raw(source, {"passkey": 234567, "commandKey": KEY})
            generator.set_pin(source, "1111")
            self.assertEqual(json.loads(source.read_text()), {"passkey": 234567, "pin": "1111"})
            self.assertEqual(source.stat().st_mode & 0o777, 0o600)
            for bad in ("12", "abcd", "1" * 13, ""):
                with self.subTest(pin=bad), self.assertRaises(ValueError):
                    generator.set_pin(source, bad)
            self.assertEqual(json.loads(source.read_text()), {"passkey": 234567, "pin": "1111"})
            with self.assertRaises(FileExistsError):
                generator.add_command_key(source)
            result = self.cli("--config", source, "--set-pin", "2468", "--output", output)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("2468", result.stdout + result.stderr)
            self.assertEqual(generator.load_config(source), generator.derive_key("2468"))
            self.assertNotEqual(generator.derive_key("2468"), generator.derive_key("1111"))
            deployment, link = folder / "deployment.json", folder / "link.txt"
            deployment.write_text(json.dumps({"url": "https://example.invalid/aqua/"}))
            self.assertEqual(self.cli("--config", source, "--deployment", deployment, "--pairing-link", link).returncode, 0)
            self.assertEqual(link.read_text(), "https://example.invalid/aqua/#k=" + generator.derive_key("2468").hex() + "\n")

    def test_init_exclusive_random_nonzero_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "private.json"
            with mock.patch.object(generator.secrets, "token_hex", side_effect=["0" * 32, "ab" * 16]) as random:
                generator.init_config(source)
            self.assertEqual(random.call_args_list, [mock.call(16), mock.call(16)])
            self.assertEqual(generator.load_config(source), bytes.fromhex("ab" * 16))
            self.assertEqual(json.loads(source.read_text()), {"commandKey": "ab" * 16})
            self.assertEqual(source.stat().st_mode & 0o777, 0o600)
            before = source.read_bytes(), source.stat().st_mtime_ns
            with self.assertRaises(FileExistsError):
                generator.init_config(source)
            self.assertEqual((source.read_bytes(), source.stat().st_mtime_ns), before)

    def test_add_command_key_keeps_legacy_passkey_once(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "private.json"
            self.raw(source, {"passkey": 234567})
            with mock.patch.object(generator.secrets, "token_hex", return_value="cd" * 16):
                generator.add_command_key(source)
            self.assertEqual(json.loads(source.read_text()), {"passkey": 234567, "commandKey": "cd" * 16})
            self.assertEqual(source.stat().st_mode & 0o777, 0o600)
            before = source.read_bytes()
            with self.assertRaises(FileExistsError):
                generator.add_command_key(source)
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()), ["private.json"])

    def test_cli_never_discloses_key_and_writes_private_setup_link(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source, output = folder / "private.json", folder / "header.h"
            self.raw(source, {"passkey": 234567})
            added = self.cli("--add-command-key", "--config", source, "--output", output)
            self.assertEqual(added.returncode, 0, added.stderr)
            key = generator.load_config(source).hex()
            self.assertNotIn(key, added.stdout + added.stderr)
            self.assertNotIn("234567", added.stdout + added.stderr)
            self.assertIn("0x" + key[:2], output.read_text())
            repeated = self.cli("--add-command-key", "--config", source)
            self.assertNotEqual(repeated.returncode, 0)
            self.assertNotIn(key, repeated.stdout + repeated.stderr)
            deployment, link = folder / "deployment.json", folder / "link.txt"
            deployment.write_text(json.dumps({"url": "https://example.invalid/aqua/", "other": 1}))
            written = self.cli("--config", source, "--deployment", deployment, "--pairing-link", link)
            self.assertEqual(written.returncode, 0, written.stderr)
            self.assertNotIn(key, written.stdout + written.stderr)
            self.assertEqual(link.read_text(), "https://example.invalid/aqua/#k=" + key + "\n")
            self.assertEqual(link.stat().st_mode & 0o777, 0o600)
            again = self.cli("--config", source, "--deployment", deployment, "--pairing-link", link)
            self.assertNotEqual(again.returncode, 0)
            for url in ("http://example.invalid/", "https://example.invalid/#x", 5):
                deployment.write_text(json.dumps({"url": url}))
                other = folder / "other.txt"
                bad = self.cli("--config", source, "--deployment", deployment, "--pairing-link", other)
                self.assertNotEqual(bad.returncode, 0)
                self.assertFalse(other.exists())
            source.chmod(0o644)
            unsafe = self.cli("--config", source, "--output", output)
            self.assertNotEqual(unsafe.returncode, 0)
            self.assertNotIn(key, unsafe.stdout + unsafe.stderr)

    def test_default_cli_path_is_separate_and_exclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            initialized = self.cli("--init", cwd=directory)
            self.assertEqual(initialized.returncode, 0)
            source = Path(directory) / ".ota-credentials-ble.json"
            self.assertTrue(source.exists())
            self.assertNotIn(str(generator.load_config(source)), initialized.stdout + initialized.stderr)
            self.assertFalse((Path(directory) / ".ota-credentials.json").exists())

    def test_disabled_ble_does_not_require_private_ble_file(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, defines in (("aqualight", ()), ("aqualight1ch", ()), ("ordinary", (("LED_BLE_ONLY", 0),)), ("disabled", (("LED_BLE_ENABLED", 0),))):
                env = FakeEnv(directory, name, defines)
                generator.configure_platformio(env)
                self.assertFalse(env.build.exists())
                self.assertEqual(env.includes, [])
            env = FakeEnv(directory)
            env["CPPDEFINES"] = {"LED_BLE_ONLY": 0}
            generator.configure_platformio(env)
            self.assertFalse(env.build.exists())

    def test_platformio_ble_env_and_both_define_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / generator.DEFAULT_CONFIG
            self.private(source)
            for name, defines, flags in (("aqualight_ble", (), ()),
                                         ("custom", (("LED_BLE_ONLY", 1),), ()),
                                         ("custom_flags", (), ("LED_BLE_ONLY=1",)),
                                         ("aqualight", (("LED_BLE_ENABLED", 1),), ()),
                                         ("aqualight1ch", (), ("LED_BLE_ENABLED=1",))):
                env = FakeEnv(directory, name, defines, flags)
                generator.configure_platformio(env)
                output = env.build / "generated/ble_config.h"
                self.assertTrue(output.exists())
                self.assertEqual(env.includes, [str(output.parent)])
                self.assertEqual(output.stat().st_mode & 0o777, 0o600)

    def test_platformio_import_entrypoint_is_conditional_and_silent(self):
        with tempfile.TemporaryDirectory() as directory:
            imported = []
            ordinary = FakeEnv(directory)
            runpy.run_path(str(SCRIPT), init_globals={"Import": imported.append, "env": ordinary})
            self.assertEqual(imported, ["env"])
            self.assertFalse(ordinary.build.exists())
            source = Path(directory) / generator.DEFAULT_CONFIG
            self.private(source)
            ble = FakeEnv(directory, "aqualight_ble")
            console = io.StringIO()
            with contextlib.redirect_stdout(console), contextlib.redirect_stderr(console):
                runpy.run_path(str(SCRIPT), init_globals={"Import": imported.append, "env": ble})
            self.assertEqual(console.getvalue(), "")
            self.assertTrue((ble.build / "generated/ble_config.h").exists())
            self.assertEqual(imported, ["env", "env"])

    def test_output_cannot_replace_private_source_and_symlink_init_is_exclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            source, link = Path(directory) / "private.json", Path(directory) / "link.json"
            self.private(source)
            before = source.read_bytes()
            with self.assertRaises(ValueError):
                generator.generate(source, source)
            self.assertEqual(source.read_bytes(), before)
            link.symlink_to(source)
            with self.assertRaises(FileExistsError):
                generator.init_config(link)
            with self.assertRaises(OSError):
                generator.load_config(link)
            self.assertEqual(source.read_bytes(), before)
            fifo = Path(directory) / "not-a-regular-file"
            os.mkfifo(fifo, 0o600)
            with self.assertRaises(ValueError):
                generator.load_config(fifo)


if __name__ == "__main__":
    unittest.main()
