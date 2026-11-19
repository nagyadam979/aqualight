"""Mac Wi-Fi diagnostics. Run directly, or use --once for one sample."""
import argparse
import concurrent.futures
import datetime as dt
import fcntl
import json
from pathlib import Path
import re
import subprocess
import time

LOG = Path(__file__).resolve().parents[1] / "diagnostics" / "wifi-monitor"
INTERFACE = "en0"
PERIOD = 10


def run(args, timeout=4):
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout + proc.stderr
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def ping(address):
    code, output = run(["/sbin/ping", "-n", "-b", INTERFACE, "-c", "1", "-W", "1200", address])
    match = re.search(r"time[=<]([\d.]+)", output)
    return {"ok": code == 0 and bool(match), "ms": float(match[1]) if match else None}


def https():
    code, value = run(["/usr/bin/curl", "--noproxy", "*", "--interface", INTERFACE,
                       "--max-time", "3", "-so", "/dev/null", "-w", "%{http_code}",
                       "https://1.1.1.1/"])
    return {"ok": code == 0 and value.startswith(("2", "3")), "code": value.strip()}


def dns(gateway="192.168.1.1"):
    # dig sends a query even if the macOS application resolver has cached the name.
    code, value = run(["/usr/bin/dig", "@" + gateway, "+time=2", "+tries=1", "example.com", "A"])
    return {"ok": code == 0 and bool(re.search(r"\sIN\s+A\s+\d", value)),
            "server": next((s.partition("SERVER: ")[2].split("#")[0]
                            for s in value.splitlines() if "SERVER: " in s), None)}


def link():
    _, info = run(["/sbin/ifconfig", INTERFACE])
    _, route = run(["/sbin/route", "-n", "get", "default"])
    _, wifi_gateway = run(["/usr/sbin/ipconfig", "getoption", INTERFACE, "router"])
    _, wifi = run(["/usr/sbin/ipconfig", "getsummary", INTERFACE])
    def field(pattern, data):
        match = re.search(pattern, data, re.M)
        return match[1].strip() if match else None
    return {"status": field(r"status: (\w+)", info), "ip": field(r"\binet ([\d.]+)", info),
            "default_interface": field(r"interface: (\S+)", route),
            "wifi_gateway": field(r"^(\d+\.\d+\.\d+\.\d+)$", wifi_gateway),
            "gateway": field(r"gateway: (\S+)", route),
            "bssid": field(r"^\s*BSSID\s*:\s*(.+)$", wifi),
            "ssid": field(r"^\s*SSID\s*:\s*(.+)$", wifi)}


def append(path, row):
    with path.open("a") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def monitor(once):
    LOG.mkdir(parents=True, exist_ok=True)
    lock = (LOG / "monitor.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    previous_network = None
    previous = None
    last = None
    probes = {"extender": lambda: ping("192.168.1.102"),
              "router": lambda: ping("192.168.1.1"), "internet_ping": lambda: ping("8.8.8.8"),
              "internet_https": https, "dns": dns}
    with concurrent.futures.ThreadPoolExecutor(len(probes)) as pool:
        while True:
            start = time.monotonic()
            now = dt.datetime.now().astimezone()
            local = link()
            away = (local["status"] == "active" and local["ip"]
                    and (local["ip"].startswith("192.168.4.") or
                         local["wifi_gateway"] not in (None, "192.168.1.1")))
            row = {"time": now.isoformat(timespec="seconds"), "link": local,
                   "scope": "other_network" if away else "monitoring"}
            failed = []
            if not away:
                jobs = {key: pool.submit(fn) for key, fn in probes.items()}
                row.update({key: job.result() for key, job in jobs.items()})
                failed = [key for key in probes if not row[key]["ok"]]
                if local["status"] != "active" or not local["ip"]:
                    failed.append("wifi_link")
            row["failed"] = failed
            append(LOG / (now.date().isoformat() + ".jsonl"), row)
            gap = (now - last).total_seconds() if last else None
            network = {k: row["link"][k] for k in ("ip", "wifi_gateway", "gateway", "default_interface")}
            if failed != previous or network != previous_network or (gap and gap > PERIOD * 2):
                append(LOG / "events.jsonl", {"time": row["time"], "failed": failed,
                       "scope": row["scope"], "previous": previous, "network": network, "previous_network": previous_network,
                       "sample_gap_s": gap})
            previous_network = network
            previous, last = failed, now
            if once:
                break
            time.sleep(max(0, PERIOD - (time.monotonic() - start)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    monitor(parser.parse_args().once)
