"""Generate the optional upload configuration in PlatformIO's private build tree."""
import json
import os
import re
import stat
import tempfile
from pathlib import Path


HOSTNAME = r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
FORMATS = {
    "projectId": r"[a-z][a-z0-9-]{4,28}[a-z0-9]",
    "apiKey": r"[A-Za-z0-9_-]{20,128}",
    "refreshToken": r"[!-~]{20,2048}",
    "tokenHost": HOSTNAME,
    "firestoreHost": HOSTNAME,
}


def load(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return dict.fromkeys(FORMATS, "")
    with os.fdopen(descriptor, encoding="utf-8") as source:
        mode = os.fstat(source.fileno()).st_mode
        if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
            raise ValueError("Cloud configuration must be a regular file with mode 0600")
        try:
            config = json.load(source)
        except (ValueError, UnicodeError):
            raise ValueError("Invalid cloud configuration JSON") from None
    if not isinstance(config, dict) or config.keys() != FORMATS.keys():
        raise ValueError("Unexpected cloud configuration fields")
    for field, pattern in FORMATS.items():
        if not isinstance(config[field], str) or not re.fullmatch(pattern, config[field]):
            raise ValueError(f"Invalid cloud configuration field: {field}")
    return config


def generate(source, output):
    config = load(source)
    lines = ["#pragma once", "namespace cloudconfig {"]
    for field in FORMATS:
        lines.append(f"inline constexpr char {field}[] = {json.dumps(config[field])};")
    content = "\n".join([*lines, "}", ""])
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.is_file() and output.read_text() == content:
        output.chmod(0o600)
        return
    fd, temporary = tempfile.mkstemp(dir=output.parent, prefix=".aqua-cloud-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as header:
            header.write(content)
        os.replace(temporary, output)
    finally:
        Path(temporary).unlink(missing_ok=True)


if "Import" in globals():
    Import("env")  # type: ignore[name-defined]
    root = Path(env.subst("$PROJECT_DIR"))
    build = Path(env.subst("$BUILD_DIR"))
    build.mkdir(mode=0o700, parents=True, exist_ok=True)
    build.chmod(0o700)  # Compiled artifacts also contain the device credential.
    generated = build / "generated"
    generate(root / ".ota-credentials-cloud.json", generated / "aqua_cloud_config.h")
    env.Append(CPPPATH=[str(generated)])
