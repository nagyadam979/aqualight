#!/usr/bin/env python3
"""Generate the private BLE command-key header without printing the key.

Protocol 2 signs commands with a 128-bit key instead of OS pairing. The key is
either random ("commandKey") or derived from a short numeric "pin" with
PBKDF2-HMAC-SHA256 (the page derives the same key from what the user types).
A short PIN is weak against someone who records a signed command; the slow
derivation only raises the cost of guessing it. A legacy six-digit "passkey"
may remain in the file while devices still run protocol 1; it is validated but
no longer compiled in.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile


DEFAULT_CONFIG = ".ota-credentials-ble.json"
DEFAULT_DEPLOYMENT = ".ble-deployment.json"
KEY_PATTERN = re.compile(r"[0-9a-f]{32}")
PIN_PATTERN = re.compile(r"[0-9]{4,12}")
# Must match ble-web/ble_transport.js (PIN_SALT, PIN_ITERATIONS).
PIN_SALT = b"AquaLight-BLE-2 PIN"
PIN_ITERATIONS = 100000


def derive_key(pin):
    """16-byte command key for a numeric PIN string."""
    return hashlib.pbkdf2_hmac("sha256", pin.encode("ascii"), PIN_SALT, PIN_ITERATIONS, 16)


def _new_key():
    while True:
        key = secrets.token_hex(16)
        if key != "0" * 32:
            return key


def _write_private(path, config, exclusive):
    """Write JSON with mode 0600; exclusive creation or atomic replacement."""
    path = Path(path)
    text = json.dumps(config, indent=2) + "\n"
    if exclusive:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(text)
        return
    fd, temporary = tempfile.mkstemp(prefix=".ble-credentials-", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(text)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def init_config(path):
    """Create a fresh private configuration; an existing path is never replaced."""
    _write_private(path, {"commandKey": _new_key()}, exclusive=True)


def _unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate private BLE configuration field")
        result[name] = value
    return result


def _read_private(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o600:
            raise ValueError("The private BLE configuration must be a regular file with mode 0600")
        try:
            config = json.load(stream, object_pairs_hook=_unique_object)
        except (json.JSONDecodeError, UnicodeError) as error:
            raise ValueError("Invalid private BLE configuration JSON") from error
    if not isinstance(config, dict) or not set(config) <= {"passkey", "commandKey", "pin"}:
        raise ValueError("Invalid private BLE configuration fields")
    if "commandKey" in config and "pin" in config:
        raise ValueError("Use either a command key or a PIN in the private BLE configuration, not both")
    if "passkey" in config:
        passkey = config["passkey"]
        if type(passkey) is not int or not 100000 <= passkey <= 999999:
            raise ValueError("The legacy BLE passkey must be a six-digit integer")
    if "commandKey" in config:
        key = config["commandKey"]
        if not isinstance(key, str) or not KEY_PATTERN.fullmatch(key) or key == "0" * 32:
            raise ValueError("The BLE command key must be 32 lowercase hex characters")
    if "pin" in config:
        pin = config["pin"]
        if not isinstance(pin, str) or not PIN_PATTERN.fullmatch(pin):
            raise ValueError("The BLE PIN must be 4 to 12 digits in a string")
    return config


def set_pin(path, pin):
    """Switch the file to a PIN-derived key, keeping the legacy passkey."""
    if not isinstance(pin, str) or not PIN_PATTERN.fullmatch(pin):
        raise ValueError("The BLE PIN must be 4 to 12 digits")
    config = _read_private(path)
    config.pop("commandKey", None)
    config["pin"] = pin
    _write_private(path, config, exclusive=False)


def add_command_key(path):
    """Add a command key to an existing file, keeping the legacy passkey."""
    config = _read_private(path)
    if "commandKey" in config or "pin" in config:
        raise FileExistsError("command key or PIN already present")
    config["commandKey"] = _new_key()
    _write_private(path, config, exclusive=False)


def load_config(path):
    """Return the 16-byte command key without including it in an error."""
    config = _read_private(path)
    if "pin" in config:
        return derive_key(config["pin"])
    if "commandKey" not in config:
        raise ValueError("The private BLE configuration has no command key or PIN; run --add-command-key or --set-pin")
    return bytes.fromhex(config["commandKey"])


def write_pairing_link(config_path, deployment_path, output_path):
    """Write the one-time setup link (key in the URL fragment) to a 0600 file."""
    key = load_config(config_path).hex()
    try:
        url = json.loads(Path(deployment_path).read_text(encoding="utf-8"))["url"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError("The BLE deployment file has no page URL") from error
    if not isinstance(url, str) or not url.startswith("https://") or "#" in url:
        raise ValueError("The BLE page URL must be an https URL without a fragment")
    fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(url + "#k=" + key + "\n")


def generate(config_path, output_path):
    config_path, output_path = Path(config_path), Path(output_path)
    if config_path.resolve() == output_path.resolve():
        raise ValueError("The generated header must differ from the private configuration")
    key = load_config(config_path)
    content = ("#pragma once\n#include <cstdint>\nnamespace bleconfig {\n"
               "constexpr uint8_t commandKey[16] = {" + ", ".join(f"0x{b:02x}" for b in key) + "};\n}\n")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists() and not output_path.is_symlink():
        if not output_path.is_file():
            raise ValueError("The BLE header output must be a file")
        output_path.chmod(0o600)
        if output_path.read_text(encoding="utf-8") == content:
            return
    fd, temporary = tempfile.mkstemp(prefix=".ble_config-", suffix=".tmp", dir=output_path.parent)
    temporary = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(content)
        os.replace(temporary, output_path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _enabled_define(value):
    if isinstance(value, (tuple, list)) and value:
        name = str(value[0])
        setting = value[1] if len(value) > 1 else 1
    elif isinstance(value, str):
        name, separator, setting = value.partition("=")
        if not separator:
            setting = 1
    else:
        return False
    return name in ("LED_BLE_ONLY", "LED_BLE_ENABLED") and str(setting).strip() not in ("0", "False", "false", "")


def _definitions(values):
    if isinstance(values, dict):
        return list(values.items())
    if isinstance(values, str):
        return [values]
    result = []
    for value in values or []:
        result.extend(value.items() if isinstance(value, dict) else [value])
    return result


def configure_platformio(env):
    """Only BLE-enabled builds read the existing private command-key configuration."""
    enabled = env.get("PIOENV") == "aqualight_ble"
    definitions = _definitions(env.get("CPPDEFINES", []))
    if hasattr(env, "ParseFlags"):
        definitions.extend(_definitions(env.ParseFlags(env.get("BUILD_FLAGS", [])).get("CPPDEFINES", [])))
    enabled = enabled or any(_enabled_define(value) for value in definitions)
    if not enabled:
        return
    project_root = Path(env.subst("$PROJECT_DIR"))
    build_root = Path(env.subst("$BUILD_DIR"))
    if not build_root.is_absolute():
        build_root = project_root / build_root
    generated = build_root / "generated"
    generate(project_root / DEFAULT_CONFIG, generated / "ble_config.h")
    env.Append(CPPPATH=[str(generated)])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--output")
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--add-command-key", action="store_true")
    parser.add_argument("--set-pin", metavar="PIN", help="use a PIN-derived key (4-12 digits) instead of a random one")
    parser.add_argument("--pairing-link", metavar="FILE",
                        help="write the one-time page setup link to a new 0600 file (never printed)")
    parser.add_argument("--deployment", default=DEFAULT_DEPLOYMENT)
    args = parser.parse_args(argv)
    if not (args.init or args.add_command_key or args.set_pin or args.output or args.pairing_link):
        parser.error("--init, --add-command-key, --set-pin, --output or --pairing-link is required")
    try:
        if args.init:
            init_config(args.config)
            print("Private BLE configuration created; the key was not printed.")
        if args.add_command_key:
            add_command_key(args.config)
            print("BLE command key added; the key was not printed.")
        if args.set_pin:
            set_pin(args.config, args.set_pin)
            print("BLE PIN set; rebuild and flash both lamps for it to take effect.")
        if args.output:
            generate(args.config, args.output)
        if args.pairing_link:
            write_pairing_link(args.config, args.deployment, args.pairing_link)
            print("Setup link written with mode 0600; open it once on the phone, then delete the file.")
    except FileExistsError:
        parser.exit(2, "The target already exists; nothing was overwritten.\n")
    except ValueError as error:
        parser.exit(2, str(error) + "\n")
    except OSError:
        parser.exit(2, "The private BLE configuration or generated file could not be accessed.\n")


if "Import" in globals():
    Import("env")  # type: ignore[name-defined]  # PlatformIO/SCons entry point
    configure_platformio(env)  # type: ignore[name-defined]
elif __name__ == "__main__":
    main()
