"""Cached PVE guest inventory, independent of the host metric publish loop."""

from decimal import Decimal, InvalidOperation
import json
import math
import re
import threading
import time

from hwmonitor_mqtt.clients.pve import PveError


MAX_PAYLOAD_BYTES = 262144


def _number(value, *, integer=False):
    if value is None:
        return None
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not finite:
        raise PveError("invalid_inventory")
    if value < 0 or (integer and int(value) != value):
        raise PveError("invalid_inventory")
    return int(value) if integer else float(value)


_SLOT = {"lxc": re.compile(r"(?:rootfs|mp[0-9]+)\Z"),
         "qemu": re.compile(r"(?:scsi|sata|virtio|ide)[0-9]+\Z")}
_CLOUDINIT = re.compile(r"[:/](?:vm-[0-9]+-)?cloudinit(?:\.(?:raw|qcow|qcow2|qed|vmdk|cloop))?$")
_SIZE = re.compile(r"([0-9]+(?:\.[0-9]+)?)(?:([KMGTPE])(?:iB)?)?", re.IGNORECASE)


def _size(value):
    match = _SIZE.fullmatch(value)
    if not match:
        return None
    try:
        numerator, denominator = Decimal(match[1]).as_integer_ratio()
        power = " KMGTPE".index((match[2] or " ").upper())
        size = numerator * 1024**power // denominator
        return size if size <= 2**63 - 1 else None
    except (InvalidOperation, ValueError, OverflowError):
        return None


def guest_disks(kind, config, resource):
    """Return only public fields, or None if the config cannot be interpreted."""
    if kind not in _SLOT or not isinstance(config, dict):
        return None
    disks = []
    for slot, value in config.items():
        if not isinstance(slot, str) or not _SLOT[kind].fullmatch(slot):
            continue
        if not isinstance(value, str) or not value or len(value) > 8192:
            return None
        parts = value.split(",")
        properties = dict(part.split("=", 1) for part in parts if "=" in part)
        volume = properties.get("volume", properties.get("file", parts[0]))
        if not volume or volume.startswith(("volume=", "file=")):
            return None
        if kind == "qemu" and (volume == "none" or properties.get("media") == "cdrom"
                               or _CLOUDINIT.search(volume)):
            continue
        path = "/" if slot == "rootfs" else properties.get("mp") if kind == "lxc" else None
        if kind == "lxc" and (not isinstance(path, str) or not path.startswith("/") or len(path) > 4096):
            return None
        used = None
        if kind == "lxc" and slot == "rootfs" and resource.get("status") == "running":
            disk, maximum = resource.get("disk"), resource.get("maxdisk")
            if type(disk) is int and 0 <= disk <= 2**63 - 1 and (disk != 0 or type(maximum) is int and maximum > 0):
                used = disk
        disks.append({"slot": slot, "mount_path": path, "used_bytes": used,
                      "total_bytes": _size(properties.get("size", ""))})
    return disks


def valid_guest_disks(kind, details):
    if kind not in _SLOT or not isinstance(details, list) or len(details) > 256:
        return False
    seen = set()
    for disk in details:
        if not isinstance(disk, dict) or set(disk) != {"slot", "mount_path", "used_bytes", "total_bytes"}:
            return False
        slot, path = disk["slot"], disk["mount_path"]
        if not isinstance(slot, str) or not _SLOT[kind].fullmatch(slot) or slot in seen:
            return False
        seen.add(slot)
        if kind == "qemu" and path is not None or kind == "lxc" and (
                not isinstance(path, str) or not path.startswith("/") or len(path) > 4096):
            return False
        if any(value is not None and (type(value) is not int or not 0 <= value <= 2**63 - 1)
               for value in (disk["used_bytes"], disk["total_bytes"])):
            return False
        if kind == "qemu" and disk["used_bytes"] is not None:
            return False
    return True


def _guest(row, config):
    if not isinstance(row, dict):
        raise PveError("invalid_inventory")
    vmid, kind, node = row.get("vmid"), row.get("type"), row.get("node")
    if not isinstance(node, str) or not node or isinstance(vmid, bool) or not isinstance(vmid, int) or not 0 < vmid <= 999999999 or kind not in {"qemu", "lxc"}:
        raise PveError("invalid_inventory")
    name, status = row.get("name"), row.get("status")
    if name is None or name == "":
        name = f"{kind}-{vmid}"
    if status is None or status == "":
        status = "unknown"
    if not isinstance(name, str) or not name or len(name) > 128 or not isinstance(status, str) or not status or len(status) > 32:
        raise PveError("invalid_inventory")
    if node != config.node:
        return None
    cpu = _number(row.get("cpu"))
    if cpu is not None and cpu > 1:
        raise PveError("invalid_inventory")
    vcpus = _number(row.get("maxcpu"), integer=True)
    if vcpus is not None and vcpus > 4096:
        raise PveError("invalid_inventory")
    if vcpus == 0:
        vcpus = None
    used, total = _number(row.get("mem"), integer=True), _number(row.get("maxmem"), integer=True)
    if max(used or 0, total or 0) > 2**63 - 1:
        raise PveError("invalid_inventory")
    percent = round(100 * used / total, 1) if used is not None and total else None
    guest = {
        "id": f"{config.cluster_id}:{kind}:{vmid}", "vmid": vmid, "type": kind, "node": config.node,
        "name": name, "status": status, "uptime": _number(row.get("uptime"), integer=True),
        "vcpus": vcpus, "memory_basis": "pve",
        "cpu": {"percent_total": round(cpu * 100, 1) if cpu is not None else None},
        "memory": {"ram": {"used": used, "total": total, "percent": percent}},
        "network_io": {"total": {"rate": {"rx_bytes_per_s": None, "tx_bytes_per_s": None}}},
        "disk_io": {"total": {"rate": {"read_bytes_per_s": None, "write_bytes_per_s": None}}},
    }
    if kind == "qemu" or status == "running":
        disk_used = _number(row.get("disk"), integer=True) if kind == "lxc" else None
        disk_total = _number(row.get("maxdisk"), integer=True)
        if max(disk_used or 0, disk_total or 0) > 2**63 - 1:
            raise PveError("invalid_inventory")
        if kind == "qemu" and disk_total == 0:
            disk_total = None
        if kind == "lxc" and disk_used == 0 and disk_total == 0:
            disk_used = disk_total = None
        if disk_used is not None or disk_total is not None:
            guest["disk_space"] = {"used_bytes": disk_used, "total_bytes": disk_total}
    details = row.get("guest_disks")
    if valid_guest_disks(kind, details):
        guest["disks"] = details
    return guest


class PveCollector:
    def __init__(self, client, poll_interval=10, wall_clock=time.time, monotonic=time.monotonic):
        self.client, self.poll_interval = client, poll_interval
        self.wall_clock, self.monotonic = wall_clock, monotonic
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._last_good = None
        self._baselines = {}
        self._disk_times = {}
        self._snapshot = self._envelope(getattr(client, "config", None), "error" if client else "unconfigured")
        if client:
            self._snapshot["error"] = "not_observed"

    @staticmethod
    def _envelope(config, status):
        snapshot = {"version": 1, "provider": "pve", "cluster_id": config.cluster_id if config else None,
                    "node": config.node if config else None, "observed_at": None, "status": status}
        return snapshot

    def _filtered(self, snapshot):
        result = json.loads(json.dumps(snapshot))
        now = self.wall_clock()
        for guest in result.get("guests", []):
            observed = self._disk_times.get(guest["id"])
            if type(observed) is not int or not 0 <= now - observed <= 600:
                guest.pop("disks", None)
        return result

    def snapshot(self):
        with self._lock:
            return self._filtered(self._snapshot)

    def capacity_error(self):
        with self._lock:
            snapshot = self._envelope(getattr(self.client, "config", None), "error")
            snapshot["observed_at"] = self._last_good.get("observed_at") if self._last_good else None
            snapshot["status"], snapshot["error"] = "error", "capacity_error"
            self._snapshot = snapshot
            return json.loads(json.dumps(snapshot))

    def mark_error(self, code):
        with self._lock:
            self._snapshot = self._envelope(None, "error")
            self._snapshot["error"] = str(code)[:64]

    def poll_once(self, now=None):
        config = getattr(self.client, "config", None)
        if self.client is None:
            return self.snapshot()
        try:
            rows = self.client.resources()
            sample_time = getattr(self.client, "observed_at", None)
            if sample_time is not None and self._last_good:
                previous_time = self._last_good["observed_at"]
                if sample_time < previous_time:
                    raise PveError("invalid_snapshot")
                if sample_time == previous_time:
                    candidate = json.loads(json.dumps(self._last_good))
                    by_id = {guest["id"]: guest for guest in candidate["guests"]}
                    disk_times = {}
                    for guest in by_id.values():
                        guest.pop("disks", None)
                    refreshed = set()
                    for row in rows:
                        current = _guest(row, config)
                        if current is None or current["id"] not in by_id:
                            continue
                        if current["id"] in refreshed:
                            raise PveError("invalid_inventory")
                        refreshed.add(current["id"])
                        prior = by_id[current["id"]]
                        if any(current.get(key) != prior.get(key) for key in
                               ("name", "status", "uptime", "node", "type", "vmid", "disk_space")):
                            continue
                        timestamp = row.get("guest_disks_at")
                        if ("disks" in current and type(timestamp) is int and timestamp == sample_time
                                and 0 <= self.wall_clock() - timestamp <= 600):
                            prior["disks"] = current["disks"]
                            disk_times[current["id"]] = timestamp
                    if len(json.dumps(candidate, separators=(",", ":")).encode()) > MAX_PAYLOAD_BYTES:
                        for guest in by_id.values():
                            guest.pop("disks", None)
                        disk_times = {}
                    with self._lock:
                        self._last_good = self._snapshot = candidate
                        self._disk_times = disk_times
                        return self._filtered(self._snapshot)
            guests = []
            disk_times = {}
            seen = set()
            baselines = dict(self._baselines)
            observed = sample_time if sample_time is not None else self.monotonic()
            for row in rows:
                guest = _guest(row, config)
                if guest is None:
                    continue
                if guest["id"] in seen:
                    raise PveError("invalid_inventory")
                seen.add(guest["id"])
                timestamp = row.get("guest_disks_at")
                if ("disks" in guest and type(sample_time) is int and type(timestamp) is int
                        and timestamp == sample_time and 0 <= self.wall_clock() - timestamp <= 600):
                    disk_times[guest["id"]] = timestamp
                else:
                    guest.pop("disks", None)
                counters = tuple(_number(row.get(key), integer=True) for key in ("netin", "netout", "diskread", "diskwrite"))
                if any(value is not None and value > 2**63 - 1 for value in counters):
                    raise PveError("invalid_inventory")
                previous = self._baselines.get(guest["id"])
                reset = previous is None
                if previous:
                    reset = (previous["node"] != guest["node"] or
                             previous["uptime"] is not None and guest["uptime"] is not None and guest["uptime"] < previous["uptime"] or
                             any(old is not None and new is not None and new < old
                                 for old, new in zip(previous["counters"], counters)))
                elapsed = observed - previous["time"] if previous else 0
                values = [None] * 4
                if previous and not reset and elapsed > 0:
                    values = [round((new - old) / elapsed, 2) if old is not None and new is not None else None
                              for old, new in zip(previous["counters"], counters)]
                    if any(value is not None and (not math.isfinite(value) or value > 2**63 - 1) for value in values):
                        raise PveError("invalid_inventory")
                guest["network_io"]["total"]["rate"] = {"rx_bytes_per_s": values[0], "tx_bytes_per_s": values[1]}
                guest["disk_io"]["total"]["rate"] = {"read_bytes_per_s": values[2], "write_bytes_per_s": values[3]}
                baselines[guest["id"]] = {"node": guest["node"], "uptime": guest["uptime"], "counters": counters, "time": observed}
                guests.append(guest)
            candidate = {"version": 1, "provider": "pve", "cluster_id": config.cluster_id,
                         "node": config.node, "observed_at": sample_time if sample_time is not None else int(self.wall_clock() if now is None else now),
                         "status": "ok", "guests": guests}
            if len(json.dumps(candidate, separators=(",", ":")).encode()) > MAX_PAYLOAD_BYTES:
                for guest in guests:
                    guest.pop("disks", None)
            if len(json.dumps(candidate, separators=(",", ":")).encode()) > MAX_PAYLOAD_BYTES:
                for guest in guests:
                    guest.pop("disk_space", None)
            if len(json.dumps(candidate, separators=(",", ":")).encode()) > MAX_PAYLOAD_BYTES:
                raise PveError("capacity_error")
            self._baselines = {key: value for key, value in baselines.items() if key in seen}
            snapshot = candidate
        except (PveError, AttributeError, TypeError, ValueError) as error:
            code = str(error) if isinstance(error, PveError) else "invalid_inventory"
            snapshot = dict(self._last_good or self._envelope(config, "error"))
            if "guests" in snapshot:
                snapshot["guests"] = [{key: value for key, value in guest.items() if key != "disks"}
                                      for guest in snapshot["guests"]]
            snapshot["status"], snapshot["error"] = "error", code[:64]
        with self._lock:
            self._snapshot = snapshot
            if snapshot.get("status") == "ok":
                self._last_good = snapshot
                self._disk_times = disk_times
            return self._filtered(snapshot)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="pve-poller", daemon=True)
        self._thread.start()

    def _run(self):
        deadline = self.monotonic()
        while not self._stop.is_set():
            self.poll_once()
            deadline += self.poll_interval
            if deadline < self.monotonic():
                deadline = self.monotonic() + self.poll_interval
            self._stop.wait(max(0, deadline - self.monotonic()))

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
