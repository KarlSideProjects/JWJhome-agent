"""Start a source sender and recover a recognized previous Docker sender."""

import json
import os
from pathlib import Path, PurePosixPath
import socket
import subprocess
import time
import uuid

from scripts.source_sender import (
    SENDER_MODULE, docker_environment, require_containers, require_processes, require_source_commit, require_units,
)


class DockerActivation:
    def __init__(self, root, run=subprocess.run, sleep=time.sleep):
        self.root = Path(root).resolve()
        self.run = run
        self.sleep = sleep
        self.previous = None
        self.pin = None
        self.started = False
        self.candidate_files = None
        self.candidate_id = None

    def _run(self, args, *, env=None):
        return self.run(args, check=False, capture_output=True, text=True,
                        env=docker_environment(env) if args[0] == 'docker' else env)

    def _inspect(self):
        result = self._run(['docker', 'inspect', 'sys-agent', '--format', '{{json .}}'])
        if result.returncode:
            if 'no such object' in result.stderr.lower():
                return None
            raise RuntimeError('cannot inspect existing sender container')
        try:
            return json.loads(result.stdout)
        except (TypeError, ValueError) as error:
            raise RuntimeError('invalid sender container inspection') from error

    def _files(self, container):
        try:
            labels = container['Config']['Labels']
            if (labels['com.docker.compose.project.working_dir'] != str(self.root)
                    or labels['com.docker.compose.service'] != 'sys_agent'):
                raise ValueError
            files = labels['com.docker.compose.project.config_files'].split(',')
            allowed = {str(self.root / name) for name in (
                'docker-compose.linux.yml', 'docker-compose.source.yml', 'docker-compose.override.yml')}
            if not files or files[0] != str(self.root / 'docker-compose.linux.yml') or not set(files) <= allowed:
                raise ValueError
            return files
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError('unrecognized sender container') from error

    def _compose(self, files, operation):
        env = os.environ.copy()
        env['SENDER_HOSTNAME'] = socket.gethostname()
        args = ['docker', 'compose', '--project-directory', str(self.root)]
        for path in files:
            args += ['-f', path]
        args += ['--profile', 'agent'] + operation
        return self._run(args, env=env)

    def _validate_source_compose(self, files):
        result = self._compose(files, ['config', '--format', 'json'])
        try:
            if result.returncode:
                raise ValueError
            service = json.loads(result.stdout)['services']['sys_agent']
            build = service['build']
            context = Path(build['context']).resolve()
            dockerfile = Path(build['dockerfile'])
            if not dockerfile.is_absolute():
                dockerfile = context / dockerfile
            app = PurePosixPath('/app')
            mounts = [PurePosixPath(volume['target']) for volume in service.get('volumes', [])]
            environment = service.get('environment') or {}
            if (context != self.root or dockerfile.resolve() != self.root / 'Dockerfile.source'
                    or service.get('container_name') != 'sys-agent' or service.get('pid') != 'host'
                    or service.get('depends_on') or service.get('init') or service.get('scale', 1) != 1
                    or (service.get('deploy') or {}).get('replicas', 1) != 1
                    or service.get('command') is not None or service.get('entrypoint') is not None
                    or service.get('pull_policy') not in (None, 'build')
                    or service.get('working_dir') not in (None, '/app')
                    or any(target == app or target in app.parents or app in target.parents for target in mounts)
                    or 'PYTHONPATH' in environment or 'PYTHONHOME' in environment):
                raise ValueError
        except (KeyError, TypeError, ValueError, OSError) as error:
            raise RuntimeError('compose configuration does not run the source sender') from error

    def _check(self, container=None, *, source=False):
        require_units(self._run)
        require_containers(self._run, container['Id'] if container else None)
        pid = container['State']['Pid'] if container and container['State']['Running'] else 0
        commands = [['python', '-m', SENDER_MODULE]] if source else ()
        require_processes(pid, commands=commands, compiled=not source)

    def verify_source(self, commit):
        current = self._inspect()
        if not current or str(self.root / 'docker-compose.source.yml') not in self._files(current):
            raise RuntimeError('cannot identify a running Docker source sender')
        try:
            state = current['State']
            pid = state['Pid']
            if state['Status'] != 'running' or state['Running'] is not True or type(pid) is not int or pid <= 1:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise RuntimeError('cannot confirm Docker source sender process') from None
        self._check(current, source=True)
        require_source_commit(pid, commit)
        return pid

    def _stop(self, container):
        identity = container['Id']
        if container['State']['Running'] and self._run(['docker', 'stop', identity]).returncode:
            raise RuntimeError('cannot stop sender container')
        current = self._inspect()
        if current is None or current['Id'] != identity or current['State']['Running'] or current['State']['Pid'] != 0:
            raise RuntimeError('sender container stop is unconfirmed')

    def _remove(self, container):
        self._stop(container)
        if self._run(['docker', 'rm', container['Id']]).returncode:
            raise RuntimeError('cannot remove stopped sender container')

    def _create(self, files, build):
        operation = ['create', '--build' if build else '--no-build', 'sys_agent']
        if self._compose(files, operation).returncode:
            raise RuntimeError('sender container creation failed')
        current = self._inspect()
        if (current is None or self._files(current) != files or current['State']['Running']
                or current['State']['Pid'] != 0 or current['State']['Status'] not in ('created', 'exited')):
            raise RuntimeError('cannot confirm the new stopped sender container')
        return current

    def _start(self, container, *, source=False):
        self._check(container)
        try:
            if self._run(['docker', 'start', container['Id']]).returncode:
                raise RuntimeError('sender startup failed')
            previous_state = None
            for _ in range(3):
                self.sleep(1)
                current = self._inspect()
                if current is None or current['Id'] != container['Id']:
                    raise RuntimeError('sender did not remain running')
                self._files(current)
                try:
                    state = (current['Id'], current['State']['Pid'], current['RestartCount'])
                    if not current['State']['Running'] or not isinstance(state[1], int) or state[1] <= 0:
                        raise ValueError
                    if previous_state is not None and previous_state != state:
                        raise ValueError
                except (KeyError, TypeError, ValueError) as error:
                    raise RuntimeError('sender did not remain stable') from error
                self._check(current, source=source)
                previous_state = state
        except BaseException:
            current = self._inspect()
            if current is not None and current['Id'] == container['Id'] and current['State']['Running']:
                self._stop(current)
            raise

    def prepare(self):
        require_units(self._run)
        if self._run(['docker', 'compose', 'version']).returncode:
            raise RuntimeError('Docker Compose v2 is unavailable')
        self.previous = self._inspect()
        if self.previous is None:
            self._check()
            return
        self._files(self.previous)
        try:
            if self.previous['State']['Status'] not in ('running', 'exited', 'created'):
                raise ValueError
            image = self.previous['Image']
            reference = self.previous['Config']['Image']
            if not image or not reference or not self.previous['Id']:
                raise ValueError
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError('cannot identify previous sender image') from error
        self._check(self.previous)
        pin = 'hwmonitor-mqtt-rollback:' + uuid.uuid4().hex
        if self._run(['docker', 'image', 'inspect', pin]).returncode == 0:
            raise RuntimeError('rollback image tag already exists')
        if self._run(['docker', 'tag', image, pin]).returncode:
            raise RuntimeError('cannot preserve previous sender image')
        self.pin = pin
        self._check_pin()

    def activate(self):
        current = self._inspect()
        if (current is None) != (self.previous is None):
            raise RuntimeError('sender changed after preparation')
        if current is not None and (current.get('Id') != self.previous.get('Id') or current.get('Image') != self.previous.get('Image')):
            raise RuntimeError('sender changed after preparation')
        files = [str(self.root / 'docker-compose.linux.yml'), str(self.root / 'docker-compose.source.yml')]
        override = self.root / 'docker-compose.override.yml'
        if override.is_symlink():
            raise RuntimeError('untrusted compose override')
        if override.is_file():
            files.append(str(override))
        self._validate_source_compose(files)
        self._check(current)
        self.started = True
        if current is not None:
            self._remove(current)
        self._check()
        self.candidate_files = files
        candidate = self._create(files, build=True)
        self.candidate_id = candidate['Id']
        self._start(candidate, source=True)

    def recover(self):
        if not self.started:
            return
        current = self._inspect()
        if current is not None:
            files = self._files(current)
            if self.previous is not None and current['Id'] == self.previous['Id']:
                if self.previous['State']['Running'] and not current['State']['Running']:
                    self._start(current)
                return
            if files != self.candidate_files or self.candidate_id is not None and current['Id'] != self.candidate_id:
                raise RuntimeError('cannot identify failed sender container for recovery')
            self._remove(current)
        self._check()
        if self.previous is None:
            return
        self._check_pin()
        if self._run(['docker', 'tag', self.pin, self.previous['Config']['Image']]).returncode:
            raise RuntimeError('cannot restore previous sender image')
        restored = self._create(self._files(self.previous), build=False)
        if self.previous['State']['Running']:
            try:
                self._start(restored)
            except BaseException:
                current = self._inspect()
                if current is not None and current['Id'] == restored['Id']:
                    self._remove(current)
                raise

    def _check_pin(self):
        result = self._run(['docker', 'image', 'inspect', '--format', '{{.Id}}', self.pin])
        if result.returncode or result.stdout.strip() != self.previous['Image']:
            raise RuntimeError('rollback image identity changed')

    def finish(self):
        if self.pin is not None:
            self._check_pin()
            if self._run(['docker', 'image', 'rm', '--force', self.pin]).returncode:
                raise RuntimeError('cannot remove rollback image tag')
            self.pin = None
