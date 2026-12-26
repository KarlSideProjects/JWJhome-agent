import json
from pathlib import Path
import subprocess

import pytest

from scripts import source_pve, source_sender
from scripts.source_pve import PveActivation


PVE = source_sender.PVE_UNIT


@pytest.fixture(autouse=True)
def trusted_fixture_paths(monkeypatch, tmp_path):
    monkeypatch.setattr("scripts.source_pve._validate_trusted_path", lambda path: None)
    monkeypatch.setattr("scripts.source_pve._validate_trusted_tree", lambda path: None)
    monkeypatch.setattr("scripts.source_pve._validate_executable", lambda path: None)
    monkeypatch.setattr(source_pve, 'require_processes', lambda *args, **kwargs: None)
    monkeypatch.setattr(source_sender, 'SYSTEMD_CONFIGURATION', tmp_path / 'systemd-config')
    monkeypatch.setattr(source_sender, 'CRON_CONFIGURATION', ())
    monkeypatch.setattr(source_sender, 'CRON_SPOOL', tmp_path / 'no-spool')


@pytest.fixture
def existing_install(tmp_path):
    root, runtime, units = tmp_path / 'root', tmp_path / 'runtime', tmp_path / 'systemd'
    root.mkdir()
    (root / '.env').write_text('private settings')
    (runtime / 'app').mkdir(parents=True)
    (runtime / 'app' / 'sender').write_text('old binary')
    (runtime / 'venv').mkdir()
    (runtime / 'venv' / 'old').write_text('old runtime')
    units.mkdir()
    unit = units / 'hwmonitor-mqtt-pve.service'
    unit.write_text('Description=Hardware Monitor MQTT sender for Proxmox VE\n'
                    f'EnvironmentFile=-{root}/.env\nExecStart={runtime}/app/sender\n')
    override = units / 'hwmonitor-mqtt-pve.service.d' / '90-hwmonitor-sender.conf'
    override.parent.mkdir()
    override.write_text('[Service]\nExecStart=\nExecStart=' + str(runtime / 'app' / 'sender') +
                        '\nWorkingDirectory=' + str(runtime / 'app') + '\nEnvironment=PYTHONIOENCODING=utf-8\n')
    return root, runtime, units, unit, override


def fake_systemd(runtime, units, calls, *, install_fails=False):
    unit = units / PVE
    override = units / (PVE + '.d') / '90-hwmonitor-sender.conf'
    active = enabled = unit.is_file()

    def run(args, **kwargs):
        nonlocal active, enabled
        calls.append(args)
        if args[:2] in (['systemctl', 'is-active'], ['systemctl', 'is-enabled']):
            return subprocess.CompletedProcess(args, 0 if (units / args[-1]).is_file() else 4, '', '')
        if args[:2] == ['systemctl', 'show'] and args[-1] == PVE:
            if '--property=ExecStart' in args:
                python = runtime / 'venv' / 'bin' / 'python'
                text = '{ path=' + str(python) + ' ; argv[]=' + str(python) + ' -m ' + source_sender.SENDER_MODULE + ' ; }\n'
            elif unit.is_file():
                text = ('LoadState=loaded\n'
                        f'ActiveState={"active" if active else "inactive"}\n'
                        f'UnitFileState={"enabled" if enabled else "disabled"}\n'
                        f'FragmentPath={unit}\nDropInPaths={str(override) if override.is_file() else ""}\n'
                        f'MainPID={42 if active else 0}\n')
            else:
                text = 'LoadState=not-found\nActiveState=inactive\nUnitFileState=\nMainPID=0\n'
            return subprocess.CompletedProcess(args, 0, text, '')
        if args[0] == 'systemctl' and args[-1] == PVE:
            if args[1] in ('enable', 'disable'):
                enabled = args[1] == 'enable'
            if args[1] == 'stop' or args[1] == 'disable' and '--now' in args:
                active = False
            if args[1] in ('start', 'restart'):
                active = True
        if '-c' in args and any('install_native' in arg for arg in args):
            (runtime / 'app' / 'hwmonitor_mqtt').mkdir(parents=True)
            (runtime / 'app' / 'hwmonitor_mqtt' / 'sender.py').write_text('new source')
            (runtime / 'venv').mkdir()
            (units / PVE).write_text('new source unit')
            active = enabled = not install_fails
            return subprocess.CompletedProcess(args, 1 if install_fails else 0, '', '')
        return subprocess.CompletedProcess(args, 0, '', '')
    return run


def test_compiled_install_migrates_to_python_and_clears_known_override(existing_install):
    root, runtime, units, unit, override = existing_install
    calls = []
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units,
                               run=fake_systemd(runtime, units, calls), sleep=lambda _: None)
    activation.prepare()
    activation.activate()
    activation.finish()
    assert not override.exists()
    assert (runtime / 'app' / 'hwmonitor_mqtt' / 'sender.py').read_text() == 'new source'
    assert (root / '.env').read_text() == 'private settings'
    assert ['systemctl', 'disable', '--now', PVE] in calls


@pytest.mark.parametrize('policy', ['no', 'unless-stopped'])
def test_pve_source_verification_only_reads_legacy_container_state(existing_install, monkeypatch, policy):
    root, runtime, units, _, override = existing_install
    override.unlink()
    calls = []
    systemd = fake_systemd(runtime, units, calls)
    monkeypatch.setattr(source_pve.shutil, 'which', lambda name: '/usr/bin/docker')
    expected = 'c' * 40
    commits = []
    monkeypatch.setattr(source_pve, 'require_source_commit', lambda pid, commit: commits.append((pid, commit)))
    identifier = 'b' * 64
    old = 'sys-agent-before-native'

    def run(args, **kwargs):
        if args[0] == 'systemctl':
            return systemd(args, **kwargs)
        calls.append(args)
        if args[:2] == ['docker', 'ps']:
            payload = {'ID': identifier, 'Names': old, 'Image': 'hwmonitor-mqtt', 'Command': '/app/sender',
                       'Labels': 'com.docker.compose.service=sys_agent'}
        else:
            assert args[:3] == ['docker', 'inspect', identifier]
            payload = {'Id': identifier, 'Name': f'/{old}', 'RestartPolicy': policy,
                       'State': {'Status': 'exited', 'Running': False, 'Pid': 0}}
        return subprocess.CompletedProcess(args, 0, json.dumps(payload), '')

    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units, run=run)
    if policy == 'no':
        assert activation.verify_source(expected) == 42
        assert commits == [(42, expected)]
    else:
        with pytest.raises(RuntimeError, match='conflicting sender container'):
            activation.verify_source(expected)
    assert {command[1] for command in calls} <= {'show', 'list-unit-files', 'list-units', 'ps', 'inspect'}


def test_failed_migration_restores_previous_service_and_files(existing_install):
    root, runtime, units, unit, override = existing_install
    old_unit, old_override = unit.read_text(), override.read_text()
    calls = []
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units,
                               run=fake_systemd(runtime, units, calls, install_fails=True), sleep=lambda _: None)
    activation.prepare()
    with pytest.raises(RuntimeError, match='startup'):
        activation.activate()
    activation.recover()
    assert (runtime / 'app' / 'sender').read_text() == 'old binary'
    assert (runtime / 'venv' / 'old').read_text() == 'old runtime'
    assert unit.read_text() == old_unit
    assert override.read_text() == old_override
    assert (root / '.env').read_text() == 'private settings'
    assert ['systemctl', 'start', PVE] in calls


def test_unknown_override_is_never_replaced(existing_install):
    root, runtime, units, unit, override = existing_install
    override.write_text('[Service]\nUser=custom\n')
    calls = []
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units,
                               run=fake_systemd(runtime, units, calls), sleep=lambda _: None)
    with pytest.raises(RuntimeError, match='unrecognized'):
        activation.prepare()
    assert override.read_text() == '[Service]\nUser=custom\n'
    assert not any(args[:2] == ['systemctl', 'stop'] for args in calls)


def test_interrupted_backup_keeps_runtime_that_was_not_moved(existing_install, monkeypatch):
    from scripts import source_pve
    root, runtime, units, unit, override = existing_install
    original_replace = source_pve.os.replace
    def replace(old, new):
        if Path(old) == runtime / 'venv':
            raise OSError('simulated backup failure')
        original_replace(old, new)
    monkeypatch.setattr(source_pve.os, 'replace', replace)
    calls = []
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units,
                               run=fake_systemd(runtime, units, calls), sleep=lambda _: None)
    activation.prepare()
    with pytest.raises(OSError, match='backup failure'):
        activation.activate()
    activation.recover()
    assert (runtime / 'app' / 'sender').read_text() == 'old binary'
    assert (runtime / 'venv' / 'old').read_text() == 'old runtime'


def test_failed_metadata_backup_does_not_delete_existing_override(existing_install, monkeypatch):
    from scripts import source_pve
    root, runtime, units, unit, override = existing_install
    original_copy = source_pve.shutil.copy2
    old_override = override.read_text()
    def copy(old, new, *args, **kwargs):
        if Path(old) == override:
            raise OSError('simulated metadata failure')
        return original_copy(old, new, *args, **kwargs)
    monkeypatch.setattr(source_pve.shutil, 'copy2', copy)
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units,
                               run=fake_systemd(runtime, units, []), sleep=lambda _: None)
    activation.prepare()
    with pytest.raises(OSError, match='metadata failure'):
        activation.activate()
    activation.recover()
    assert override.read_text() == old_override
    assert (runtime / 'app' / 'sender').read_text() == 'old binary'


def test_refuses_existing_runtime_without_recognized_service(existing_install):
    root, runtime, units, unit, override = existing_install
    unit.unlink()
    override.unlink()
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units,
                               run=fake_systemd(runtime, units, []), sleep=lambda _: None)
    with pytest.raises(RuntimeError, match='unrecognized'):
        activation.prepare()
    assert (runtime / 'app' / 'sender').read_text() == 'old binary'


def test_unconfirmed_previous_stop_does_not_claim_recovery(existing_install):
    root, runtime, units, unit, override = existing_install
    base = fake_systemd(runtime, units, [])
    def run(args, **kwargs):
        if args[:3] == ['systemctl', 'disable', '--now']:
            return subprocess.CompletedProcess(args, 1, '', 'unknown stop result')
        return base(args, **kwargs)
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units,
                               run=run, sleep=lambda _: None)
    activation.prepare()
    with pytest.raises(RuntimeError, match='cannot stop'):
        activation.activate()
    with pytest.raises(RuntimeError, match='unconfirmed'):
        activation.recover()
    assert (runtime / 'app' / 'sender').read_text() == 'old binary'


def test_first_install_failure_before_unit_creation_is_recoverable(tmp_path):
    root, runtime, units = tmp_path / 'root', tmp_path / 'runtime', tmp_path / 'units'
    root.mkdir()
    units.mkdir()
    calls = []
    base = fake_systemd(runtime, units, calls)
    def run(args, **kwargs):
        if args[:2] == ['systemctl', 'show']:
            return base(args, **kwargs)
        calls.append(args)
        if args[:2] in (['systemctl', 'is-active'], ['systemctl', 'is-enabled']):
            return subprocess.CompletedProcess(args, 4, '', '')
        if args[:2] in (['systemctl', 'stop'], ['systemctl', 'disable']):
            return subprocess.CompletedProcess(args, 5, '', 'unit not found')
        if '-c' in args and any('install_native' in arg for arg in args):
            (runtime / 'app').mkdir(parents=True)
            (runtime / 'venv').mkdir()
            return subprocess.CompletedProcess(args, 1, '', 'venv setup failed')
        return subprocess.CompletedProcess(args, 0, '', '')
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units, run=run, sleep=lambda _: None)
    activation.prepare()
    with pytest.raises(RuntimeError, match='startup') as failure:
        activation.activate()
    activation.recover()
    assert not (runtime / 'app').exists()
    assert not (runtime / 'venv').exists()
    assert not list(runtime.glob('.source-pve-rollback-*'))
    logs = list(runtime.glob('.source-pve-failure-*.log'))
    assert len(logs) == 1
    assert logs[0].stat().st_mode & 0o777 == 0o600
    assert 'venv setup failed' in logs[0].read_text()
    assert str(logs[0]) in str(failure.value)
    PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units, run=run).prepare()


def test_first_install_failure_after_unit_creation_disables_before_removal(tmp_path):
    root, runtime, units = tmp_path / 'root', tmp_path / 'runtime', tmp_path / 'units'
    root.mkdir()
    units.mkdir()
    unit = units / 'hwmonitor-mqtt-pve.service'
    calls = []
    base = fake_systemd(runtime, units, calls)
    def run(args, **kwargs):
        if args[:2] == ['systemctl', 'show']:
            return base(args, **kwargs)
        calls.append(args)
        if args[:2] in (['systemctl', 'is-active'], ['systemctl', 'is-enabled']):
            return subprocess.CompletedProcess(args, 4, '', '')
        if args[:2] in (['systemctl', 'stop'], ['systemctl', 'disable']):
            return subprocess.CompletedProcess(args, 0 if unit.exists() else 5, '', '')
        if '-c' in args and any('install_native' in arg for arg in args):
            (runtime / 'app').mkdir(parents=True)
            (runtime / 'venv').mkdir()
            unit.write_text('new unit')
            return subprocess.CompletedProcess(args, 1, '', 'startup failed')
        return subprocess.CompletedProcess(args, 0, '', '')
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units, run=run, sleep=lambda _: None)
    activation.prepare()
    with pytest.raises(RuntimeError, match='startup'):
        activation.activate()
    activation.recover()
    assert not unit.exists()
    assert sum(args[:2] == ['systemctl', 'disable'] for args in calls) == 1
    assert ['systemctl', 'stop', 'hwmonitor-mqtt-pve.service'] in calls


def test_adapter_units_and_snapshot_restored_on_install_failure(existing_install, tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.source_pve._check_snapshot_path", lambda path: None)
    from hwmonitor_mqtt.platforms.installers.pve import SNAPSHOT_SERVICE, SNAPSHOT_TIMER

    root, runtime, units, unit, override = existing_install
    snapshot = tmp_path / 'run' / 'snapshot.json'
    snapshot.parent.mkdir()
    snapshot.write_text('old snapshot')
    for name in (SNAPSHOT_SERVICE, SNAPSHOT_TIMER):
        (units / name).write_text('old ' + name)
    calls = []
    base = fake_systemd(runtime, units, calls, install_fails=True)
    def run(args, **kwargs):
        if '-c' in args and any('install_native' in arg for arg in args):
            for name in (SNAPSHOT_SERVICE, SNAPSHOT_TIMER):
                (units / name).write_text('new')
            snapshot.write_text('new snapshot')
        if args[:2] == ['systemctl', 'is-enabled'] and args[-1] == SNAPSHOT_SERVICE:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, 'static\n', '')
        return base(args, **kwargs)
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units,
                               snapshot=snapshot, run=run, sleep=lambda _: None)
    activation.prepare()
    with pytest.raises(RuntimeError, match='startup'):
        activation.activate()
    activation.recover()
    assert snapshot.read_text() == 'old snapshot'
    for name in (SNAPSHOT_SERVICE, SNAPSHOT_TIMER):
        assert (units / name).read_text() == 'old ' + name
        assert ['systemctl', 'start', name] in calls
    assert ['systemctl', 'enable', SNAPSHOT_TIMER] in calls
    assert ['systemctl', 'enable', SNAPSHOT_SERVICE] not in calls
    assert calls.index(['systemctl', 'stop', SNAPSHOT_TIMER]) < calls.index(['systemctl', 'stop', SNAPSHOT_SERVICE])
    assert calls.index(['systemctl', 'start', SNAPSHOT_TIMER]) < calls.index(['systemctl', 'start', PVE])


def test_new_adapter_removed_on_install_failure(existing_install, tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.source_pve._check_snapshot_path", lambda path: None)
    from hwmonitor_mqtt.platforms.installers.pve import SNAPSHOT_SERVICE, SNAPSHOT_TIMER

    root, runtime, units, _, _ = existing_install
    snapshot = tmp_path / 'run' / 'snapshot.json'
    snapshot.parent.mkdir()
    calls = []
    base = fake_systemd(runtime, units, calls, install_fails=True)
    def run(args, **kwargs):
        if '-c' in args and any('install_native' in arg for arg in args):
            for name in (SNAPSHOT_SERVICE, SNAPSHOT_TIMER):
                (units / name).write_text('new')
            snapshot.write_text('new snapshot')
        return base(args, **kwargs)
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units,
                               snapshot=snapshot, run=run, sleep=lambda _: None)
    activation.prepare()
    with pytest.raises(RuntimeError, match='startup'):
        activation.activate()
    activation.recover()
    assert not snapshot.exists()
    for name in (SNAPSHOT_SERVICE, SNAPSHOT_TIMER):
        assert not (units / name).exists()
        assert ['systemctl', 'disable', name] in calls


def test_installer_python_uses_isolated_environment(existing_install, monkeypatch):
    root, runtime, units, _, _ = existing_install
    calls = []
    real_run = fake_systemd(runtime, units, calls)
    seen = []
    def run(args, **kwargs):
        if '-c' in args:
            seen.append((args, kwargs['env']))
        return real_run(args, **kwargs)
    monkeypatch.setenv('PYTHONPATH', '/attacker')
    monkeypatch.setenv('PYTHONHOME', '/attacker')
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units, run=run, sleep=lambda _: None)
    activation.prepare()
    activation.activate()
    activation.finish()
    assert seen[0][0][1] == '-I'
    assert 'PYTHONPATH' not in seen[0][1]
    assert 'PYTHONHOME' not in seen[0][1]


def test_residual_pve_sender_blocks_activation_and_recovery(existing_install, monkeypatch):
    root, runtime, units, _, _ = existing_install
    calls = []

    def processes(pid=0, **kwargs):
        if not pid and ['systemctl', 'disable', '--now', PVE] in calls:
            raise RuntimeError('other sender processes still present: [99]')

    monkeypatch.setattr(source_pve, 'require_processes', processes)
    activation = PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units,
                               run=fake_systemd(runtime, units, calls), sleep=lambda _: None)
    activation.prepare()
    with pytest.raises(RuntimeError, match='other sender processes'):
        activation.activate()
    with pytest.raises(RuntimeError, match='other sender processes'):
        activation.recover()
    assert not any('install_native' in ' '.join(call) or call[:2] == ['systemctl', 'enable'] for call in calls)


def test_pve_guard_rechecks_immediately_before_service_start(monkeypatch):
    calls = []

    def install(root, config, *, run):
        return run(['/usr/bin/systemctl', 'restart', PVE])

    def check(_):
        raise RuntimeError('conflicting sender')

    monkeypatch.setattr(source_pve, 'install', install)
    monkeypatch.setattr(source_pve, '_check_sender', check)
    monkeypatch.setattr(source_pve.subprocess, 'run', lambda args, **kwargs: calls.append(args))
    with pytest.raises(RuntimeError, match='conflicting sender'):
        source_pve.install_native('/root', '/config')
    assert not calls


@pytest.mark.parametrize('state,policy,allowed', [
    ('exited', 'no', True), ('exited', 'unless-stopped', False), ('running', 'no', False),
])
def test_pve_only_allows_disabled_migration_backup(state, policy, allowed):
    def run(args):
        if args[:2] == ['docker', 'ps']:
            row = {'ID': 'a' * 64, 'Names': 'sys-agent-before-native', 'Image': 'old',
                   'Command': '/app/sender', 'Labels': ''}
            return subprocess.CompletedProcess(args, 0, json.dumps(row), '')
        data = {'Status': state, 'Running': state == 'running', 'Pid': 123 if state == 'running' else 0}
        backup = {'Id': 'a' * 64, 'Name': '/sys-agent-before-native', 'State': data, 'RestartPolicy': policy}
        return subprocess.CompletedProcess(args, 0, json.dumps(backup), '')

    if allowed:
        source_sender.require_containers(run, pve=True)
    else:
        with pytest.raises(RuntimeError, match='sys-agent-before-native'):
            source_sender.require_containers(run, pve=True)


@pytest.fixture
def legacy_backup(monkeypatch):
    monkeypatch.setattr(source_pve.shutil, 'which', lambda name: '/usr/bin/docker')
    container_id = 'a' * 64
    row = {'ID': container_id, 'Names': 'sys-agent-before-native', 'Image': 'old',
           'Command': 'python -m ' + source_sender.SENDER_MODULE, 'Labels': 'com.docker.compose.service=sys_agent'}
    backup = {
        'Id': container_id, 'Name': '/sys-agent-before-native',
        'State': {'Status': 'exited', 'Running': False, 'Pid': 0}, 'RestartPolicy': 'unless-stopped',
        'Service': 'sys_agent', 'Path': 'python', 'Args': ['-m', source_sender.SENDER_MODULE],
    }
    docker_calls = []
    after_update = {}

    def run(args):
        docker_calls.append(args)
        if args[:2] == ['docker', 'ps']:
            return subprocess.CompletedProcess(args, 0, json.dumps(row), '')
        if args[:2] == ['docker', 'inspect']:
            assert args[2] == row['ID']
            return subprocess.CompletedProcess(args, 0, json.dumps(backup), '')
        assert args == ['docker', 'update', '--restart=no', container_id]
        if after_update.get('fail'):
            return subprocess.CompletedProcess(args, 1, '', 'private Docker error')
        backup['RestartPolicy'] = 'no'
        backup.update(after_update)
        return subprocess.CompletedProcess(args, 0, '', '')

    return row, backup, docker_calls, after_update, run


def pve_activation_with_docker(root, runtime, units, docker, *, install_fails=False):
    systemd = fake_systemd(runtime, units, [], install_fails=install_fails)
    return PveActivation(root, '/tmp/pve.env', runtime=runtime, units=units, sleep=lambda _: None,
                         run=lambda args, **kwargs: docker(args) if args[0] == 'docker' else systemd(args, **kwargs))


@pytest.mark.parametrize('path,args', [
    ('python', ['-m', source_sender.SENDER_MODULE]),
    ('python', ['/app/agent.py']),
    ('/app/sender', []),
])
def test_pve_upgrade_disables_legacy_backup_restart(existing_install, legacy_backup, path, args):
    root, runtime, units, _, _ = existing_install
    row, backup, calls, _, run = legacy_backup
    backup.update(Path=path, Args=args)
    row['Command'] = ' '.join((path, *args))
    activation = pve_activation_with_docker(root, runtime, units, run, install_fails=True)
    activation.prepare()
    assert [args[1] for args in calls] == ['ps', 'inspect', 'update', 'inspect']
    assert backup['RestartPolicy'] == 'no'
    with pytest.raises(RuntimeError, match='PVE sender startup failed'):
        activation.activate()
    activation.recover()
    assert backup['RestartPolicy'] == 'no'
    assert sum(args[1] == 'update' for args in calls) == 1


@pytest.mark.parametrize('field,value,reason', [
    ('Names', 'sys-agent-before-native-other', ''),
    ('ID', 'a' * 12, 'backup identity or exit state does not match'),
    ('Id', 'b' * 64, 'backup identity or exit state does not match'),
    ('Name', '/sys-agent', 'backup identity or exit state does not match'),
    ('Service', 'sys_agent_esp', 'backup service label does not match'),
    ('Path', '/bin/sh', 'backup command does not match'),
    ('Args', ['-m', 'other'], 'backup command does not match'),
    ('Args', ['/app/agent.py', 'private input'], 'backup command does not match'),
    ('RestartPolicy', 'always', 'unsupported backup restart policy'),
    ('State', {'Status': 'running', 'Running': False, 'Pid': 0}, 'backup identity or exit state does not match'),
    ('State', {'Status': 'exited', 'Running': True, 'Pid': 0}, 'backup identity or exit state does not match'),
    ('State', {'Status': 'exited', 'Running': False, 'Pid': 1}, 'backup identity or exit state does not match'),
])
def test_pve_upgrade_refuses_unverified_backup(existing_install, legacy_backup, field, value, reason):
    root, runtime, units, _, _ = existing_install
    row, backup, calls, _, run = legacy_backup
    (row if field in row else backup)[field] = value
    activation = pve_activation_with_docker(root, runtime, units, run)
    with pytest.raises(RuntimeError, match='conflicting sender container') as error:
        activation.prepare()
    assert reason in str(error.value)
    assert 'private input' not in str(error.value)
    assert all(args[1] != 'update' for args in calls)


@pytest.mark.parametrize('returncode,stdout,reason', [
    (1, '', 'cannot inspect backup'),
    (0, 'private input', 'invalid backup inspect data'),
    (0, '{"State":null}', 'invalid backup inspect data'),
])
def test_pve_upgrade_refuses_invalid_backup_inspect(existing_install, legacy_backup, returncode, stdout, reason):
    root, runtime, units, _, _ = existing_install
    _, _, calls, _, run = legacy_backup

    def docker(args):
        if args[:2] == ['docker', 'inspect']:
            calls.append(args)
            return subprocess.CompletedProcess(args, returncode, stdout, 'private Docker error')
        return run(args)

    activation = pve_activation_with_docker(root, runtime, units, docker)
    with pytest.raises(RuntimeError, match=f'conflicting sender container: sys-agent-before-native \\({reason}\\)') as error:
        activation.prepare()
    assert 'private' not in str(error.value)
    assert [args[1] for args in calls] == ['ps', 'inspect']


@pytest.mark.parametrize('changed', [
    {'fail': True},
    {'Id': 'b' * 64},
    {'Name': '/sys-agent'},
    {'Service': 'sys_agent_esp'},
    {'Args': ['-m', 'other']},
    {'State': {'Status': 'running', 'Running': True, 'Pid': 1}},
    {'RestartPolicy': 'unless-stopped'},
])
def test_pve_upgrade_rechecks_backup_after_update(existing_install, legacy_backup, changed):
    root, runtime, units, _, _ = existing_install
    _, _, calls, after_update, run = legacy_backup
    after_update.update(changed)
    activation = pve_activation_with_docker(root, runtime, units, run)
    with pytest.raises(RuntimeError, match='sys-agent-before-native') as error:
        activation.prepare()
    assert 'private Docker error' not in str(error.value)
    expected = ['ps', 'inspect', 'update']
    assert [args[1] for args in calls] == (expected if 'fail' in changed else expected + ['inspect'])


def test_only_existing_pve_upgrade_prepare_can_disable_legacy_restart(tmp_path, existing_install, legacy_backup):
    _, backup, calls, _, run = legacy_backup
    fresh = pve_activation_with_docker(tmp_path, tmp_path / 'fresh', tmp_path / 'new-units', run)
    with pytest.raises(RuntimeError, match='conflicting sender container: .*only an existing PVE upgrade'):
        fresh.prepare()
    with pytest.raises(RuntimeError, match='conflicting sender container'):
        source_sender.require_containers(run)
    assert all(args[1] != 'update' for args in calls)

    root, runtime, units, _, _ = existing_install
    backup['RestartPolicy'] = 'no'
    upgrade = pve_activation_with_docker(root, runtime, units, run)
    upgrade.prepare()
    backup['RestartPolicy'] = 'unless-stopped'
    with pytest.raises(RuntimeError, match='conflicting sender container'):
        upgrade.activate()
    assert all(args[1] != 'update' for args in calls)


@pytest.mark.parametrize('command', [*(flag + source_sender.SENDER_MODULE for flag in ('-m ', '-m', '-um', '-Im ')),
                                     '/app/agent.py'])
def test_process_inventory_ignores_pve_guests_but_checks_host_senders(tmp_path, command):
    args = ['python', *command.split()]
    proc = tmp_path / 'proc'
    scope = {'self': 'host', '15': 'host', '16': 'guest'}
    for identity, namespace in scope.items():
        entry = proc / identity
        (entry / 'ns').mkdir(parents=True)
        (entry / 'ns' / 'pid').symlink_to(namespace)
        (entry / 'cmdline').write_bytes('\0'.join(args + ['']).encode())
    assert source_sender.sender_processes(proc) == {15: args}


@pytest.mark.parametrize('launcher', ['other.service', 'other.service.d/setup.conf', 'cron.d/setup'])
@pytest.mark.parametrize('flags', ['-m ', '-m', '-um'])
def test_sender_launchers_with_unknown_names_are_refused(tmp_path, monkeypatch, launcher, flags):
    monkeypatch.setattr(source_sender, 'SYSTEMD_CONFIGURATION', tmp_path)
    monkeypatch.setattr(source_sender, 'CRON_CONFIGURATION', (tmp_path / 'cron.d',))
    monkeypatch.setattr(source_sender, 'CRON_SPOOL', tmp_path / 'no-spool')
    path = tmp_path / launcher
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('ExecStart=/usr/bin/python3 ' + flags + source_sender.SENDER_MODULE + '\n')
    with pytest.raises(RuntimeError, match='conflicting sender startup configuration'):
        source_sender.require_launchers()
