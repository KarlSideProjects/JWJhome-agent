"""Bounded filesystem capacity samples without device or user paths."""
import os
import re
import sys

import psutil


LOCAL_TYPES = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "vfat", "ntfs", "ntfs3"}


def _root_device(path):
    with open(path, encoding="utf-8") as mountinfo:
        for line in mountinfo:
            fields = line.split()
            if len(fields) > 6 and fields[4] == "/":
                return fields[2]
    return None


def collect():
    try:
        partitions = psutil.disk_partitions(all=True)
        if sys.platform == "win32":
            targets = [(p.mountpoint, p.mountpoint.upper()) for p in partitions
                       if "fixed" in p.opts.split(",") and re.fullmatch(r"[A-Za-z]:\\", p.mountpoint)]
        else:
            target = "/"
            if os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv") or os.getenv("container"):
                if os.getenv("FILESYSTEM_HOST_ROOT") != "/host-root":
                    return None
                target = "/host-root"
            elif not (root_device := _root_device("/proc/1/mountinfo")) or root_device != _root_device("/proc/self/mountinfo"):
                return None
            targets = [(target, "/") for p in partitions
                       if p.mountpoint == target and p.fstype.lower() in LOCAL_TYPES
                       and (p.device.startswith("/dev/") or p.fstype.lower() == "zfs")]
        result = []
        for path, label in targets[:26]:
            try:
                usage = psutil.disk_usage(path)
                result.append({"mount": label, "total_bytes": int(usage.total), "free_bytes": int(usage.free)})
            except (OSError, ValueError):
                continue
        return result if result else None
    except (OSError, ValueError):
        return None
