import json
import os
import stat

import pytest

from hwmonitor_mqtt.platforms import pve_snapshot


def test_write_atomically_and_permissions(tmp_path):
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        pve_snapshot._write_snapshot(fd, {'version': 1}, os.getgid())
    finally:
        os.close(fd)
    target = tmp_path / 'snapshot.json'
    assert json.loads(target.read_text()) == {'version': 1}
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert target.stat().st_gid == os.getgid()
    assert list(tmp_path.iterdir()) == [target]


def test_failed_replace_preserves_old_snapshot(tmp_path, monkeypatch):
    target = tmp_path / 'snapshot.json'
    target.write_text('old')
    def fail(*args, **kwargs):
        raise OSError('interrupted')
    monkeypatch.setattr(pve_snapshot.os, 'replace', fail)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(OSError):
            pve_snapshot._write_snapshot(fd, {'version': 1}, os.getgid())
    finally:
        os.close(fd)
    assert target.read_text() == 'old'
    assert list(tmp_path.iterdir()) == [target]


def test_reject_symlink_and_oversize(tmp_path):
    target = tmp_path / 'snapshot.json'
    target.symlink_to('victim')
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(OSError):
            pve_snapshot._write_snapshot(fd, {}, os.getgid())
        target.unlink()
        with pytest.raises(ValueError):
            pve_snapshot._write_snapshot(fd, {'data': 'x' * 1048576}, os.getgid())
        with pytest.raises(ValueError):
            pve_snapshot._write_snapshot(fd, {'data': float('nan')}, os.getgid())
    finally:
        os.close(fd)
    assert list(tmp_path.iterdir()) == []


def test_directory_validation_rejects_nonroot_and_writable(tmp_path):
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(OSError):
            pve_snapshot._validate_directory(fd, final=True)
    finally:
        os.close(fd)


def test_open_directory_rejects_symlink_component(tmp_path, monkeypatch):
    (tmp_path / 'run').symlink_to(tmp_path, target_is_directory=True)
    real_open = os.open

    def redirected_open(path, flags, *args, **kwargs):
        return real_open(tmp_path if path == '/' else path, flags, *args, **kwargs)

    monkeypatch.setattr(pve_snapshot.os, 'open', redirected_open)
    monkeypatch.setattr(pve_snapshot, '_validate_directory', lambda *args, **kwargs: None)
    with pytest.raises(OSError):
        pve_snapshot._open_directory(10)


def test_directory_permission_checks(monkeypatch):
    from types import SimpleNamespace
    for owner, mode, group in [(1, 0o750, 10), (0, 0o770, 10), (0, 0o755, 10), (0, 0o750, 11), (0, 0o750, 0)]:
        monkeypatch.setattr(pve_snapshot.os, 'fstat', lambda fd: SimpleNamespace(
            st_uid=owner, st_gid=group, st_mode=stat.S_IFDIR | mode))
        with pytest.raises(OSError):
            pve_snapshot._validate_directory(42, final=True, gid=10)
    monkeypatch.setattr(pve_snapshot.os, 'fstat', lambda fd: SimpleNamespace(
        st_uid=0, st_gid=10, st_mode=stat.S_IFDIR | 0o750))
    pve_snapshot._validate_directory(42, final=True, gid=10)



def test_open_directory_requires_existing_reader_group(tmp_path, monkeypatch):
    from types import SimpleNamespace
    root = tmp_path / 'run' / 'hwmonitor-mqtt-pve'
    root.mkdir(parents=True, mode=0o750)
    root.parent.chmod(0o755)
    real_open, real_fstat = os.open, os.fstat
    final_inode = root.stat().st_ino
    group = [0]

    def redirected_open(path, flags, *args, **kwargs):
        return real_open(tmp_path if path == '/' else path, flags, *args, **kwargs)

    def trusted_stat(fd):
        info = real_fstat(fd)
        return SimpleNamespace(st_uid=0, st_gid=group[0] if info.st_ino == final_inode else 0,
                               st_mode=info.st_mode)

    monkeypatch.setattr(pve_snapshot.os, 'open', redirected_open)
    monkeypatch.setattr(pve_snapshot.os, 'fstat', trusted_stat)
    monkeypatch.setattr(pve_snapshot.os, 'fchown', lambda *args: pytest.fail('directory must not be changed'))
    with pytest.raises(OSError):
        pve_snapshot._open_directory(10)
    group[0] = 10
    fd = pve_snapshot._open_directory(10)
    os.close(fd)

def test_cli_rejects_non_root(monkeypatch):
    import sys
    monkeypatch.setattr(sys, 'argv', ['pve_snapshot'])
    monkeypatch.setattr(pve_snapshot.os, 'geteuid', lambda: 1000)
    with pytest.raises(SystemExit, match='root required'):
        pve_snapshot.main()


def test_cli_rejects_root_user_with_nonroot_primary_group(monkeypatch):
    import sys
    monkeypatch.setattr(sys, 'argv', ['pve_snapshot'])
    monkeypatch.setattr(pve_snapshot.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(pve_snapshot.os, 'getegid', lambda: 1001)
    monkeypatch.setattr(pve_snapshot.grp, 'getgrnam', lambda name: pytest.fail('must reject before group lookup'))
    with pytest.raises(SystemExit, match='root'):
        pve_snapshot.main()


def test_root_group_cannot_be_used_as_reader_group(monkeypatch):
    monkeypatch.setattr(pve_snapshot.os, 'open', lambda *args, **kwargs: pytest.fail('must reject before opening'))
    with pytest.raises(OSError, match='reader group'):
        pve_snapshot._open_directory(0)


def test_previous_snapshot_requires_trusted_regular_file(tmp_path, monkeypatch):
    from types import SimpleNamespace
    target = tmp_path / 'snapshot.json'
    target.write_text('{"version":1,"node":"node"}')
    target.chmod(0o640)
    real_fstat = os.fstat
    def trusted(fd):
        info = real_fstat(fd)
        return SimpleNamespace(st_uid=0, st_gid=123, st_mode=info.st_mode, st_size=info.st_size)
    monkeypatch.setattr(pve_snapshot.os, 'fstat', trusted)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert pve_snapshot._read_previous(fd, 123) == {'version': 1, 'node': 'node'}
        assert pve_snapshot._read_previous(fd, 124) is None
        target.chmod(0o666)
        assert pve_snapshot._read_previous(fd, 123) is None
        target.unlink()
        target.symlink_to('other')
        assert pve_snapshot._read_previous(fd, 123) is None
    finally:
        os.close(fd)


def test_optional_second_write_failure_and_unchanged_core(monkeypatch, tmp_path, capsys):
    import sys
    from types import SimpleNamespace
    monkeypatch.setattr(sys, 'argv', ['pve_snapshot'])
    monkeypatch.setattr(pve_snapshot.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(pve_snapshot.os, 'getegid', lambda: 0)
    monkeypatch.setattr(pve_snapshot.grp, 'getgrnam', lambda _: SimpleNamespace(gr_gid=123))
    monkeypatch.setattr(pve_snapshot, '_open_directory', lambda _: os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY))
    monkeypatch.setattr(pve_snapshot, '_read_previous', lambda *args: None)
    monkeypatch.setattr(pve_snapshot, '_validate_directory', lambda *args, **kwargs: None)
    writes = []
    def write(fd, snapshot, gid):
        writes.append(json.loads(json.dumps(snapshot)))
        if len(writes) == 2:
            raise OSError('injected failure')
    monkeypatch.setattr(pve_snapshot, '_write_snapshot', write)
    def collect(*, previous, on_ready):
        snapshot = {'version': 1, 'resources': []}
        on_ready(snapshot)
        snapshot['guest_disks_cursor'] = 1
        return snapshot
    monkeypatch.setattr(pve_snapshot, 'collect_snapshot', collect)
    pve_snapshot.main()
    assert len(writes) == 2 and writes[0] == {'version': 1, 'resources': []}
    assert 'optional guest disk snapshot write failed' in capsys.readouterr().err
    writes.clear()
    def unchanged(*, previous, on_ready):
        snapshot = {'version': 1, 'resources': []}
        on_ready(snapshot)
        return snapshot
    monkeypatch.setattr(pve_snapshot, 'collect_snapshot', unchanged)
    pve_snapshot.main()
    assert len(writes) == 1


def test_optional_write_is_not_attempted_for_timestamp_only(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    monkeypatch.setattr(sys, 'argv', ['pve_snapshot'])
    monkeypatch.setattr(pve_snapshot.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(pve_snapshot.os, 'getegid', lambda: 0)
    monkeypatch.setattr(pve_snapshot.grp, 'getgrnam', lambda _: SimpleNamespace(gr_gid=123))
    monkeypatch.setattr(pve_snapshot, '_open_directory', lambda _: os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY))
    monkeypatch.setattr(pve_snapshot, '_read_previous', lambda *args: None)
    writes = []
    monkeypatch.setattr(pve_snapshot, '_write_snapshot', lambda *args: writes.append(True))
    def collect(*, previous, on_ready):
        snapshot = {'resources': [{'guest_disks': [], 'guest_disks_at': 1}], 'guest_disks_cursor': 0}
        on_ready(snapshot)
        snapshot['resources'][0]['guest_disks_at'] = 2
        return snapshot
    monkeypatch.setattr(pve_snapshot, 'collect_snapshot', collect)
    pve_snapshot.main()
    assert len(writes) == 1


def test_initial_write_and_untrusted_second_write_remain_fatal(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    monkeypatch.setattr(sys, 'argv', ['pve_snapshot'])
    monkeypatch.setattr(pve_snapshot.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(pve_snapshot.os, 'getegid', lambda: 0)
    monkeypatch.setattr(pve_snapshot.grp, 'getgrnam', lambda _: SimpleNamespace(gr_gid=123))
    monkeypatch.setattr(pve_snapshot, '_open_directory', lambda _: os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY))
    monkeypatch.setattr(pve_snapshot, '_read_previous', lambda *args: None)
    monkeypatch.setattr(pve_snapshot, '_validate_directory', lambda *args, **kwargs: None)
    def collect(*, previous, on_ready):
        snapshot = {'resources': [], 'guest_disks_cursor': 0}
        on_ready(snapshot)
        snapshot['guest_disks_cursor'] = 1
        return snapshot
    monkeypatch.setattr(pve_snapshot, 'collect_snapshot', collect)
    def fail_first(*args):
        raise OSError('core write failed')
    monkeypatch.setattr(pve_snapshot, '_write_snapshot', fail_first)
    with pytest.raises(OSError, match='core write failed'):
        pve_snapshot.main()
    calls = []
    def untrusted(*args):
        calls.append(1)
        if len(calls) == 2:
            raise pve_snapshot.UntrustedSnapshotError('invalid snapshot target')
    monkeypatch.setattr(pve_snapshot, '_write_snapshot', untrusted)
    with pytest.raises(pve_snapshot.UntrustedSnapshotError):
        pve_snapshot.main()
