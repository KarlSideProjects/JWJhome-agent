"""Switch a recognized PVE sender to Python with service and file recovery."""

import os
from pathlib import Path
import shutil
import shlex
import stat
import subprocess
import sys
import tempfile
import time

from hwmonitor_mqtt.platforms.installers.pve import (
    SERVICE_NAME, SNAPSHOT_SERVICE, SNAPSHOT_TIMER, _unit_escape, _validate_trusted_path,
    _validate_trusted_tree, _validate_executable, install,
)
from scripts.source_sender import (
    DOCKER_SOCKET, SENDER_MODULE, docker_environment, require_containers, require_processes, require_units,
    require_source_commit,
)


def _check_snapshot_path(path):
    for item in reversed((path, *path.parents)):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if info.st_uid != 0 or info.st_mode & 0o022 or (not stat.S_ISDIR(info.st_mode) if item != path else not stat.S_ISREG(info.st_mode)):
            raise RuntimeError('untrusted snapshot path')


def _check_sender(run, pid=0, *, commands=(), compiled=False, disable_legacy_backup_restart=False):
    require_units(run, pve=True)
    require_processes(pid, commands=commands, compiled=compiled)
    if shutil.which('docker') or DOCKER_SOCKET.exists():
        require_containers(run, pve=True, disable_legacy_backup_restart=disable_legacy_backup_restart)


def install_native(root, config):
    def guarded_run(args, **kwargs):
        if Path(args[0]).name == 'systemctl' and args[-1] == SERVICE_NAME and args[1] in ('enable', 'restart'):
            try:
                _check_sender(lambda command: subprocess.run(
                    command, check=False, capture_output=True, text=True))
            except (OSError, RuntimeError) as error:
                print(str(error), file=sys.stderr)
                raise
        return subprocess.run(args, **kwargs)

    return install(root, config, run=guarded_run)


class PveActivation:
    def __init__(self, root, config, *, runtime='/opt/hwmonitor-mqtt-pve',
                 units='/etc/systemd/system', snapshot='/run/hwmonitor-mqtt-pve/snapshot.json',
                 run=subprocess.run, sleep=time.sleep):
        self.root = Path(os.path.abspath(root))
        self.config = Path(config)
        self.runtime = Path(runtime)
        self.units = Path(units)
        self.app = self.runtime / 'app'
        self.venv = self.runtime / 'venv'
        self.source_command = [str(self.venv / 'bin' / 'python'), '-m', SENDER_MODULE]
        self.snapshot = Path(snapshot)
        self.adapter_units = (SNAPSHOT_TIMER, SNAPSHOT_SERVICE)
        self.adapter_states = {}
        self.adapter_stopped = []
        self.adapter_stop_pending = None
        self.snapshot_saved = False
        self.unit = self.units / SERVICE_NAME
        self.dropdir = self.units / (SERVICE_NAME + '.d')
        self.override = self.dropdir / '90-hwmonitor-sender.conf'
        self.run = run
        self.sleep = sleep
        self.started = False
        self.stopped = False
        self.stop_attempted = False
        self.installer_attempted = False
        self.override_removed = False
        self.backup = None
        self.moved = []

    def _run(self, args, **kwargs):
        if args[0] == 'docker':
            kwargs['env'] = docker_environment()
        return self.run(args, check=False, capture_output=True, text=True, **kwargs)

    def _sender_state(self):
        result = self._run(['systemctl', 'show', '--all', '--property=LoadState', '--property=ActiveState',
                            '--property=UnitFileState', '--property=FragmentPath', '--property=DropInPaths',
                            '--property=MainPID', SERVICE_NAME])
        fields = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        dropins = shlex.split(fields.get('DropInPaths', ''))
        allowed = [str(self.override)] if self.override.is_file() else []
        if (result.returncode or dropins != allowed or not fields.get('MainPID', '').isdecimal()):
            raise RuntimeError('cannot determine previous PVE service state')
        pid = int(fields['MainPID'])
        state = (fields.get('LoadState'), fields.get('ActiveState'), fields.get('UnitFileState'))
        if state == ('not-found', 'inactive', '') and not self.unit.exists() and not fields.get('FragmentPath') and not pid:
            return False, False, 0
        if (state[0] != 'loaded' or state[1] not in ('active', 'inactive', 'failed')
                or state[2] not in ('enabled', 'disabled') or not self.unit.is_file()
                or fields.get('FragmentPath') != str(self.unit) or (state[1] == 'active') != (pid > 1)):
            raise RuntimeError('unrecognized PVE service state or identity')
        return state[1] == 'active', state[2] == 'enabled', pid

    def _check_previous(self, pid, *, disable_legacy_backup_restart=False):
        _check_sender(self._run, pid, commands=self.previous_commands, compiled=True,
                      disable_legacy_backup_restart=disable_legacy_backup_restart)

    def _require_source_command(self):
        effective = self._run(['systemctl', 'show', '--property=ExecStart', '--value', SERVICE_NAME])
        command = ' '.join(self.source_command)
        if (effective.returncode or f' path={self.source_command[0]} ;' not in effective.stdout
                or f' argv[]={command} ;' not in effective.stdout):
            raise RuntimeError('PVE sender is not using the expected Python runtime')

    def verify_source(self, commit):
        active, enabled, pid = self._sender_state()
        if not active or not enabled or os.path.lexists(self.override):
            raise RuntimeError('cannot confirm the active and enabled native PVE source sender')
        self._require_source_command()
        _check_sender(self._run, pid, commands=(self.source_command,))
        require_source_commit(pid, commit)
        return pid

    def prepare(self):
        for path in (self.root, self.runtime, self.app, self.venv, self.units, self.unit, self.dropdir, self.override):
            _validate_trusted_path(path)
        for path in (self.app, self.venv):
            _validate_trusted_tree(path)
        for path in (self.runtime, self.app, self.venv, self.units, self.unit, self.dropdir, self.override):
            if path.is_symlink():
                raise RuntimeError('untrusted symlink in PVE installation paths')
        self.existed = self.unit.is_file()
        if self.unit.exists() and not self.existed:
            raise RuntimeError('unrecognized sender service')
        if not self.existed and (self.app.exists() or self.venv.exists()):
            raise RuntimeError('unrecognized existing PVE runtime')
        python = self.venv / 'bin' / 'python'
        binary = self.app / 'sender'
        self.previous_commands = ()
        if self.existed:
            lines = self.unit.read_text().splitlines()
            starts = [line for line in lines if line.startswith('ExecStart=')]
            compiled_start = ['ExecStart=' + _unit_escape(binary)]
            source_start = ['ExecStart=' + _unit_escape(python) + ' -m ' + SENDER_MODULE]
            if ('Description=Hardware Monitor MQTT sender for Proxmox VE' not in lines
                    or 'EnvironmentFile=-' + _unit_escape(self.root / '.env') not in lines
                    or starts not in (compiled_start, source_start)):
                raise RuntimeError('unrecognized sender service')
            self.previous_commands = ([str(binary)] if self.override.is_file() or starts == compiled_start
                                      else self.source_command,)
        legacy = ('[Service]\nExecStart=\nExecStart=' + _unit_escape(self.app / 'sender')
                  + '\nWorkingDirectory=' + _unit_escape(self.app) + '\n')
        if self.override.exists() and (not self.override.is_file() or self.override.read_text() not in (
                legacy, legacy + 'Environment=PYTHONIOENCODING=utf-8\n')):
            raise RuntimeError('unrecognized sender override')
        self.active, self.enabled, pid = self._sender_state()
        self._check_previous(pid, disable_legacy_backup_restart=self.existed)
        for name in self.adapter_units:
            path = self.units / name
            if path.is_symlink() or path.exists() and not path.is_file():
                raise RuntimeError('untrusted snapshot unit')
            if not path.exists():
                self.adapter_states[name] = (False, False, False)
                continue
            active = self._run(['systemctl', 'is-active', '--quiet', name]).returncode
            enabled = self._run(['systemctl', 'is-enabled', name])
            if active not in (0, 3) or enabled.returncode not in (0, 1):
                raise RuntimeError('cannot determine previous snapshot service state')
            # Static units have no enablement link to restore.
            enablement = None if enabled.stdout.strip() in ('static', 'indirect', 'generated') else enabled.returncode == 0
            self.adapter_states[name] = (True, active == 0, enablement)
        _check_snapshot_path(self.snapshot)

    def activate(self):
        active, enabled, pid = self._sender_state()
        if (active, enabled) != (self.active, self.enabled):
            raise RuntimeError('PVE sender changed after preparation')
        self._check_previous(pid)
        self.started = True
        if self.existed:
            self.stop_attempted = True
            if self._run(['systemctl', 'disable', '--now', SERVICE_NAME]).returncode:
                raise RuntimeError('cannot stop previous PVE service')
            if any(self._sender_state()):
                raise RuntimeError('previous PVE service stop is unconfirmed')
            self.stopped = True
        _check_sender(self._run)
        self.runtime.mkdir(mode=0o755, parents=True, exist_ok=True)
        self.backup = Path(tempfile.mkdtemp(prefix='.source-pve-rollback-', dir=self.runtime))
        for name in self.adapter_units:
            existed, active, _ = self.adapter_states[name]
            if active:
                self.adapter_stop_pending = name
                if self._run(['systemctl', 'stop', name]).returncode:
                    raise RuntimeError('cannot stop previous snapshot service')
                self.adapter_stopped.append(name)
                self.adapter_stop_pending = None
        for name in self.adapter_units:
            if self.adapter_states[name][0]:
                shutil.copy2(self.units / name, self.backup / name)
        if self.snapshot.exists():
            saved = self.backup / 'snapshot'
            shutil.copy2(self.snapshot, saved)
            metadata = self.snapshot.stat()
            os.chown(saved, metadata.st_uid, metadata.st_gid)
        self.snapshot_saved = True
        for name, path in (('unit', self.unit), ('override', self.override)):
            if path.exists():
                shutil.copy2(path, self.backup / name)
        for name, path in (('app', self.app), ('venv', self.venv)):
            if path.exists():
                os.replace(path, self.backup / name)
                self.moved.append(name)
        self.override.unlink(missing_ok=True)
        self.override_removed = True
        _check_sender(self._run)
        self.installer_attempted = True
        _validate_trusted_tree(self.root / 'hwmonitor_mqtt')
        _validate_executable(sys.executable)
        env = docker_environment({'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'})
        code = ("import sys; sys.path.insert(0,sys.argv.pop(1)); "
                "from scripts.source_pve import install_native; sys.exit(install_native(*sys.argv[1:]))")
        source = Path(__file__).resolve().parents[1]
        result = self._run([sys.executable, '-I', '-c', code, str(source), str(self.root),
                            str(self.config)], cwd=self.root, env=env)
        if result.returncode:
            descriptor, log = tempfile.mkstemp(prefix='.source-pve-failure-', suffix='.log', dir=self.runtime)
            with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
                output.write((result.stdout or '')[-524288:])
                output.write((result.stderr or '')[-524288:])
            raise RuntimeError(f'PVE sender startup failed (exit {result.returncode}); private log: {log}')
        self._require_source_command()
        previous_pid = None
        for _ in range(3):
            self.sleep(1)
            active, enabled, pid = self._sender_state()
            if not active or not enabled or previous_pid is not None and pid != previous_pid:
                raise RuntimeError('PVE sender did not remain active and stable')
            _check_sender(self._run, pid, commands=(self.source_command,))
            previous_pid = pid

    def recover(self):
        if not self.started:
            return
        if self.adapter_stop_pending:
            raise RuntimeError('previous snapshot service stop is unconfirmed')
        if self.stop_attempted and not self.stopped:
            raise RuntimeError('previous PVE service stop is unconfirmed')
        if self.installer_attempted:
            stopped = self._run(['systemctl', 'stop', SERVICE_NAME]).returncode
            if stopped:
                state = self._run(['systemctl', 'is-active', '--quiet', SERVICE_NAME]).returncode
                if state != 3 and not (state == 4 and not self.existed and not self.unit.exists()):
                    raise RuntimeError('cannot stop new PVE sender for recovery')
            if self.unit.exists():
                disabled = self._run(['systemctl', 'disable', SERVICE_NAME]).returncode
                if disabled and self._run(['systemctl', 'is-enabled', '--quiet', SERVICE_NAME]).returncode not in (1, 4):
                    raise RuntimeError('cannot disable new PVE sender for recovery')
            _check_sender(self._run)
            for name in self.adapter_units:
                path = self.units / name
                if self._run(['systemctl', 'stop', name]).returncode:
                    state = self._run(['systemctl', 'is-active', '--quiet', name]).returncode
                    if state not in (3, 4):
                        raise RuntimeError('cannot stop snapshot service for recovery')
                if not self.adapter_states[name][0] and path.exists():
                    if self._run(['systemctl', 'disable', name]).returncode:
                        state = self._run(['systemctl', 'is-enabled', '--quiet', name]).returncode
                        if state not in (1, 4):
                            raise RuntimeError('cannot disable snapshot unit for recovery')
        if self.backup is not None:
            for name, path in (('app', self.app), ('venv', self.venv)):
                if name not in self.moved and not self.installer_attempted:
                    continue
                if path.is_symlink():
                    raise RuntimeError('untrusted PVE recovery path')
                if path.exists():
                    shutil.rmtree(path)
                if name in self.moved:
                    os.replace(self.backup / name, path)
            for name, path in (('unit', self.unit), ('override', self.override)):
                if name == 'unit' and not self.installer_attempted:
                    continue
                if name == 'override' and not self.override_removed:
                    continue
                if path.is_symlink():
                    raise RuntimeError('untrusted PVE recovery file')
                saved = self.backup / name
                if saved.exists():
                    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                    descriptor, temporary = tempfile.mkstemp(prefix='.source-restore-', dir=path.parent)
                    os.close(descriptor)
                    try:
                        shutil.copy2(saved, temporary)
                        os.replace(temporary, path)
                    finally:
                        Path(temporary).unlink(missing_ok=True)
                else:
                    path.unlink(missing_ok=True)
            if self.installer_attempted:
                for name in self.adapter_units:
                    path = self.units / name
                    if path.is_symlink():
                        raise RuntimeError('untrusted snapshot recovery file')
                    saved = self.backup / name
                    if saved.exists():
                        descriptor, temporary = tempfile.mkstemp(prefix='.source-restore-', dir=path.parent)
                        os.close(descriptor)
                        try:
                            shutil.copy2(saved, temporary)
                            os.replace(temporary, path)
                        finally:
                            Path(temporary).unlink(missing_ok=True)
                    else:
                        path.unlink(missing_ok=True)
                if self.snapshot_saved:
                    _check_snapshot_path(self.snapshot)
                    if self.snapshot.is_symlink():
                        raise RuntimeError('untrusted snapshot recovery file')
                    saved = self.backup / 'snapshot'
                    if saved.exists():
                        if not self.snapshot.parent.is_dir() or self.snapshot.parent.is_symlink():
                            raise RuntimeError('untrusted snapshot recovery directory')
                        descriptor, temporary = tempfile.mkstemp(prefix='.source-restore-', dir=self.snapshot.parent)
                        os.close(descriptor)
                        try:
                            shutil.copy2(saved, temporary)
                            metadata = saved.stat()
                            os.chown(temporary, metadata.st_uid, metadata.st_gid)
                            os.replace(temporary, self.snapshot)
                        finally:
                            Path(temporary).unlink(missing_ok=True)
                    else:
                        self.snapshot.unlink(missing_ok=True)
            if self._run(['systemctl', 'daemon-reload']).returncode:
                raise RuntimeError('cannot reload restored PVE service')
        if self.existed and (self.stopped or self.installer_attempted):
            if self.enabled:
                _check_sender(self._run)
            command = 'enable' if self.enabled else 'disable'
            if self._run(['systemctl', command, SERVICE_NAME]).returncode:
                raise RuntimeError('cannot restore PVE service enablement')
        for name in reversed(self.adapter_units):
            existed, active, enabled = self.adapter_states[name]
            if self.installer_attempted and existed and enabled is not None:
                if self._run(['systemctl', 'enable' if enabled else 'disable', name]).returncode:
                    raise RuntimeError('cannot restore snapshot unit enablement')
            if existed and (self.installer_attempted or name in self.adapter_stopped):
                if self._run(['systemctl', 'start' if active else 'stop', name]).returncode:
                    raise RuntimeError('cannot restore snapshot service state')
        if self.existed and self.active and (self.stopped or self.installer_attempted):
            try:
                _check_sender(self._run)
                if self._run(['systemctl', 'start', SERVICE_NAME]).returncode:
                    raise RuntimeError('cannot restore PVE service state')
                active, _, pid = self._sender_state()
                if not active:
                    raise RuntimeError('previous PVE sender did not restart')
                self._check_previous(pid)
            except BaseException:
                if self._run(['systemctl', 'disable', '--now', SERVICE_NAME]).returncode:
                    raise RuntimeError('cannot stop restored PVE sender')
                raise
        self.finish()

    def finish(self):
        if self.backup is not None:
            shutil.rmtree(self.backup)
            self.backup = None
