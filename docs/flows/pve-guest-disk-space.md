# PVE guest disk space contract

PVE virtualization v1 guests may include `disk_space` with nullable `used_bytes` and `total_bytes`, measured in bytes. Both the HTTPS API and local snapshot paths use existing cluster resource data and the same guest conversion. The field is omitted when neither value is known. A known zero is preserved; an unknown value is null.

Running containers report root filesystem usage and capacity. Stopped containers omit the field because PVE supplies placeholders. QEMU reports its boot disk capacity when known, not total capacity across disks, and never reports guest usage from PVE's placeholder. Zero QEMU capacity means unknown. Disk I/O counters remain separate. These values share guest snapshot freshness and permissions; they require no additional API requests or privileges.

The conversion is in `hwmonitor_mqtt/collectors/pve.py`. The HTTPS client reads `/cluster/resources` through `hwmonitor_mqtt/clients/pve.py`; the local collector and reader use `hwmonitor_mqtt/collectors/pve_local.py` and `hwmonitor_mqtt/clients/pve_snapshot.py`. The local path is covered by `sender.pve-local`; HTTPS fallback internals remain outside the flow inventory.
