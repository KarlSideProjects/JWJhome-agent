import shutil

import pytest

from _pwsh import run_pwsh
from test_windows_source_activation import ACTIVATE, ACTIVATOR, TASK_STUBS, run_activation, source_tree


BOOTSTRAP = ACTIVATOR.parents[2] / 'bootstrap-source.ps1'
COMMIT = 'a' * 40
RECEIPT = [
    f'Source commit: {COMMIT}',
    'Sender instances: 1 (PID 11)',
    'Legacy startup: no conflicts found',
    'MQTT: not verified',
]


@pytest.fixture
def installed(tmp_path):
    root = tmp_path / 'hwmonitor-mqtt'
    source_tree(root, 'installed')
    shutil.copyfile(ACTIVATOR, root / 'scripts/windows/activate_source.ps1')
    (root / '.source-install.lock').touch()
    (root / '.hwmonitor-mqtt-bootstrap').write_text(COMMIT + '\n')
    (root / '.env').write_text('BROKER_HOST=private-broker\nMQTT_USER=private-user\nMQTT_PASS=private-secret\n')
    return root


def snapshot(root):
    return {path.relative_to(root): path.read_bytes() if path.is_file() else None for path in root.rglob('*')}


def run_doctor(root, setup=''):
    before = snapshot(root.parent)
    result = run_pwsh(TASK_STUBS + r'''
$global:state = 'Running'
$global:processes = @(New-SenderTree)
foreach ($mutation in @('Start-ScheduledTask', 'Stop-ScheduledTask', 'Disable-ScheduledTask',
        'Register-ScheduledTask', 'Unregister-ScheduledTask', 'Start-Process', 'Stop-Process',
        'Set-Acl', 'New-Item', 'Remove-Item', 'Set-Content', 'Copy-Item', 'Move-Item',
        'Invoke-RestMethod', 'Invoke-WebRequest', 'Read-Host', 'powershell.exe')) {
    Set-Item ("function:" + $mutation) { throw 'Unexpected mutation, network request or prompt.' }
}
''' + setup + r'''
$env:ProgramData = Split-Path -Parent $env:ROOT
function Assert-TrustedItem {
    param($Path, $Ancestor)
    if ($env:UNTRUSTED -and $Path -like "*$env:UNTRUSTED") { throw 'private-secret' }
    if (-not (Test-Path -LiteralPath $Path)) { throw 'Missing installed path.' }
}
$bootstrap = [IO.File]::ReadAllText($env:BOOTSTRAP)
$bootstrap = [regex]::Replace($bootstrap, '(?s)\$identity = .*?# End trusted path checks', '')
& ([scriptblock]::Create($bootstrap)) -Doctor
''', env={'ROOT': str(root), 'BOOTSTRAP': str(BOOTSTRAP)})
    assert snapshot(root.parent) == before
    assert 'Unexpected mutation' not in result.stdout + result.stderr
    for secret in ('private-broker', 'private-user', 'private-secret'):
        assert secret not in result.stdout + result.stderr
    return result


def test_doctor_verifies_one_sender_for_a_windows_venv_chain(installed):
    result = run_doctor(installed)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == RECEIPT


@pytest.mark.parametrize(('setup', 'message'), [
    ("$global:state = 'Ready'; $global:processes = @()", 'source sender task is not running'),
    ("$global:unknownTask = $true", 'unrecognized scheduled task'),
    ("$global:processes += New-SenderProcess 31 1 'python.exe' '/other/python.exe' "
     "'python -m hwmonitor_mqtt.agents.agent_sender_windows'", 'duplicate sender process'),
    ("$global:processes = @($global:processes | Where-Object ProcessId -ne 11)", 'Cannot verify the source sender process'),
    ("$global:processes[2].CommandLine = $null", 'Cannot inspect potential sender PID 11'),
    ("$global:extraService = [pscustomobject]@{Name='private-secret'; StartMode='Auto'; "
     "PathName='C:\\other\\sender.exe private-user private-broker'}", 'sender service or startup entry exists'),
    ("$global:extraTask = [pscustomobject]@{TaskName='private-secret'; TaskPath='\\'; "
     "Actions=@([pscustomobject]@{Execute='sender.exe';Arguments='private-user private-broker'})}",
     'sender scheduled task exists'),
    ("function Get-CimInstance { throw 'private-secret' }", 'Cannot inspect Windows services and startup entries'),
    ("$global:mockDocker = $true; $global:dockerExit = 1; $global:dockerRows = 'private-secret'",
     'Cannot inspect the local Docker daemon'),
    ("$global:mockDocker = $true; $global:dockerExit = 0; "
     "$global:dockerRows = 'old unrelated \"python /app/agent.py\" private-secret'", 'Another sender container'),
    ("$global:mockDocker = $true; $global:dockerExit = 0; "
     "$global:dockerRows = 'old unrelated custom com.docker.compose.service=sys_agent,private-secret'",
     'Another sender container'),
    ("$env:UNTRUSTED = 'activate_source.ps1'", 'Cannot inspect a trusted Windows source installation'),
])
def test_doctor_fails_closed_without_leaking_private_values(installed, setup, message):
    result = run_doctor(installed, setup + '\n')
    assert result.returncode != 0
    assert message in result.stderr
    assert 'Sender instances: 1' not in result.stdout


def test_doctor_masks_invalid_installation_marker(installed):
    (installed / '.hwmonitor-mqtt-bootstrap').write_text('private-secret')
    result = run_doctor(installed)
    assert result.returncode != 0
    assert 'Cannot verify the installed source commit' in result.stderr


def test_doctor_refuses_to_run_older_installed_activator(installed):
    (installed / 'scripts/windows/activate_source.ps1').write_text("param($ProjectRoot)\nthrow 'private-secret'\n")
    local_script = installed.parent / 'scripts/windows/activate_source.ps1'
    local_script.parent.mkdir(parents=True)
    local_script.write_text("param($ProjectRoot, [switch]$Doctor)\nthrow 'private-secret'\n")
    result = run_doctor(installed, 'Set-Location -LiteralPath (Split-Path -Parent $env:ROOT)\n')
    assert result.returncode != 0
    assert 'does not support Doctor' in result.stderr
    assert 'not verified' in result.stderr


@pytest.mark.parametrize('lock_exists', [True, False])
def test_doctor_never_inspects_a_live_install_or_creates_a_lock(installed, lock_exists):
    setup = ''
    if lock_exists:
        setup = """$busy = [IO.File]::Open((Join-Path $env:ROOT '.source-install.lock'),
                        [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
"""
    else:
        (installed / '.source-install.lock').unlink()
    result = run_doctor(installed, setup)
    assert result.returncode != 0
    assert 'Cannot inspect a trusted Windows source installation' in result.stderr
    assert 'Sender instances: 1' not in result.stdout


def test_bootstrap_rejects_a_commit_in_doctor_mode(tmp_path):
    result = run_pwsh('& $env:BOOTSTRAP -Doctor -Commit ("a" * 40)',
                      env={'ProgramData': str(tmp_path), 'BOOTSTRAP': str(BOOTSTRAP)})
    assert result.returncode != 0
    assert 'Doctor checks the installed source' in result.stderr
    assert not list(tmp_path.iterdir())


def test_activation_reports_receipt_after_source_is_committed(installed):
    stage = installed.parent / 'stage'
    source_tree(stage, 'new')
    (installed / '.hwmonitor-mqtt-bootstrap').write_text('b' * 40 + '\n')
    result = run_activation(installed, stage, ACTIVATE)
    assert result.returncode == 0, result.stderr
    assert (installed / '.hwmonitor-mqtt-bootstrap').read_bytes() == (COMMIT + '\n').encode()
    assert result.stdout.splitlines()[-4:] == RECEIPT


def test_activation_checks_legacy_startup_again_and_recovers(installed):
    stage = installed.parent / 'stage'
    source_tree(stage, 'new')
    (installed / '.hwmonitor-mqtt-bootstrap').write_text('b' * 40 + '\n')
    before = snapshot(installed)
    result = run_activation(installed, stage, r'''
function Get-ScheduledTask {
    param($TaskName, $TaskPath)
    if ($global:state -eq 'Running' -and -not $TaskName) {
        [pscustomobject]@{TaskName='legacy';TaskPath='\';Actions=@([pscustomobject]@{Execute='sender.exe'})}
    }
    if ($global:state) {
        [pscustomobject]@{
            TaskName='HWMonitorMQTTSender'; TaskPath='\'; State=$global:state
            Settings=[pscustomobject]@{MultipleInstances='IgnoreNew'}
            Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=(Get-TestTaskArguments)})
        }
    }
}
''' + ACTIVATE)
    assert result.returncode != 0
    assert 'Another sender scheduled task exists' in result.stderr
    assert 'Sender instances: 1' not in result.stdout
    assert snapshot(installed) == before
