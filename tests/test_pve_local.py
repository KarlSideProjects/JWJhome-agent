import json

from hwmonitor_mqtt.collectors.pve_local import collect_snapshot


def test_snapshot_filters_local_guests_and_keeps_partial_disk_results():
    calls = []

    def runner(args, timeout):
        calls.append(args)
        endpoint = args[3]
        if endpoint == '/cluster/resources':
            return json.dumps([{'node': 'host', 'vmid': 1}, {'node': 'other', 'vmid': 2}])
        if endpoint.endswith('/disks/list'):
            return json.dumps([{'devpath': '/dev/sda'}, {'devpath': '/dev/sdb'}, {'devpath': '/dev/../bad'}, {'devpath': '/dev/bad\nname'}])
        if args[-1] == '/dev/sdb':
            raise RuntimeError('failure')
        return json.dumps({'health': 'PASSED'})

    result = collect_snapshot(runner=runner, hostname=lambda: 'host', clock=lambda: 123)
    assert result['observed_at'] == 123
    assert result['resources'] == [{'node': 'host', 'vmid': 1}]
    assert result['smart'] == {'/dev/sda': {'health': 'PASSED'}}
    assert '/dev/sdb' in result['errors']['smart']
    assert result['errors']['invalid_disks'] == 2
    assert all(call[0] == '/usr/bin/pvesh' and call[1:3] == ['--noproxy', 'get'] for call in calls)
    assert all(call.count('--noproxy') == 1 for call in calls)
    assert len(calls) == 4


def test_source_failure_does_not_hide_other_sources():
    def runner(args, timeout):
        if args[3] == '/cluster/resources':
            raise RuntimeError('failure')
        return '[]'

    result = collect_snapshot(runner=runner, hostname=lambda: 'host', clock=lambda: 1)
    assert result['resources'] is None
    assert result['disks'] == []
    assert result['errors']['resources'] == 'collection_failed'


def test_invalid_hostname_is_rejected():
    import pytest
    with pytest.raises(ValueError):
        collect_snapshot(runner=lambda args, timeout: '[]', hostname=lambda: '../bad')


def test_successful_snapshot():
    def runner(args, timeout):
        if args[3] == '/cluster/resources':
            return '[{"node":"host","vmid":100}]'
        if args[3].endswith('/disks/list'):
            return '[{"devpath":"/dev/sda"}]'
        return '{"health":"PASSED"}'

    result = collect_snapshot(runner=runner, hostname=lambda: 'host', clock=lambda: 10)
    assert result == {'version': 1, 'node': 'host', 'observed_at': 10,
                      'resources': [{'node': 'host', 'vmid': 100}],
                      'disks': [{'devpath': '/dev/sda'}],
                      'smart': {'/dev/sda': {'health': 'PASSED'}}, 'errors': {}, 'guest_disks_cursor': 0}


def test_fqdn_uses_proxmox_short_node():
    result = collect_snapshot(runner=lambda args, timeout: '[]', hostname=lambda: 'host.example', clock=lambda: 1)
    assert result['node'] == 'host'


def test_deadline_and_disk_limit_are_reported():
    now = [0]
    calls = []

    def runner(args, timeout):
        calls.append((args, timeout))
        if args[3] == '/cluster/resources':
            return '[]'
        if args[3].endswith('/disks/list'):
            return json.dumps([{'devpath': f'/dev/disk{i}'} for i in range(70)])
        now[0] = 31
        return '{}'

    result = collect_snapshot(runner=runner, hostname=lambda: 'host', clock=lambda: 1, monotonic=lambda: now[0])
    assert result['errors']['disk_limit'] == 6
    assert len(result['errors']['smart']) == 63
    assert len(calls) == 3
    assert all(timeout <= 15 for _, timeout in calls)


def test_oversize_response_is_a_source_failure():
    def runner(args, timeout):
        return ' ' * 1048577 if args[3] == '/cluster/resources' else '[]'

    result = collect_snapshot(runner=runner, hostname=lambda: 'host', clock=lambda: 1)
    assert result['errors']['resources'] == 'collection_failed'
    assert result['disks'] == []


def test_timeout_kills_descendant_without_touching_other_process(tmp_path):
    import os
    import subprocess
    import sys
    import time
    from unittest.mock import patch
    import pytest
    from hwmonitor_mqtt.collectors import pve_local

    pidfile = tmp_path / 'child.pid'
    code = ("import subprocess,time; child=subprocess.Popen(['sleep','60']); "
            f"open({str(pidfile)!r},'w').write(str(child.pid)); time.sleep(60)")
    actual_popen = subprocess.Popen
    unrelated = actual_popen(['sleep', '60'])
    def spawn(*args, **kwargs):
        return actual_popen([sys.executable, '-c', code], **kwargs)
    def trusted(path):
        return type('Info', (), {'st_uid': 0, 'st_mode': 0o100755 if path == pve_local._PVESH else 0o40755})()
    child_pid = None
    try:
        with patch.object(pve_local.os, 'lstat', side_effect=trusted), patch.object(pve_local.subprocess, 'Popen', side_effect=spawn):
            with pytest.raises(TimeoutError):
                pve_local._run(['ignored'], 1)
        child_pid = int(pidfile.read_text())
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                state = open(f'/proc/{child_pid}/stat').read().split(') ')[1][0]
            except (FileNotFoundError, ProcessLookupError):
                break
            if state == 'Z':
                break
            time.sleep(0.02)
        else:
            pytest.fail('descendant remains running')
        assert unrelated.poll() is None
    finally:
        if child_pid is None and pidfile.exists():
            child_pid = int(pidfile.read_text())
        if child_pid is not None:
            try:
                os.kill(child_pid, 9)
            except ProcessLookupError:
                pass
        unrelated.kill()
        unrelated.wait()


def test_fixed_pvesh_path_ignores_environment_path(monkeypatch):
    import pytest
    from hwmonitor_mqtt.collectors import pve_local

    # Proxmox installs SCRIPTS to BINDIR: https://raw.githubusercontent.com/proxmox/pve-manager/master/bin/Makefile
    # BINDIR is /usr/bin: https://raw.githubusercontent.com/proxmox/pve-manager/master/defines.mk
    checked = []
    calls = []
    def trusted(path):
        checked.append(path)
        mode = 0o100755 if path == '/usr/bin/pvesh' else 0o40755
        return type('Info', (), {'st_uid': 0, 'st_mode': mode})()
    def fail_launch(args, **kwargs):
        calls.append((args, kwargs))
        raise FileNotFoundError
    monkeypatch.setenv('PATH', '/tmp/untrusted')
    monkeypatch.setattr(pve_local.os, 'lstat', trusted)
    monkeypatch.setattr(pve_local.subprocess, 'Popen', fail_launch)
    with pytest.raises(FileNotFoundError):
        pve_local._run(['/usr/bin/pvesh', '--noproxy'], 1)
    assert checked == ['/', '/usr', '/usr/bin', '/usr/bin/pvesh']
    assert calls[0][0][0] == '/usr/bin/pvesh'
    assert calls[0][1]['env']['PATH'] == '/usr/sbin:/usr/bin:/sbin:/bin'
    assert '/tmp/untrusted' not in calls[0][1]['env']['PATH']


def test_untrusted_bin_directory_prevents_execution(monkeypatch):
    import pytest
    from hwmonitor_mqtt.collectors import pve_local

    def untrusted(path):
        mode = 0o40777 if path == '/usr/bin' else 0o40755
        return type('Info', (), {'st_uid': 0, 'st_mode': mode})()
    monkeypatch.setattr(pve_local.os, 'lstat', untrusted)
    monkeypatch.setattr(pve_local.subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('untrusted executable launched'))
    with pytest.raises(OSError, match='untrusted'):
        pve_local._run(['/usr/bin/pvesh'], 1)


from hwmonitor_mqtt.collectors.pve import guest_disks


def test_current_config_disks_only():
    ct = guest_disks('lxc', {'rootfs': 'local:vm-100-disk-0,size=8G',
                             'mp0': '/srv/private,mp=/data,size=1.5G',
                             'unused0': 'local:old'},
                     {'status': 'running', 'disk': 0, 'maxdisk': 10})
    assert ct == [{'slot': 'rootfs', 'mount_path': '/', 'used_bytes': 0, 'total_bytes': 8 * 1024**3},
                  {'slot': 'mp0', 'mount_path': '/data', 'used_bytes': None, 'total_bytes': 3 * 1024**3 // 2}]
    vm = guest_disks('qemu', {'scsi0': 'local:vm-101-disk-0,size=32G',
                              'ide2': 'local:iso/x.iso,media=cdrom',
                              'ide1': 'local:vm-101-cloudinit,media=disk',
                              'efidisk0': 'local:secret', 'unused0': 'local:secret'}, {})
    assert vm == [{'slot': 'scsi0', 'mount_path': None, 'used_bytes': None, 'total_bytes': 32 * 1024**3}]
    assert guest_disks('lxc', {'mp0': 'local:disk,size=1G'}, {}) is None
    assert guest_disks('qemu', {}, {}) == []


def test_current_config_supports_binary_suffix_and_fractional_bytes():
    disks = guest_disks('lxc', {
        'rootfs': 'local:root,size=1GiB',
        'mp0': 'local:data,mp=/data,size=2.1G',
        'mp1': 'local:unknown,mp=/unknown,size=1GB',
        'mp2': 'local:large,mp=/large,size=8EiB',
    }, {})
    assert [disk['total_bytes'] for disk in disks] == [1073741824, 2254857830, None, None]


def test_snapshot_prioritizes_smart_and_limits_config_queries():
    calls = []
    def runner(args, timeout):
        endpoint = args[3]
        calls.append((endpoint, timeout))
        if endpoint == '/cluster/resources':
            return json.dumps([{'node': 'node', 'type': 'qemu', 'vmid': i} for i in range(100, 120)] +
                              [{'node': 'node', 'type': '../qemu', 'vmid': 1}])
        if endpoint.endswith('/disks/list'):
            return '[{"devpath":"/dev/sda"}]'
        if endpoint.endswith('/disks/smart'):
            return '{}'
        assert args[-2:] == ['--current', '1']
        return '{"scsi0":"local:vm-100-disk-0,size=1G", "secret":"hidden"}'
    snapshot = collect_snapshot(runner=runner, hostname=lambda: 'node', clock=lambda: 1)
    assert [item[0].split('/')[-1] for item in calls[:3]] == ['resources', 'list', 'smart']
    assert len(calls) == 12
    assert all(timeout <= 2 for _, timeout in calls[3:])
    assert sum('guest_disks' in row for row in snapshot['resources']) == 9
    assert 'secret' not in json.dumps(snapshot)
    assert all('guest_disks' not in row for row in snapshot['resources'] if row['type'] != 'qemu')


def test_legacy_snapshot_and_size_fallback():
    from hwmonitor_mqtt.collectors.pve import PveCollector
    from hwmonitor_mqtt.clients.pve_snapshot import LocalPveConfig

    class Client:
        config = LocalPveConfig('cluster', 'node')
        observed_at = 100
        def resources(self):
            disk = {'slot': 'scsi0', 'mount_path': None, 'used_bytes': None, 'total_bytes': 1024}
            return [{'node': 'node', 'type': 'qemu', 'vmid': 100},
                    {'node': 'node', 'type': 'qemu', 'vmid': 101, 'guest_disks': [disk], 'guest_disks_at': 100}]

    collector = PveCollector(Client(), wall_clock=lambda: 100)
    result = collector.poll_once()
    assert 'disks' not in result['guests'][0]
    assert result['guests'][1]['disks'][0]['total_bytes'] == 1024
    import hwmonitor_mqtt.collectors.pve as module
    original = module.MAX_PAYLOAD_BYTES
    try:
        module.MAX_PAYLOAD_BYTES = len(json.dumps(result, separators=(',', ':')).encode()) - 1
        result = collector.poll_once()
        assert result['status'] == 'ok'
        assert all('disks' not in guest for guest in result['guests'])
    finally:
        module.MAX_PAYLOAD_BYTES = original


def test_config_failure_and_exhausted_budget_leave_disks_unknown():
    now = [0]
    def runner(args, timeout):
        if args[3] == '/cluster/resources':
            return '[{"node":"node","type":"lxc","vmid":100}]'
        if args[3].endswith('/disks/list'):
            return '[]'
        now[0] = 31
        raise TimeoutError()
    result = collect_snapshot(runner=runner, hostname=lambda: 'node', clock=lambda: 0, monotonic=lambda: now[0])
    assert 'guest_disks' not in result['resources'][0]
    assert result['errors'] == {}


def test_full_payload_drops_details_before_disk_space(monkeypatch):
    from hwmonitor_mqtt.agents import agent_sender_async as sender
    from hwmonitor_mqtt.collectors.pve import PveCollector
    from hwmonitor_mqtt.clients.pve_snapshot import LocalPveConfig

    class Client:
        config = LocalPveConfig('cluster', 'node')
        observed_at = 100
        def resources(self):
            return [{'node': 'node', 'type': 'qemu', 'vmid': 100, 'maxdisk': 1024,
                     'guest_disks': [{'slot': 'scsi0', 'mount_path': None, 'used_bytes': None, 'total_bytes': 1024}],
                     'guest_disks_at': 100}]

    collector = PveCollector(Client(), wall_clock=lambda: 100)
    before = collector.poll_once()
    monkeypatch.setattr(sender, 'pve_collector', collector)
    full = sender.build_full_payload(now_ts=100)
    size = len(json.dumps(full, separators=(',', ':')).encode())
    monkeypatch.setattr(sender, 'MAX_PAYLOAD_BYTES', size - 1)
    payload = sender.build_full_payload(now_ts=100)
    guest = payload['virtualization']['guests'][0]
    assert 'disks' not in guest and guest['disk_space']['total_bytes'] == 1024
    assert collector.snapshot() == before


def test_round_robin_with_slow_cli():
    now = [0.0]
    resources = [{'node': 'node', 'type': 'qemu', 'vmid': i, 'name': f'vm-{i}',
                  'status': 'running', 'uptime': 100} for i in range(100, 109)]
    queries = []
    ready = []
    failures = {101}

    def runner(args, timeout):
        endpoint = args[3]
        if endpoint == '/cluster/resources':
            return json.dumps(resources)
        if endpoint.endswith('/disks/list'):
            return '[{"devpath":"/dev/sda"}]'
        if endpoint.endswith('/disks/smart'):
            return '{"health":"PASSED"}'
        vmid = int(endpoint.split('/')[-2])
        queries.append(vmid)
        duration = .4 if vmid % 2 == 0 else 1.0
        assert timeout <= 2
        if duration > timeout:
            now[0] += timeout
            raise TimeoutError()
        now[0] += duration
        if vmid in failures:
            raise RuntimeError()
        return '{"scsi0":"local:vm-100-disk-0,size=1G"}'

    previous = None
    for cycle in range(9):
        now[0] = cycle * 35
        previous = collect_snapshot(runner=runner, hostname=lambda: 'node', clock=lambda: int(now[0]),
                                    monotonic=lambda: now[0], previous=previous,
                                    on_ready=lambda value: ready.append(json.loads(json.dumps(value))))
        assert ready[-1]['smart'] == {'/dev/sda': {'health': 'PASSED'}}
        assert len(ready[-1]['resources']) == 9
    assert set(queries) == set(range(100, 109))
    rows = {row['vmid']: row for row in previous['resources']}
    assert 'guest_disks' not in rows[101]
    assert all('guest_disks' not in row for row in ready[-1]['resources'])
    resources[:] = [row for row in resources if row['vmid'] != 100]
    failures.update(range(101, 109))
    now[0] = 1000
    previous = collect_snapshot(runner=runner, hostname=lambda: 'node', clock=lambda: int(now[0]),
                                monotonic=lambda: now[0], previous=previous)
    assert {row['vmid'] for row in previous['resources']} == set(range(101, 109))
    assert all('guest_disks' not in row for row in previous['resources'])


def test_eight_guests_rotate_and_core_snapshot_precedes_queries():
    now = [0.0]
    seen = []
    queried = set()
    def runner(args, timeout):
        endpoint = args[3]
        if endpoint == '/cluster/resources':
            return json.dumps([{'node': 'node', 'type': 'lxc', 'vmid': i, 'status': 'running',
                                'disk': 0, 'maxdisk': 100, 'name': f'ct-{i}', 'uptime': 100} for i in range(100, 108)])
        if endpoint.endswith('/disks/list'):
            return '[]'
        assert seen and seen[-1]['disks'] == []
        queried.add(int(endpoint.split('/')[-2]))
        now[0] += min(.5, timeout)
        return '{"rootfs":"local:vm-100-disk-0,size=1G"}'
    previous = None
    for cycle in range(4):
        now[0] = cycle * 35
        previous = collect_snapshot(runner=runner, hostname=lambda: 'node', clock=lambda: int(now[0]),
                                    monotonic=lambda: now[0], previous=previous,
                                    on_ready=lambda value: seen.append(json.loads(json.dumps(value))))
    assert len(previous['resources']) == 8 and queried == set(range(100, 108))
    assert all(row['guest_disks'][0]['used_bytes'] == 0 for row in previous['resources'] if 'guest_disks' in row)
    assert all('guest_disks' not in row for row in seen[-1]['resources'])


def test_slow_guest_gets_full_timeout_on_later_sample():
    now = [0.0]
    attempts = []
    def runner(args, timeout):
        endpoint = args[3]
        if endpoint == '/cluster/resources':
            return json.dumps([{'node': 'node', 'type': 'qemu', 'vmid': i, 'name': f'vm-{i}',
                                'status': 'running', 'uptime': 100} for i in range(100, 104)])
        if endpoint.endswith('/disks/list'):
            return '[]'
        vmid = int(endpoint.split('/')[-2])
        attempts.append(vmid)
        duration = 1.9 if vmid == 103 else .8
        assert timeout >= duration
        now[0] += duration
        return '{"scsi0":"local:disk,size=1G"}'
    previous = None
    for cycle in range(4):
        now[0] = cycle * 35
        previous = collect_snapshot(runner=runner, hostname=lambda: 'node', clock=lambda: int(now[0]),
                                    monotonic=lambda: now[0], previous=previous)
    assert set(attempts) == set(range(100, 104))
    assert any('guest_disks' in row for row in previous['resources'])


def test_previous_guest_details_are_not_reused():
    old_disk = {'slot': 'mp0', 'mount_path': '/private', 'used_bytes': None, 'total_bytes': 1024}
    old = {'node': 'node', 'type': 'lxc', 'vmid': 100, 'name': 'old', 'status': 'running',
           'uptime': 100, 'guest_disks': [old_disk], 'guest_disks_at': 100}
    for changes in ({'name': 'new'}, {'uptime': 1}, {'uptime': 200}, {'uptime': None}, {'name': None},
                    {'status': 'stopped'}, {'uptime': 0}):
        row = {key: value for key, value in old.items() if not key.startswith('guest_disks')}
        row.update(changes)
        ready = []
        def runner(args, timeout):
            if args[3] == '/cluster/resources':
                return json.dumps([row])
            if args[3].endswith('/disks/list'):
                return '[]'
            raise TimeoutError()
        result = collect_snapshot(runner=runner, hostname=lambda: 'node', clock=lambda: 110,
                                  previous={'node': 'node', 'resources': [old]},
                                  on_ready=lambda data: ready.append(json.loads(json.dumps(data))))
        assert 'guest_disks' not in ready[0]['resources'][0]
        assert 'guest_disks' not in result['resources'][0]


def test_disk_list_failure_keeps_rotation():
    rows = [{'node': 'node', 'type': 'qemu', 'vmid': i, 'name': f'vm-{i}',
             'status': 'running', 'uptime': 200} for i in range(100, 103)]
    old = dict(rows[0], uptime=100, guest_disks_at=100,
               guest_disks=[{'slot': 'scsi0', 'mount_path': None, 'used_bytes': None, 'total_bytes': 100}])
    calls = []
    def runner(args, timeout):
        endpoint = args[3]
        if endpoint == '/cluster/resources':
            return json.dumps(rows)
        if endpoint.endswith('/disks/list'):
            raise TimeoutError()
        calls.append(endpoint)
        raise TimeoutError()
    ready = []
    result = collect_snapshot(runner=runner, hostname=lambda: 'node', clock=lambda: 110,
                              previous={'node': 'node', 'resources': [old], 'guest_disks_cursor': 2},
                              on_ready=lambda data: ready.append(json.loads(json.dumps(data))))
    assert result['disks'] is None and result['errors']['disks'] == 'collection_failed'
    assert 'guest_disks' not in ready[0]['resources'][0]
    assert calls[0].endswith('/102/config')


def test_cloudinit_official_names_are_excluded():
    from hwmonitor_mqtt.collectors.pve import guest_disks
    for volume in ('local:100/vm-100-cloudinit.raw', 'local:vm-100-cloudinit.qcow2',
                   'local:cloudinit', '/path/vm-100-cloudinit.vmdk'):
        assert guest_disks('qemu', {'ide0': volume}, {}) == []
    assert guest_disks('qemu', {'ide0': 'local:100/vm-100-disk-0.raw'}, {})[0]['slot'] == 'ide0'


def test_same_name_replacement_never_receives_previous_disks():
    old = {'node': 'node', 'type': 'lxc', 'vmid': 100, 'name': 'same', 'status': 'running',
           'uptime': 20, 'maxdisk': 8 * 1024**3, 'guest_disks_at': 1000,
           'guest_disks': [{'slot': 'mp0', 'mount_path': '/old-private', 'used_bytes': None,
                            'total_bytes': 8 * 1024**3}]}
    new = {'node': 'node', 'type': 'lxc', 'vmid': 100, 'name': 'same', 'status': 'running',
           'uptime': 25, 'maxdisk': 64 * 1024**3}
    def runner(args, timeout):
        if args[3] == '/cluster/resources':
            return json.dumps([new])
        if args[3].endswith('/disks/list'):
            return '[]'
        raise TimeoutError()
    ready = []
    result = collect_snapshot(runner=runner, hostname=lambda: 'node', clock=lambda: 1035,
                              previous={'node': 'node', 'resources': [old]},
                              on_ready=lambda value: ready.append(json.loads(json.dumps(value))))
    assert result['resources'][0]['maxdisk'] == 64 * 1024**3
    assert 'guest_disks' not in ready[0]['resources'][0]
    assert 'guest_disks' not in result['resources'][0]
