from types import SimpleNamespace

from hwmonitor_mqtt.collectors import filesystems as fs


def part(path, device='/dev/sda1', fstype='ext4', opts='rw'):
    return SimpleNamespace(mountpoint=path, device=device, fstype=fstype, opts=opts)


def test_linux_container_requires_explicit_local_host_bind(monkeypatch):
    monkeypatch.setattr(fs.sys, 'platform', 'linux')
    monkeypatch.setattr(fs.os.path, 'exists', lambda path: path == '/.dockerenv')
    monkeypatch.delenv('FILESYSTEM_HOST_ROOT', raising=False)
    monkeypatch.setattr(fs.psutil, 'disk_partitions', lambda **kw: [part('/', 'overlay', 'overlay'), part('/host-root')])
    monkeypatch.setattr(fs.psutil, 'disk_usage', lambda path: SimpleNamespace(total=100, free=25))
    assert fs.collect() is None
    monkeypatch.setenv('FILESYSTEM_HOST_ROOT', '/host-root')
    assert fs.collect() == [{'mount': '/', 'total_bytes': 100, 'free_bytes': 25}]
    monkeypatch.setattr(fs.psutil, 'disk_partitions', lambda **kw: [part('/host-root', 'server:/share', 'nfs')])
    assert fs.collect() is None


def test_windows_only_fixed_drive_letters_and_isolates_failure(monkeypatch):
    monkeypatch.setattr(fs.sys, 'platform', 'win32')
    monkeypatch.setattr(fs.psutil, 'disk_partitions', lambda **kw: [part('C:\\', opts='rw,fixed'), part('D:\\', opts='rw,remote'), part('E:\\', opts='rw,fixed'), part('C:\\Users\\secret', opts='fixed')])
    def usage(path):
        if path == 'E:\\':
            raise OSError('private detail')
        return SimpleNamespace(total=100, free=25)
    monkeypatch.setattr(fs.psutil, 'disk_usage', usage)
    assert fs.collect() == [{'mount': 'C:\\', 'total_bytes': 100, 'free_bytes': 25}]


def test_native_isolated_mount_namespace_uses_same_host_root(monkeypatch):
    import io
    import builtins
    monkeypatch.setattr(fs.sys, 'platform', 'linux')
    monkeypatch.setattr(fs.os.path, 'exists', lambda path: False)
    monkeypatch.delenv('container', raising=False)
    monkeypatch.setattr(fs.psutil, 'disk_partitions', lambda **kw: [part('/')])
    monkeypatch.setattr(fs.psutil, 'disk_usage', lambda path: SimpleNamespace(total=100, free=25))
    host = '42 1 8:1 / / rw - ext4 /dev/sda1 rw\n'
    isolated = '99 2 8:1 / / rw - ext4 /dev/sda1 rw\n'
    monkeypatch.setattr(builtins, 'open', lambda path, **kw: io.StringIO(host if '/1/' in path else isolated))
    assert fs.collect() == [{'mount': '/', 'total_bytes': 100, 'free_bytes': 25}]
    isolated = '99 2 0:42 / / rw - overlay overlay rw\n'
    assert fs.collect() is None
