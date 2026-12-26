import json
import subprocess
from types import SimpleNamespace

import pytest

from scripts import source_sender
from scripts.source_docker import DockerActivation
from scripts.source_deploy import deploy_source


class Docker:
    def __init__(self, root, monkeypatch, *, existing=False):
        self.root = root
        self.calls = []
        self.containers = []
        self.extra_processes = {}
        self.missing = 'No such object: sys-agent'
        self.on_create = lambda _: None
        self.on_start = lambda _: None
        self.on_stop = lambda _: None
        self.service = {'build': {'context': str(root), 'dockerfile': 'Dockerfile.source'},
                        'container_name': 'sys-agent', 'pid': 'host'}
        self.base = str(root / 'docker-compose.linux.yml')
        self.source = str(root / 'docker-compose.source.yml')
        self.current = self.make('old', [self.base], running=True) if existing else None
        monkeypatch.setattr(source_sender, 'SYSTEMD_RUNTIME', root / 'non-systemd')
        monkeypatch.setattr(source_sender, 'require_launchers', lambda: None)
        monkeypatch.setattr(source_sender, 'sender_processes', self.processes)

    def make(self, identity, files, *, running=False):
        return {
            'Id': identity,
            'Image': 'sha256:oldimage',
            'Config': {'Image': 'old-sender:latest', 'Labels': {
                'com.docker.compose.project.working_dir': str(self.root),
                'com.docker.compose.service': 'sys_agent',
                'com.docker.compose.project.config_files': ','.join(files),
            }},
            'State': {'Status': 'running' if running else 'exited', 'Running': running, 'Pid': 123 if running else 0},
            'RestartCount': 0,
        }

    def processes(self):
        current = self.current
        processes = dict(self.extra_processes)
        if current and current['State']['Running']:
            processes[123] = ['python', '-m', source_sender.SENDER_MODULE]
        return processes

    def run(self, args, **kwargs):
        self.calls.append(args)

        def result(code=0, stdout='', stderr=''):
            return subprocess.CompletedProcess(args, code, stdout, stderr)

        if args[:2] == ['docker', 'ps']:
            return result(stdout='\n'.join(map(json.dumps, self.containers)))
        if args[:3] == ['docker', 'inspect', 'sys-agent']:
            return result(stdout=json.dumps(self.current)) if self.current else result(1, stderr=self.missing)
        if args[:3] == ['docker', 'image', 'inspect']:
            return result(stdout='sha256:oldimage\n') if '--format' in args else result(1)
        if args[:2] == ['docker', 'compose'] and 'config' in args:
            return result(stdout=json.dumps({'services': {'sys_agent': self.service}}))
        if args[:2] == ['docker', 'compose'] and 'create' in args:
            is_new = '--build' in args
            self.current = self.make('new' if is_new else 'restored', [self.base, self.source] if is_new else [self.base])
            self.on_create(is_new)
        if args[:2] in (['docker', 'start'], ['docker', 'stop']):
            assert self.current['Id'] == args[-1]
            running = args[1] == 'start'
            self.current['State'] = {'Status': 'running' if running else 'exited',
                                     'Running': running, 'Pid': 123 if running else 0}
            (self.on_start if running else self.on_stop)(args[-1])
        if args[:2] == ['docker', 'rm']:
            assert self.current['Id'] == args[-1]
            assert not self.current['State']['Running']
            self.current = None
        return result()

    def activation(self):
        return DockerActivation(self.root, run=self.run, sleep=lambda _: None)


@pytest.mark.parametrize('missing_error', ['No such object: sys-agent', 'error: no such object: sys-agent'])
def test_fresh_install_builds_source_and_requires_stable_sender(tmp_path, monkeypatch, missing_error):
    docker = Docker(tmp_path, monkeypatch)
    docker.missing = missing_error
    activation = docker.activation()
    activation.prepare()
    activation.activate()
    create = next(call for call in docker.calls if 'create' in call)
    assert docker.source in create
    assert '--build' in create
    assert docker.calls.index(create) < docker.calls.index(['docker', 'start', 'new'])
    assert docker.current['State']['Running']


@pytest.mark.parametrize('extra, wrong_commit', [(False, False), (True, False), (False, True)])
def test_doctor_checks_actual_source_and_processes_without_changing_docker(
        tmp_path, monkeypatch, capsys, extra, wrong_commit):
    from hwmonitor_mqtt.platforms import detect

    commit = 'a' * 40
    docker = Docker(tmp_path, monkeypatch)
    docker.current = docker.make('current', [docker.base, docker.source], running=True)
    marker = tmp_path / '.hwmonitor-mqtt-bootstrap'
    marker.write_text(commit + '\n')
    proc = tmp_path / 'proc'
    stamp = proc / '123' / 'cwd' / source_sender.SOURCE_STAMP
    stamp.parent.mkdir(parents=True)
    stamp.write_text(('b' * 40 if wrong_commit else commit) + '\n')
    monkeypatch.setattr(source_sender, 'read_commit', lambda path: path.read_text().strip())
    monkeypatch.setattr(source_sender, 'PROC', proc)
    monkeypatch.setattr(source_sender.subprocess, 'run', docker.run)
    monkeypatch.setattr(detect, 'detect_target', lambda: SimpleNamespace(system='linux', distribution='debian'))
    if extra:
        docker.extra_processes[199] = ['sender', 'BROKER_PASSWORD=private-test-secret']
    assert source_sender.doctor(tmp_path) == int(extra or wrong_commit)
    output = capsys.readouterr()
    assert 'MQTT: not verified' in output.out
    assert 'private-test-secret' not in output.out + output.err
    if extra:
        assert 'other sender processes' in output.err
    elif wrong_commit:
        assert 'does not match' in output.err
    else:
        assert f'Source commit: {commit}\nSender instances: 1 (PID 123)' in output.out
        assert 'Legacy startup: no conflicts found' in output.out
    assert [call[:2] for call in docker.calls] == [['docker', 'inspect'], ['docker', 'ps']]


def test_update_stops_and_removes_old_sender_before_starting_new(tmp_path, monkeypatch):
    docker = Docker(tmp_path, monkeypatch, existing=True)
    activation = docker.activation()
    activation.prepare()
    activation.activate()
    stop = docker.calls.index(['docker', 'stop', 'old'])
    remove = docker.calls.index(['docker', 'rm', 'old'])
    start = docker.calls.index(['docker', 'start', 'new'])
    assert stop < remove < start


def test_rejects_unrelated_existing_container_without_replacing_it(tmp_path, monkeypatch):
    docker = Docker(tmp_path, monkeypatch, existing=True)
    docker.current['Config']['Labels'] = {}
    with pytest.raises(RuntimeError, match='unrecognized'):
        docker.activation().prepare()
    assert not any(call[1] in ('stop', 'rm', 'start') for call in docker.calls)


@pytest.mark.parametrize('command', ['python -m ' + source_sender.SENDER_MODULE, '"python /app/agent.py"'])
def test_refuses_renamed_competing_container(tmp_path, monkeypatch, command):
    docker = Docker(tmp_path, monkeypatch)
    docker.containers = [{'ID': 'other', 'Names': 'custom', 'Image': 'unrelated',
                          'Command': command, 'Labels': '', 'State': 'running'}]
    with pytest.raises(RuntimeError, match='conflicting sender container: custom'):
        docker.activation().prepare()
    assert not any(call[1] in ('stop', 'rm', 'start') for call in docker.calls)


def test_residual_sender_prevents_new_start_and_restarting_old(tmp_path, monkeypatch):
    docker = Docker(tmp_path, monkeypatch, existing=True)
    docker.on_stop = lambda _: docker.extra_processes.update({99: ['/app/sender']})
    activation = docker.activation()
    activation.prepare()
    with pytest.raises(RuntimeError, match='other sender processes'):
        activation.activate()
    with pytest.raises(RuntimeError, match='other sender processes'):
        activation.recover()
    assert not any(call[1] == 'start' for call in docker.calls)


def test_competitor_after_start_removes_only_ours_and_blocks_rollback(tmp_path, monkeypatch):
    docker = Docker(tmp_path, monkeypatch, existing=True)
    docker.on_start = lambda _: docker.extra_processes.update({99: ['/app/sender']})
    activation = docker.activation()
    activation.prepare()
    with pytest.raises(RuntimeError, match='other sender processes'):
        activation.activate()
    with pytest.raises(RuntimeError, match='other sender processes'):
        activation.recover()
    assert ['docker', 'stop', 'new'] in docker.calls
    assert ['docker', 'rm', 'new'] in docker.calls
    assert ['docker', 'start', 'restored'] not in docker.calls
    assert docker.extra_processes == {99: ['/app/sender']}


def test_upgrade_refuses_a_sender_replaced_after_preparation(tmp_path, monkeypatch):
    docker = Docker(tmp_path, monkeypatch, existing=True)
    activation = docker.activation()
    activation.prepare()
    docker.current['Id'] = 'different'
    with pytest.raises(RuntimeError, match='changed'):
        activation.activate()
    assert not any(call[1] in ('stop', 'rm', 'start') for call in docker.calls)


def test_failed_upgrade_restores_source_before_restarting_old_container(tmp_path, monkeypatch):
    root, source = tmp_path / 'root', tmp_path / 'source'
    root.mkdir()
    source.mkdir()
    (root / 'hwmonitor_mqtt').mkdir()
    (root / 'hwmonitor_mqtt' / 'sender.py').write_text('old')
    (source / 'hwmonitor_mqtt').mkdir()
    (source / 'hwmonitor_mqtt' / 'sender.py').write_text('new')
    for name in ('Dockerfile.source', 'Dockerfile.source.dockerignore',
                 'docker-compose.linux.yml', 'docker-compose.source.yml'):
        (source / name).write_text('new')
    (root / 'docker-compose.linux.yml').write_text('old')
    (root / '.env').write_text('private')
    docker = Docker(root, monkeypatch, existing=True)

    def start(identity):
        if identity == 'new':
            assert (root / 'hwmonitor_mqtt' / 'sender.py').read_text() == 'new'
            raise RuntimeError('startup failed')
        assert (root / 'hwmonitor_mqtt' / 'sender.py').read_text() == 'old'

    docker.on_start = start
    activation = docker.activation()
    activation.prepare()
    with pytest.raises(RuntimeError, match='startup'):
        deploy_source(source, root, activation.activate, activation.recover)
    activation.finish()
    assert (root / '.env').read_text() == 'private'
    assert (root / 'docker-compose.linux.yml').read_text() == 'old'
    assert ['docker', 'start', 'restored'] in docker.calls
    assert any(call[:3] == ['docker', 'image', 'rm'] and '--force' in call for call in docker.calls)


def test_active_native_pve_sender_blocks_docker_before_it_changes_anything(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(source_sender, 'SYSTEMD_RUNTIME', tmp_path)
    monkeypatch.setattr(source_sender, 'require_launchers', lambda: None)

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0,
            'LoadState=loaded\nActiveState=active\nUnitFileState=enabled\n', '')

    activation = DockerActivation(tmp_path, run=run, sleep=lambda _: None)
    with pytest.raises(RuntimeError, match='native'):
        activation.prepare()
    assert not any(args[0] == 'docker' for args in calls)


@pytest.mark.parametrize('change', [
    {'build': {'context': '/elsewhere', 'dockerfile': 'Dockerfile.source'}},
    {'build': {'context': '.', 'dockerfile': 'Dockerfile'}},
    {'command': ['old-sender']}, {'entrypoint': ['old-sender']},
    {'pull_policy': 'always'}, {'volumes': [{'target': '/app/hwmonitor_mqtt'}]},
    {'working_dir': '/old'}, {'environment': {'PYTHONPATH': '/old'}},
    {'container_name': 'renamed'}, {'pid': 'private'}, {'init': True},
    {'depends_on': {'other_sender': {}}}, {'deploy': {'replicas': 2}},
])
def test_override_cannot_change_source_build_or_start_command(tmp_path, monkeypatch, change):
    docker = Docker(tmp_path, monkeypatch)
    docker.service.update(change)
    activation = docker.activation()
    activation.prepare()
    with pytest.raises(RuntimeError, match='source'):
        activation.activate()
    assert not any('create' in call or call[1] == 'start' for call in docker.calls)


def test_first_failed_start_removes_only_the_recognized_candidate(tmp_path, monkeypatch):
    docker = Docker(tmp_path, monkeypatch)

    def fail(_):
        raise RuntimeError('startup failed')

    docker.on_start = fail
    activation = docker.activation()
    activation.prepare()
    with pytest.raises(RuntimeError, match='startup'):
        activation.activate()
    activation.recover()
    assert docker.current is None
    assert ['docker', 'stop', 'new'] in docker.calls
    assert ['docker', 'rm', 'new'] in docker.calls
    assert not any(call[:2] == ['docker', 'tag'] for call in docker.calls)


def test_failed_restore_removes_the_restored_container(tmp_path, monkeypatch):
    docker = Docker(tmp_path, monkeypatch, existing=True)

    def start(identity):
        if identity == 'new':
            raise RuntimeError('startup failed')
        docker.extra_processes[99] = ['/app/sender']

    docker.on_start = start
    activation = docker.activation()
    activation.prepare()
    with pytest.raises(RuntimeError, match='startup'):
        activation.activate()
    with pytest.raises(RuntimeError, match='other sender processes'):
        activation.recover()
    assert ['docker', 'stop', 'restored'] in docker.calls
    assert ['docker', 'rm', 'restored'] in docker.calls
    assert docker.current is None
    assert activation.pin


@pytest.mark.parametrize('status', ['paused', 'restarting', 'unknown', None])
def test_doctor_rejects_non_running_container_even_with_live_pid(tmp_path, monkeypatch, status):
    docker = Docker(tmp_path, monkeypatch)
    docker.current = docker.make('current', [docker.base, docker.source], running=True)
    if status is None:
        del docker.current['State']['Status']
    else:
        docker.current['State']['Status'] = status
    monkeypatch.setattr('scripts.source_docker.require_source_commit', lambda pid, commit: None)
    with pytest.raises(RuntimeError, match='cannot confirm Docker source sender process'):
        docker.activation().verify_source('a' * 40)
