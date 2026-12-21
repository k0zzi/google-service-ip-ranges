"""
Google service IP ranges -> one firewall list. Standard library + netaddr.

Google publishes two lists (https://www.gstatic.com/ipranges/):
  goog.json   all IP ranges Google makes available to users on the internet
  cloud.json  ranges Google Cloud gives to its customers
Google's own documentation subtracts cloud.json from goog.json to get the ranges of
Google's APIs and services. This script does the same and writes the result to
/data/lists/google-service-ip-ranges.txt, one CIDR per line (netaddr order: IPv4 first, then IPv6).
Google's script is the reference; validation and keeping the old list on errors are our additions.

If anything fails (download, invalid JSON, empty list, invalid prefix, empty result, unexpected error),
the existing list is left untouched and the error is recorded in status.json.
"""
import datetime as dt
import http.client
import ipaddress
import json
import logging
import os
import signal
import sys
import tempfile
import time
import urllib.error
import urllib.request

import netaddr   # the library Google's own script uses

BASE_DIR = os.environ.get("DATA_DIR", "/data")
GOOG_URL = os.environ.get("GOOG_URL", "https://www.gstatic.com/ipranges/goog.json")
CLOUD_URL = os.environ.get("CLOUD_URL", "https://www.gstatic.com/ipranges/cloud.json")
SYNC_INTERVAL_MINUTES = int(os.environ.get("SYNC_INTERVAL_MINUTES", "0"))  # 0: run once
LIST_DIR = os.path.join(BASE_DIR, "lists")
LIST_FILE = os.path.join(LIST_DIR, "google-service-ip-ranges.txt")
STATUS_FILE = os.path.join(BASE_DIR, "status.json")
MAX_BYTES = 10 * 1024 * 1024
log = logging.getLogger("google-service-ip-ranges")


class ListError(Exception):
    """Any reason not to touch the existing list."""


def fetch_json(url, retries=3, backoff=2.0, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "google-service-ip-ranges/1.0"})
    last = None
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(backoff * 2 ** (attempt - 1))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ListError(f"{url}: response larger than {MAX_BYTES} bytes")
            try:
                return json.loads(body.decode("utf-8"))
            except ValueError as e:
                raise ListError(f"{url}: invalid JSON") from e
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code not in (429, 500, 502, 503, 504):
                break
        except (OSError, http.client.HTTPException) as e:   # DNS, timeout, connection dropped
            last = str(getattr(e, "reason", None) or e) or type(e).__name__
    raise ListError(f"{url}: download failed ({last})")


def parse_prefixes(doc, name):
    """Returns (networks, skipped) for a Google ipranges document; raises ListError if invalid.
    Like Google's script, every ipv4Prefix and ipv6Prefix of an entry is used, and entries
    without either key are skipped (counted in 'skipped')."""
    if not isinstance(doc, dict) or not isinstance(doc.get("prefixes"), list):
        raise ListError(f"{name}: no 'prefixes' list")
    if not doc.get("syncToken") or not doc.get("creationTime"):
        raise ListError(f"{name}: no syncToken/creationTime")
    nets, skipped = [], 0
    for entry in doc["prefixes"]:
        if not isinstance(entry, dict):
            raise ListError(f"{name}: invalid entry {entry!r}")
        keys = [k for k in ("ipv4Prefix", "ipv6Prefix") if k in entry]
        if not keys:
            skipped += 1
            continue
        for key in keys:
            value = entry[key]
            if not isinstance(value, str):
                raise ListError(f"{name}: invalid prefix {value!r}")
            try:
                net = ipaddress.ip_network(value, strict=True)
            except ValueError as e:
                raise ListError(f"{name}: invalid prefix {value!r}") from e
            if net.version != (4 if key == "ipv4Prefix" else 6):
                raise ListError(f"{name}: {key} holds {value}")
            if not net.is_global:
                raise ListError(f"{name}: non-global prefix {value}")
            nets.append(net)
    if not nets:
        raise ListError(f"{name}: empty prefix list")
    return nets, skipped


def subtract(goog, cloud):
    """goog minus cloud, the same operation as Google's published script:
    netaddr.IPSet(goog) - netaddr.IPSet(cloud), then iter_cidrs()."""
    diff = netaddr.IPSet(str(n) for n in goog) - netaddr.IPSet(str(n) for n in cloud)
    return [ipaddress.ip_network(str(c)) for c in diff.iter_cidrs()]


def atomic_write(path, data):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp_")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def run():
    os.makedirs(LIST_DIR, exist_ok=True)
    now = dt.datetime.now().isoformat(timespec="seconds")
    status = {"last_attempt": now}
    try:
        with open(STATUS_FILE, encoding="utf-8") as f:
            old = json.load(f)
        status["last_success"] = old.get("last_success") if isinstance(old, dict) else None
    except (OSError, ValueError):
        status["last_success"] = None
    try:
        goog_doc, cloud_doc = fetch_json(GOOG_URL), fetch_json(CLOUD_URL)
        goog, goog_skipped = parse_prefixes(goog_doc, "goog.json")
        cloud, cloud_skipped = parse_prefixes(cloud_doc, "cloud.json")
        nets = subtract(goog, cloud)
        if not nets:
            raise ListError("goog.json minus cloud.json is empty")
        data = ("\n".join(str(n) for n in nets) + "\n").encode("ascii")
        changed = True
        if os.path.exists(LIST_FILE):
            with open(LIST_FILE, "rb") as f:
                changed = f.read() != data
        if changed:
            atomic_write(LIST_FILE, data)
        status.update({"ok": True, "error": None, "last_success": dt.datetime.now().isoformat(timespec="seconds"),
                       "changed": changed, "entries": len(nets),
                       "ipv4": sum(n.version == 4 for n in nets), "ipv6": sum(n.version == 6 for n in nets),
                       "goog_prefixes": len(goog), "cloud_prefixes": len(cloud),
                       "skipped_entries": goog_skipped + cloud_skipped,
                       "goog_sync_token": str(goog_doc["syncToken"]), "cloud_sync_token": str(cloud_doc["syncToken"])})
        log.info(f"OK: {len(nets)} entries ({'changed' if changed else 'unchanged'}).")
        code = 0
    except ListError as e:
        status.update({"ok": False, "error": str(e)})
        log.error(f"Failed, existing list kept: {e}")
        code = 1
    except Exception as e:   # unexpected: keep the loop alive and make it visible
        status.update({"ok": False, "error": f"unexpected error: {type(e).__name__}: {e}"})
        log.exception("Unexpected error, existing list kept")
        code = 1
    try:
        atomic_write(STATUS_FILE, json.dumps(status, indent=1).encode("utf-8"))
    except OSError as e:
        log.error(f"Could not write {STATUS_FILE}: {e}")
        code = 1
    return code


def _stop(signum, frame):
    log.info("Stop signal received, exiting.")
    sys.exit(0)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", stream=sys.stdout)
    # As PID 1 in a container, Python ignores SIGTERM unless a handler is set (docker stop).
    signal.signal(signal.SIGTERM, _stop)
    if SYNC_INTERVAL_MINUTES <= 0:
        return run()
    while True:
        run()
        time.sleep(SYNC_INTERVAL_MINUTES * 60)


if __name__ == "__main__":
    sys.exit(main())
