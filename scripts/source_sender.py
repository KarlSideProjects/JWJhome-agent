"""Identify competing sender launchers and processes on the installation host."""

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


PVE_UNIT = 'hwmonitor-mqtt-pve.service'
SENDER_MODULE = 'hwmonitor_mqtt.agents.agent_sender_async'
SOURCE_STAMP = Path('hwmonitor_mqtt/.source-commit')
LEGACY_DOCKER_SCRIPT = '/app/agent.py'
PROC = Path('/proc')
DOCKER_SOCKET = Path('/var/run/docker.sock')
SYSTEMD_RUNTIME = Path('/run/systemd/system')
SYSTEMD_CONFIGURATION = Path('/etc/systemd/system')
CRON_CONFIGURATION = (Path('/etc/crontab'), *map(Path, (
    '/etc/cron.d', '/etc/cron.hourly', '/etc/cron.daily', '/etc/cron.weekly', '/etc/cron.monthly')))
CRON_SPOOL = Path('/var/spool/cron/crontabs')
MODULE_ARG = re.compile(r'(?:-[a-zA-Z]*m)?' + re.escape(SENDER_MODULE))
SENDER_COMMAND = re.compile(
    rf'(?<![\w.-])(?:{MODULE_ARG.pattern}|agent_sender(?:_async)?\.py|sys-agent(?:-esp)?)(?![\w.-])'
    rf'|(?<![\w./-]){re.escape(LEGACY_DOCKER_SCRIPT)}(?![\w./-])'
    r'|/(?:hwmonitor-mqtt(?:-pve(?:/app)?)?|app)/sender\b', re.I)

SENDER_NAME = re.compile(r'hwmonitor[-_.]?mqtt|jwjhome[-_.]?agent|sys[-_.]?agent|agent[-_.]?sender', re.I)


def read_commit(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as source:
            info = os.fstat(source.fileno())
            if stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022:
                if match := re.fullmatch(rb'([0-9a-f]{40})\n?', source.read(42)):
                    return match[1].decode('ascii')
    except OSError:
        pass
    raise RuntimeError('source commit is missing, unreadable, or unrecognized')


def require_source_commit(pid, commit):
    if read_commit(PROC / str(pid) / 'cwd' / SOURCE_STAMP) != commit:
        raise RuntimeError('running sender source commit does not match the expected source')


def print_acceptance(commit, pid):
    print(f'Source commit: {commit}')
    print(f'Sender instances: 1 (PID {pid})')
    print('Legacy startup: no conflicts found')
    print('MQTT: not verified')


def doctor(root):
    from hwmonitor_mqtt.platforms.detect import detect_target

    def run(args, **kwargs):
        return subprocess.run(args, timeout=15, **kwargs)

    marker = root / '.hwmonitor-mqtt-bootstrap'
    try:
        target = detect_target()
        if target.system == 'linux' and target.distribution in ('debian', 'ubuntu', 'raspbian'):
            from scripts.source_docker import DockerActivation
            activation = DockerActivation(root, run=run)
        elif target.system == 'pve':
            from scripts.source_pve import PveActivation
            activation = PveActivation(root, '/etc/hwmonitor-mqtt/pve.env', run=run)
        else:
            raise RuntimeError('unsupported or unrecognized host')
        commit = read_commit(marker)
        pid = activation.verify_source(commit)
        if read_commit(marker) != commit:
            raise RuntimeError('installed source commit changed during inspection')
    except (RuntimeError, KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        print('Source commit: not verified')
        print('Sender instances / legacy startup: not verified')
        print('MQTT: not verified')
        if isinstance(error, RuntimeError):
            print(f'Sender verification failed: {error}', file=sys.stderr)
        else:
            print('Sender verification failed: cannot read local sender state', file=sys.stderr)
        return 1
    print_acceptance(commit, pid)
    return 0


def docker_environment(env=None):
    local = os.environ.copy() if env is None else env.copy()
    local.pop('DOCKER_CONTEXT', None)
    local['DOCKER_HOST'] = f'unix://{DOCKER_SOCKET}'
    return local


def sender_processes(proc=PROC):
    namespace = (proc / 'self' / 'ns' / 'pid').readlink()
    senders = {}
    for entry in proc.iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            argv = (entry / 'cmdline').read_bytes().rstrip(b'\0').decode(errors='replace').split('\0')
            command = Path(argv[0]).name
            if (command == 'sender' or SENDER_NAME.search(command)
                    or re.fullmatch(r'python(?:[0-9.]+)?', command) and LEGACY_DOCKER_SCRIPT in argv[1:]
                    or any(MODULE_ARG.fullmatch(arg) or Path(arg).name in ('agent_sender.py', 'agent_sender_async.py')
                           for arg in argv[1:])):
                # A PVE guest has its own PID namespace. Docker is also checked through its local daemon.
                if (entry / 'ns' / 'pid').readlink() == namespace:
                    senders[int(entry.name)] = argv
        except (FileNotFoundError, ProcessLookupError):
            continue
    return senders


def require_processes(pid=0, *, commands=(), compiled=False):
    processes = sender_processes()
    actual = processes.pop(pid, None)
    if pid and (actual is None or commands and actual not in commands):
        raise RuntimeError(f'cannot confirm sender process {pid}')
    if compiled and actual and Path(actual[0]).name == 'sender':
        # Nuitka onefile keeps its launcher as the parent of the actual sender.
        children = []
        for found, argv in processes.items():
            if Path(argv[0]).name != 'sender':
                continue
            try:
                status = (PROC / str(found) / 'status').read_text()
            except (FileNotFoundError, ProcessLookupError):
                continue
            if re.search(rf'^PPid:\s+{pid}$', status, re.MULTILINE):
                children.append(found)
        if len(children) == 1:
            del processes[children[0]]
    if processes:
        raise RuntimeError(f'other sender processes still present: {sorted(processes)}')


def require_launchers():
    allowed = {SYSTEMD_CONFIGURATION / PVE_UNIT,
               SYSTEMD_CONFIGURATION / f'{PVE_UNIT}.d/90-hwmonitor-sender.conf'}
    candidates = list(SYSTEMD_CONFIGURATION.rglob('*.service')) + list(SYSTEMD_CONFIGURATION.rglob('*.conf'))
    cron = CRON_CONFIGURATION + ((CRON_SPOOL,) if os.geteuid() == 0 else ())
    for path in cron:
        candidates.extend(path.iterdir() if path.is_dir() else (path,))
    for path in candidates:
        if not path.is_file() or path.resolve() in allowed:
            continue
        try:
            with path.open(errors='replace') as config:
                for line in config:
                    if not line.lstrip().startswith(('#', ';')) and SENDER_COMMAND.search(line):
                        raise RuntimeError(f'conflicting sender startup configuration: {path}')
        except FileNotFoundError:
            continue


def require_units(run, *, pve=False):
    require_launchers()
    if not pve and not SYSTEMD_RUNTIME.is_dir():
        return
    allowed = {'hwmonitor-mqtt-pve-snapshot.service', 'hwmonitor-mqtt-pve-snapshot.timer'}
    if pve:
        allowed.add(PVE_UNIT)
    else:
        status = run(['systemctl', 'show', '--all', '--property=LoadState', '--property=ActiveState',
                      '--property=UnitFileState', PVE_UNIT])
        fields = dict(line.split('=', 1) for line in status.stdout.splitlines() if '=' in line)
        state = tuple(fields.get(key) for key in ('LoadState', 'ActiveState', 'UnitFileState'))
        if status.returncode or state not in (('not-found', 'inactive', ''), ('loaded', 'inactive', 'disabled')):
            raise RuntimeError('native PVE sender is active, enabled, or cannot be checked')
        allowed.add(PVE_UNIT)
    for operation in ('list-unit-files', 'list-units'):
        args = ['systemctl', operation, '--type=service,timer', '--no-legend', '--no-pager']
        if operation == 'list-units':
            args += ['--all', '--plain']
        result = run(args)
        if result.returncode:
            raise RuntimeError('cannot check systemd sender conflicts')
        for line in result.stdout.splitlines():
            fields = line.split()
            if fields and fields[0] not in allowed and SENDER_NAME.search(fields[0]):
                raise RuntimeError(f'conflicting sender unit: {fields[0]}')


def _stopped_migration_backup(run, container_id, name):
    conflict = f'conflicting sender container: {name}'
    mismatch = 'backup identity or exit state does not match'
    if not re.fullmatch(r'[0-9a-f]{64}', container_id):
        raise RuntimeError(f'{conflict} ({mismatch})')
    try:
        result = run(['docker', 'inspect', container_id, '--type=container', '--format',
                      '{"Id":{{json .Id}},"Name":{{json .Name}},"State":{{json .State}},'
                      '"RestartPolicy":{{json .HostConfig.RestartPolicy.Name}},'
                      '"Service":{{json (index .Config.Labels "com.docker.compose.service")}},'
                      '"Path":{{json .Path}},"Args":{{json .Args}}}'])
    except OSError:
        raise RuntimeError(f'{conflict} (cannot inspect backup)') from None
    if result.returncode:
        raise RuntimeError(f'{conflict} (cannot inspect backup)')
    try:
        backup = json.loads(result.stdout)
        identity = backup['Id'], backup['Name']
        state = backup['State']
        status, running, pid = state['Status'], state['Running'], state['Pid']
    except (KeyError, TypeError, ValueError):
        raise RuntimeError(f'{conflict} (invalid backup inspect data)') from None
    if (identity != (container_id, '/' + name) or status != 'exited' or running is not False
            or type(pid) is not int or pid != 0):
        raise RuntimeError(f'{conflict} ({mismatch})')
    return backup


def require_containers(run, allowed_id=None, *, pve=False, disable_legacy_backup_restart=False):
    result = run(['docker', 'ps', '--all', '--no-trunc', '--format', '{{json .}}'])
    if result.returncode:
        raise RuntimeError('cannot check Docker sender conflicts')
    legacy_backup = None
    for line in result.stdout.splitlines():
        try:
            row = json.loads(line)
            container_id, name, image, command, labels = (
                row[key] for key in ('ID', 'Names', 'Image', 'Command', 'Labels'))
            if not all(isinstance(field, str) for field in (container_id, name, image, command, labels)):
                raise ValueError
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError('invalid Docker sender inventory') from error
        if pve and name == 'sys-agent-before-native':
            conflict = f'conflicting sender container: {name}'
            backup = _stopped_migration_backup(run, container_id, name)
            policy = backup.get('RestartPolicy')
            if policy == 'no':
                continue
            if policy != 'unless-stopped':
                raise RuntimeError(f'{conflict} (unsupported backup restart policy)')
            if not disable_legacy_backup_restart:
                raise RuntimeError(f'{conflict} (only an existing PVE upgrade can disable backup restart)')
            if backup.get('Service') != 'sys_agent':
                raise RuntimeError(f'{conflict} (backup service label does not match)')
            if (backup.get('Path'), backup.get('Args')) not in (
                    ('python', ['-m', SENDER_MODULE]), ('python', [LEGACY_DOCKER_SCRIPT]), ('/app/sender', [])):
                raise RuntimeError(f'{conflict} (backup command does not match)')
            legacy_backup = container_id, name, backup
            continue
        if container_id != allowed_id and (
                SENDER_NAME.search(' '.join((name, image, command)))
                or SENDER_COMMAND.search(command)
                or 'com.docker.compose.service=sys_agent' in labels):
            raise RuntimeError(f'conflicting sender container: {name}')
    if legacy_backup is not None:
        container_id, name, backup = legacy_backup
        result = run(['docker', 'update', '--restart=no', container_id])
        if result.returncode:
            raise RuntimeError(f'conflicting sender container: {name} (cannot disable Docker restart policy)')
        updated = _stopped_migration_backup(run, container_id, name)
        if (updated.get('RestartPolicy') != 'no'
                or any(updated.get(key) != backup[key] for key in ('Service', 'Path', 'Args'))):
            raise RuntimeError(f'conflicting sender container: {name} (cannot verify stopped backup with restart disabled)')
