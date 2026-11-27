"""Collect a bounded, read-only snapshot from the local PVE node."""

import json
import os
import re
import selectors
import signal
import socket
import stat
import subprocess
import time

from hwmonitor_mqtt.collectors.pve import guest_disks, valid_guest_disks


_PVESH = "/usr/bin/pvesh"
_MAX_OUTPUT = 1048576
_TIMEOUT = 15
_TOTAL_TIMEOUT = 30
_MAX_TOTAL = 900000
_MAX_DISKS = 64
_MAX_GUEST_CONFIGS = 9
_CONFIG_TIMEOUT = 2
_CONFIG_BUDGET = 4
_CONFIG_MAX_AGE = 600


def _run(args, timeout):
    for path in ("/", "/usr", "/usr/bin", _PVESH):
        info = os.lstat(path)
        if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
            raise OSError("untrusted pvesh path")
        if path == _PVESH and (not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o111):
            raise OSError("invalid pvesh executable")
        if path != _PVESH and not stat.S_ISDIR(info.st_mode):
            raise OSError("invalid pvesh directory")
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
                               start_new_session=True)
    deadline = time.monotonic() + timeout
    output = bytearray()
    completed = False
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise TimeoutError
                chunk = os.read(process.stdout.fileno(), min(65536, _MAX_OUTPUT + 1 - len(output)))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > _MAX_OUTPUT:
                    raise ValueError("output too large")
        if process.wait(timeout=max(0, deadline - time.monotonic())):
            raise RuntimeError("pvesh failed")
        completed = True
        return output
    finally:
        if not completed:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait()
        process.stdout.close()


def collect_snapshot(*, runner=_run, hostname=socket.gethostname, clock=time.time, monotonic=time.monotonic,
                     previous=None, on_ready=None):
    node = hostname()
    if isinstance(node, str):
        node = node.split(".", 1)[0]
    if not isinstance(node, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,127}", node):
        raise ValueError("invalid local hostname")
    snapshot = {"version": 1, "node": node, "observed_at": int(clock()),
                "resources": None, "disks": None, "smart": {}, "errors": {}}

    deadline = monotonic() + _TOTAL_TIMEOUT
    total = 0

    def get(endpoint, *args, timeout=_TIMEOUT, account=True):
        nonlocal total
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("snapshot deadline")
        raw = runner([_PVESH, "--noproxy", "get", endpoint, "--output-format", "json", *args], min(timeout, remaining))
        if len(raw.encode() if isinstance(raw, str) else raw) > _MAX_OUTPUT:
            raise ValueError("output too large")
        value = json.loads(raw)
        if account:
            total += len(json.dumps(value).encode())
        if total > _MAX_TOTAL:
            raise ValueError("snapshot too large")
        return value

    try:
        resources = get("/cluster/resources", "--type", "vm")
        if not isinstance(resources, list) or any(not isinstance(row, dict) for row in resources):
            raise ValueError
        snapshot["resources"] = [{key: value for key, value in row.items() if key not in {"guest_disks", "guest_disks_at"}}
                                 for row in resources if row.get("node") == node]
    except (ValueError, TypeError, OSError, subprocess.SubprocessError, RuntimeError):
        snapshot["errors"]["resources"] = "collection_failed"

    try:
        disks = get(f"/nodes/{node}/disks/list")
        if not isinstance(disks, list) or any(not isinstance(row, dict) for row in disks):
            raise ValueError
        snapshot["disks"] = disks
    except (ValueError, TypeError, OSError, subprocess.SubprocessError, RuntimeError):
        snapshot["errors"]["disks"] = "collection_failed"
        disks = []

    if len(disks) > _MAX_DISKS:
        snapshot["errors"]["disk_limit"] = len(disks) - _MAX_DISKS
    for row in disks[:_MAX_DISKS]:
        path = row.get("devpath") or row.get("path") or row.get("dev")
        if (not isinstance(path, str) or not re.fullmatch(r"/dev/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", path)
                or any(part in {".", ".."} for part in path.split("/")) or len(path) > 512):
            snapshot["errors"]["invalid_disks"] = snapshot["errors"].get("invalid_disks", 0) + 1
            continue
        try:
            smart = get(f"/nodes/{node}/disks/smart", "--disk", path)
            if not isinstance(smart, dict):
                raise ValueError
            snapshot["smart"][path] = smart
        except (ValueError, TypeError, OSError, subprocess.SubprocessError, RuntimeError):
            snapshot["errors"].setdefault("smart", {})[path] = "collection_failed"
    resources = snapshot["resources"] or []
    eligible = sorted((row for row in resources if row.get("node") == node
                       and row.get("type") in ("lxc", "qemu")
                       and type(row.get("vmid")) is int and 0 < row["vmid"] <= 999999999),
                      key=lambda row: (row["type"], row["vmid"]))
    previous = previous if isinstance(previous, dict) and previous.get("node") == node else {}
    old_rows = previous.get("resources")
    old_rows = old_rows if isinstance(old_rows, list) else []
    cached = {(row.get("type"), row.get("vmid")): row for row in old_rows if isinstance(row, dict)
              and row.get("type") in ("lxc", "qemu") and type(row.get("vmid")) is int}
    for row in eligible:
        old = cached.get((row["type"], row["vmid"]), {})
        observed = old.get("guest_disks_at")
        details = old.get("guest_disks")
        name, old_name = row.get("name"), old.get("name")
        uptime, old_uptime = row.get("uptime"), old.get("uptime")
        if (isinstance(name, str) and name and name == old_name
                and row.get("status") == old.get("status") == "running"
                and type(uptime) is int and type(old_uptime) is int and 0 < old_uptime <= uptime
                and type(observed) is int and 0 <= snapshot["observed_at"] - observed <= _CONFIG_MAX_AGE
                and valid_guest_disks(row["type"], details)):
            encoded = len(json.dumps(details).encode()) + 64
            if total + encoded > _MAX_TOTAL:
                continue
            total += encoded
            row["guest_disks"] = [dict(disk) for disk in details]
            row["guest_disks_at"] = observed
            # Usage is sampled with this resource record, not the cached config.
            for disk in row["guest_disks"]:
                if disk["slot"] == "rootfs":
                    used, maximum = row.get("disk"), row.get("maxdisk")
                    disk["used_bytes"] = used if (row.get("status") == "running" and type(used) is int
                        and 0 <= used <= 2**63 - 1 and (used != 0 or type(maximum) is int and maximum > 0)) else None
    cursor = previous.get("guest_disks_cursor", 0)
    cursor = cursor if type(cursor) is int and cursor >= 0 else 0
    snapshot["guest_disks_cursor"] = cursor % len(eligible) if eligible else 0
    if on_ready is not None:
        on_ready(snapshot)
    config_deadline = min(deadline, monotonic() + _CONFIG_BUDGET)
    for _ in range(min(_MAX_GUEST_CONFIGS, len(eligible))):
        remaining = config_deadline - monotonic()
        if remaining < _CONFIG_TIMEOUT:
            break
        row = eligible[snapshot["guest_disks_cursor"]]
        snapshot["guest_disks_cursor"] = (snapshot["guest_disks_cursor"] + 1) % len(eligible)
        try:
            config = get(f"/nodes/{node}/{row['type']}/{row['vmid']}/config", "--current", "1",
                         timeout=min(_CONFIG_TIMEOUT, remaining), account=False)
            details = guest_disks(row['type'], config, row)
            if details is not None:
                encoded = len(json.dumps(details).encode()) + 64
                old_size = len(json.dumps(row['guest_disks']).encode()) + 64 if 'guest_disks' in row else 0
                if total - old_size + encoded <= _MAX_TOTAL:
                    row['guest_disks'] = details
                    row['guest_disks_at'] = snapshot["observed_at"]
                    total += encoded - old_size
        except (ValueError, TypeError, OSError, subprocess.SubprocessError, RuntimeError):
            continue
    return snapshot
