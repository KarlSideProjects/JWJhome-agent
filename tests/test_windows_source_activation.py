import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import _pwsh


ACTIVATOR = Path(__file__).resolve().parents[1] / 'scripts/windows/activate_source.ps1'

TASK_STUBS = r"""
function Get-TestTaskArguments {
    $launcher = Join-Path $env:ROOT 'scripts/windows/start_windows_sender.ps1'
    $options = ' -PythonExe "' + (Join-Path $env:ROOT '.venv/Scripts/python.exe') + '"'
    if ($global:compiledTask) {
        $launcher = Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1'
        $options = ' -SenderExe "' + (Join-Path $env:ROOT 'package/sender.exe') + '"'
    }
    if ($global:uvTask) { $options += ' -UseUv -UvExe "' + $global:uvExe + '"' }
    '-NoProfile -ExecutionPolicy Bypass -File "' + $launcher + '" -ProjectRoot "' + $env:ROOT + '"' + $options
}
function Get-ScheduledTask {
    param($TaskName, $TaskPath, $ErrorAction)
    if ($global:extraTask -and -not $TaskName) { $global:extraTask }
    if ($global:state) {
        [pscustomobject]@{
            TaskName='HWMonitorMQTTSender'; TaskPath='\'; State=$global:state
            Settings=[pscustomobject]@{MultipleInstances='IgnoreNew'}
            Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=$(if ($global:unknownTask) {'-Command unrelated'} else {Get-TestTaskArguments})})
        }
    }
}
function New-SenderProcess($Id, $ParentId, $Name, $Path, $Command, $Offset = 0) {
    [pscustomobject]@{ProcessId=$Id;ParentProcessId=$ParentId;Name=$Name;ExecutablePath=$Path;
        CommandLine=$Command;CreationDate=[datetime]::new(2026,1,1).AddSeconds($Id + $Offset)}
}
function New-SenderTree {
    $module = '-m hwmonitor_mqtt.agents.agent_sender_windows'
    $venv = Join-Path $env:ROOT '.venv/Scripts/python.exe'
    $launcher = '"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" ' + (Get-TestTaskArguments)
    New-SenderProcess 8 7 'powershell.exe' '/windows/powershell.exe' $launcher
    if ($global:compiledTask) {
        $sender = Join-Path $env:ROOT 'package/sender.exe'
        New-SenderProcess 10 8 'sender.exe' $sender ('"' + $sender + '"')
        New-SenderProcess 11 10 'sender.exe' '/temp/onefile_10/sender.exe' 'sender.exe'
    } else {
        $parent = 8
        if ($global:uvTask) {
            New-SenderProcess 9 8 'uv.exe' $global:uvExe ('uv run --project . python ' + $module)
            $parent = 9
        }
        New-SenderProcess 10 $parent 'python.exe' $venv ('"' + $venv + '" ' + $module)
        New-SenderProcess 11 10 'python.exe' '/base/python.exe' ('"C:\Program Files\Python311\python.exe" ' + $module)
    }
}
function Export-ScheduledTask { param($TaskName,$TaskPath) $global:previousState = $global:state; '<Task />' }
function Disable-ScheduledTask { param($TaskName,$TaskPath) $global:state = 'Disabled' }
function Stop-ScheduledTask {
    param($TaskName,$TaskPath)
    $global:processes = @($global:processes | Where-Object { $_.ProcessId -notin 8,9 })
}
function Start-ScheduledTask {
    param($TaskName,$TaskPath)
    $global:starts++
    if ($global:processes.Name -contains 'python.exe' -or $global:processes.Name -contains 'sender.exe') { throw 'start attempted while sender remained' }
    $global:state = 'Running'
    $global:processes += @(New-SenderTree)
}
function Register-ScheduledTask {
    param($TaskName,$TaskPath,$Xml,[switch]$Force)
    $global:state = if ($global:previousState -eq 'Disabled') { 'Disabled' } else { 'Ready' }
    $global:compiledTask = $global:previousCompiled
}
function Unregister-ScheduledTask {
    param($TaskName,$TaskPath,[switch]$Confirm,$ErrorAction)
    if ($global:state -ne 'Disabled') { throw 'old task was not disabled' }
    $global:unregisters++
    $global:state = $null
}
function Get-Command {
    param($Name,$CommandType,$ErrorAction)
    if ($Name -eq 'docker.exe' -and $global:mockDocker) { [pscustomobject]@{Source='docker.exe'} }
}
function docker.exe {
    if ($args[0] -ne '--host' -or $args[1] -ne 'npipe:////./pipe/docker_engine') { throw 'Docker inventory did not pin the local pipe' }
    $global:LASTEXITCODE = $global:dockerExit
    $global:dockerRows
}
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($ClassName -eq 'Win32_Process') {
        New-SenderProcess 4 0 'System' '' ''
        $global:processes
    }
    if ($ClassName -eq 'Win32_Service') { $global:extraService }
    if ($ClassName -eq 'Win32_StartupCommand') { $global:extraStartup }
}
function New-Object {
    param($ComObject)
    $service = [pscustomobject]@{Count=[int]($global:state -eq 'Running');EnginePID=7}
    $service | Add-Member ScriptMethod Connect {}
    $service | Add-Member ScriptMethod GetFolder { $this }
    $service | Add-Member ScriptMethod GetTask { $this }
    $service | Add-Member ScriptMethod GetInstances { $this }
    $service | Add-Member ScriptMethod Item { $this }
    $service
}
function Get-Process {
    param($Id,$ErrorAction)
    $snapshot = @($global:processes | Where-Object ProcessId -eq $Id)
    if (-not $snapshot.Count) { return }
    $process = [pscustomobject]@{Id=$Id;StartTime=$snapshot[0].CreationDate;Path=$snapshot[0].ExecutablePath;Handle=1;HasExited=$false}
    if ($global:reusePid -eq $Id) { $process.StartTime = $process.StartTime.AddSeconds(1) }
    $process | Add-Member ScriptMethod Dispose {}
    $process | Add-Member ScriptMethod Kill {
        $global:killed += $this.Id
        if ($this.Id -ne $global:killFails) {
            $global:processes = @($global:processes | Where-Object ProcessId -ne $this.Id)
        }
        if ($global:reuseOnKill -eq $this.Id) {
            $global:processes += New-SenderProcess $this.Id 1 'other.exe' '/other.exe' 'other' 100
        }
    }
    $process
}
function powershell.exe {
    if ($global:state) { throw 'previous task was not removed' }
    $global:state = 'Ready'
    $global:compiledTask = $false
    $global:uvTask = $false
    $global:LASTEXITCODE = 0
}
$global:uvExe = '/uv/uv.exe'
$global:processes = @()
$global:killed = @()
$global:starts = 0
$global:unregisters = 0
"""

ACTIVATE = r"""
& $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40)
"""
ATTEMPT = r"""
try {
    & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40)
    exit 0
} catch {
    Write-Output $_.Exception.Message
    "starts:$($global:starts), left:$($global:processes.ProcessId -join ','), task:$($global:state)"
    "killed:$($global:killed.Count), removed:$($global:unregisters)"
    exit 1
}
"""


def run_activation(root, stage, shell, **env):
    return _pwsh.run_pwsh(TASK_STUBS + shell, env={
        'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage), **env,
    })


def source_tree(base, version):
    (base / 'hwmonitor_mqtt').mkdir(parents=True)
    (base / 'hwmonitor_mqtt' / 'sender.py').write_text(version)
    (base / 'scripts/windows').mkdir(parents=True)
    (base / 'scripts/windows/install_windows_sender_task.ps1').write_text('param($ProjectRoot, [switch]$AtStartup)\n')
    (base / 'scripts/windows/start_windows_sender.ps1').write_text(version)
    for name in ('pyproject.toml', 'uv.lock', 'install.sh', '.python-version', 'README.md'):
        (base / name).write_text(version)


@pytest.fixture
def trees(tmp_path):
    root, stage = tmp_path / 'installed source', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
    return root, stage


def test_start_failure_restores_previous_source_runtime_and_settings(trees, tmp_path):
    root, stage = trees
    (root / '.env').write_text('private settings')
    staged_env = tmp_path / 'staged-env'
    staged_env.write_text('new settings')
    (root / '.venv').mkdir()
    (root / '.venv' / 'python').write_text('old runtime')
    (root / '.hwmonitor-mqtt-bootstrap').write_text('old commit')
    shell = r'''
$global:state = 'Running'
$global:processes = @(New-SenderTree)
function Start-ScheduledTask {
    param($TaskName,$TaskPath)
    $global:starts++
    if ($global:starts -eq 1) {
        if ((Get-Content -Raw (Join-Path $env:ROOT '.env')) -ne 'new settings') { throw 'new settings missing' }
        throw 'injected start failure'
    }
    if ((Get-Content -Raw (Join-Path $env:ROOT '.env')) -ne 'private settings') { throw 'old settings not restored before restart' }
    $global:state = 'Running'
    $global:processes = @(New-SenderTree)
}
function powershell.exe {
    New-Item -ItemType Directory -Path (Join-Path $env:ROOT '.venv') | Out-Null
    Set-Content -LiteralPath (Join-Path $env:ROOT '.venv/new-python') -Value 'new runtime'
    $global:state = 'Ready'
    $global:LASTEXITCODE = 0
}
'''
    attempt = ATTEMPT.replace("-Source ('a' * 40)", "-Source ('a' * 40) -StagedEnv $env:STAGED_ENV")
    result = run_activation(root, stage, shell + attempt, STAGED_ENV=str(staged_env))
    assert result.returncode != 0
    assert 'injected start failure' in result.stdout
    assert 'starts:2' in result.stdout
    assert 'Recovery failed' not in result.stdout
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'old'
    assert (root / '.venv/python').read_text() == 'old runtime'
    assert (root / '.env').read_text() == 'private settings'
    assert (root / '.hwmonitor-mqtt-bootstrap').read_text() == 'old commit'


def test_unconfirmed_previous_stop_keeps_source_and_recovery_backup(trees):
    root, stage = trees
    shell = r'''
$global:state = 'Running'
$global:processes = @(New-SenderTree)
function Disable-ScheduledTask { param($TaskName,$TaskPath) throw 'stop transport failure' }
'''
    result = run_activation(root, stage, shell + ATTEMPT)
    assert result.returncode != 0
    assert 'Recovery failed: stop transport failure' in result.stdout
    assert 'starts:0' in result.stdout
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'old'
    assert list(root.glob('source-backup-*'))


@pytest.mark.parametrize('previous_state', ['', 'Ready', 'Disabled'])
def test_success_keeps_new_source_and_commits_version(trees, previous_state):
    root, stage = trees
    (root / '.env').write_text('private settings')
    (root / '.hwmonitor-mqtt-bootstrap').write_text('old commit')
    result = run_activation(root, stage, '$global:state = $env:STATE\n' + ACTIVATE + r'''
"starts:$($global:starts), unregistered:$($global:unregisters)"
''', STATE=previous_state)
    assert result.returncode == 0, result.stderr
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'new'
    assert (root / '.python-version').read_text() == 'new'
    assert (root / 'README.md').read_text() == 'new'
    assert (root / '.env').read_text() == 'private settings'
    assert (root / '.hwmonitor-mqtt-bootstrap').read_text() == 'a' * 40 + '\n'
    assert not list(root.glob('source-backup-*'))
    assert f'starts:1, unregistered:{int(bool(previous_state))}' in result.stdout


def test_failed_recovery_retains_old_task_definition(trees):
    root, stage = trees
    shell = r'''
$global:state = 'Ready'
function Start-ScheduledTask {
    param($TaskName,$TaskPath)
    $global:state = 'Running'
    $global:processes = @(New-SenderTree)
    throw 'injected start failure'
}
function Stop-ScheduledTask { param($TaskName,$TaskPath) throw 'injected recovery failure' }
'''
    result = run_activation(root, stage, shell + ATTEMPT)
    assert result.returncode != 0
    assert 'recovery failed' in result.stdout.lower()
    backups = list(root.glob('source-backup-*'))
    assert len(backups) == 1
    assert (backups[0] / 'task.xml').read_text() == '<Task />'
    assert (backups[0] / 'hwmonitor_mqtt/sender.py').read_text() == 'old'


def test_partial_copy_failure_restores_original_files(trees):
    root, stage = trees
    (root / '.env').write_text('private settings')
    shell = r'''
function Copy-Item {
    param($LiteralPath, $Destination, [switch]$Recurse)
    if ($LiteralPath -eq (Join-Path $env:STAGE 'scripts')) {
        New-Item -ItemType Directory -Path $Destination | Out-Null
        Set-Content -LiteralPath (Join-Path $Destination 'partial') -Value 'partial'
        throw 'injected partial copy failure'
    }
    Microsoft.PowerShell.Management\Copy-Item -LiteralPath $LiteralPath -Destination $Destination -Recurse:$Recurse
}
'''
    result = run_activation(root, stage, shell + ATTEMPT)
    assert result.returncode != 0
    assert 'partial copy failure' in result.stdout
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'old'
    assert (root / 'scripts/windows/start_windows_sender.ps1').read_text() == 'old'
    assert (root / '.env').read_text() == 'private settings'


def test_redirected_native_progress_does_not_abort_successful_install(trees, tmp_path):
    root, stage = trees
    (root / '.env').write_text('private settings')
    shell = r'''
$global:state = 'Ready'
function powershell.exe { Write-Error 'download progress'; $global:state = 'Ready'; $global:LASTEXITCODE = 0 }
'''
    result = run_activation(root, stage, shell + ACTIVATE.strip() + ' *> $env:LOG', LOG=str(tmp_path / 'install.log'))
    assert result.returncode == 0, result.stderr
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'new'
    assert (root / '.env').read_text() == 'private settings'


@pytest.mark.parametrize('launcher', ['python', 'uv', 'compiled'])
def test_owned_sender_chain_stops_before_source_replacement(trees, launcher):
    root, stage = trees
    shell = r'''
$global:state = 'Running'
$global:uvTask = $env:LAUNCHER -eq 'uv'
$global:compiledTask = $env:LAUNCHER -eq 'compiled'
$global:processes = @(New-SenderTree)
$global:reuseOnKill = 10
'''
    result = run_activation(root, stage, shell + ACTIVATE + r'''
"killed:$($global:killed -join ',')"
"left:$($global:processes.Name -join ',')"
"unregistered:$($global:unregisters)"
''', LAUNCHER=launcher)
    assert result.returncode == 0, result.stderr
    assert 'killed:10,11' in result.stdout
    assert 'left:other.exe,powershell.exe,python.exe,python.exe' in result.stdout
    assert 'unregistered:1' in result.stdout
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'new'


@pytest.mark.parametrize('conflict', ['unknown-task', 'task', 'same-name-folder', 'service', 'startup', 'docker', 'docker-unavailable', 'orphan', 'other-path', 'quoted-module', 'compact-module', 'quoted-script', 'manual-launcher', 'duplicate'])
def test_foreign_sender_is_not_stopped(trees, conflict):
    root, stage = trees
    shell = r'''
$global:state = 'Ready'
$module = '-m hwmonitor_mqtt.agents.agent_sender_windows'
$venv = Join-Path $env:ROOT '.venv/Scripts/python.exe'
switch ($env:CONFLICT) {
    'unknown-task' { $global:unknownTask = $true }
    'task' { $global:extraTask = [pscustomobject]@{TaskName='Other';TaskPath='\';Actions=@([pscustomobject]@{Execute='sender.exe';Arguments=''})} }
    'same-name-folder' { $global:extraTask = [pscustomobject]@{TaskName='HWMonitorMQTTSender';TaskPath='\Other\'} }
    'service' { $global:extraService = [pscustomobject]@{Name='Other';PathName='C:\other\sender.exe'} }
    'startup' { $global:extraStartup = [pscustomobject]@{Name='Other';Command='python -m hwmonitor_mqtt.agents.agent_sender_windows'} }
    'docker' {
        $global:mockDocker = $true
        $global:dockerExit = 0
        $global:dockerRows = 'other project "/app/sender"'
    }
    'docker-unavailable' { $global:mockDocker = $true; $global:dockerExit = 1 }
    'orphan' { $global:processes = @(New-SenderProcess 21 1 'python.exe' $venv ('"' + $venv + '" ' + $module)) }
    'other-path' { $global:processes = @(New-SenderProcess 21 1 'python.exe' '/other/python.exe' ('python ' + $module)) }
    'quoted-module' { $global:processes = @(New-SenderProcess 21 1 'python.exe' '/other/python.exe' 'python -X utf8 -m "hwmonitor_mqtt.agents.agent_sender_windows"') }
    'compact-module' { $global:processes = @(New-SenderProcess 21 1 'python.exe' '/other/python.exe' 'python -umhwmonitor_mqtt.agents.agent_sender_windows') }
    'quoted-script' { $global:processes = @(New-SenderProcess 21 1 'python.exe' '/other/python.exe' 'python "C:\Other checkout\src\agent_sender_windows.py"') }
    'manual-launcher' {
        $global:state = 'Running'
        $global:processes = @(New-SenderTree)
        $global:processes[0].ParentProcessId = 1
    }
    'duplicate' {
        $global:state = 'Running'
        $global:processes = @(New-SenderTree) + @(New-SenderProcess 21 1 'python.exe' '/other/python.exe' ('python ' + $module))
    }
}
'''
    result = run_activation(root, stage, shell + ATTEMPT, CONFLICT=conflict)
    assert result.returncode != 0, result.stderr
    assert any(word in result.stdout for word in ('Another sender', 'unrecognized scheduled task', 'unexpected, detached or duplicate', 'Cannot inspect the local Docker daemon'))
    assert 'killed:0, removed:0' in result.stdout
    assert 'starts:0' in result.stdout
    assert not list(root.glob('source-backup-*'))
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'old'


def test_owned_sender_that_cannot_be_stopped_keeps_old_source(trees):
    root, stage = trees
    shell = r'''
$global:state = 'Running'
$global:processes = @(New-SenderTree)
$global:killFails = 11
function Start-Sleep { param($Milliseconds) }
'''
    result = run_activation(root, stage, shell + ATTEMPT)
    assert result.returncode != 0
    assert 'Previous sender process did not stop' in result.stdout
    assert 'starts:0, left:11, task:Disabled' in result.stdout
    assert list(root.glob('source-backup-*'))
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'old'


@pytest.mark.parametrize('phase', ['installer', 'startup'])
def test_late_sender_blocks_start_or_restart(trees, phase):
    root, stage = trees
    shell = r'''
$global:state = 'Running'
$global:processes = @(New-SenderTree)
$global:manual = New-SenderProcess 23 1 'python.exe' '/other/python.exe' 'python -m hwmonitor_mqtt.agents.agent_sender_windows'
function powershell.exe {
    $global:state = 'Ready'
    if ($env:PHASE -eq 'installer') { $global:processes = @($global:manual) }
    $global:LASTEXITCODE = 0
}
function Start-ScheduledTask {
    param($TaskName,$TaskPath)
    $global:starts++
    $global:state = 'Running'
    $global:processes = @(New-SenderTree) + @($global:manual)
}
function Start-Sleep { param($Milliseconds) }
'''
    result = run_activation(root, stage, shell + ATTEMPT, PHASE=phase)
    assert result.returncode != 0
    assert f'starts:{int(phase == "startup")}, left:23, task:Disabled' in result.stdout
    assert 'Recovery failed' in result.stdout
    assert list(root.glob('source-backup-*'))
    assert not (root / '.hwmonitor-mqtt-bootstrap').exists()


@pytest.mark.skipif(sys.platform != 'win32', reason='needs real Windows processes')
def test_real_manual_sender_still_runs_after_refusal(trees, tmp_path):
    root, stage = trees
    agents = root / 'hwmonitor_mqtt/agents'
    agents.mkdir()
    for package in (agents.parent, agents):
        (package / '__init__.py').touch()
    (agents / 'agent_sender_windows.py').write_text(
        'import pathlib, time\npath = pathlib.Path("beat")\nwhile True:\n    path.write_text(str(time.time()))\n    time.sleep(.1)\n')
    subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(root / '.venv')], check=True)
    work = tmp_path / 'work'
    work.mkdir()
    sender = subprocess.Popen([str(root / '.venv/Scripts/python.exe'), '-m', 'hwmonitor_mqtt.agents.agent_sender_windows'],
                              cwd=work, env={**os.environ, 'PYTHONPATH': str(root)})
    try:
        beat = work / 'beat'
        deadline = time.monotonic() + 20
        while not beat.exists() and time.monotonic() < deadline:
            time.sleep(.1)
        assert beat.exists() and sender.poll() is None
        shell = r'''
function Get-CimInstance { param($ClassName,$Filter) CimCmdlets\Get-CimInstance -ClassName $ClassName }
$global:state = 'Ready'
'''
        result = run_activation(root, stage, shell + ATTEMPT)
        assert result.returncode != 0
        assert 'unexpected, detached or duplicate' in result.stdout
        assert sender.poll() is None
    finally:
        subprocess.run(['taskkill.exe', '/T', '/F', '/PID', str(sender.pid)], capture_output=True, check=False)
        sender.wait(timeout=10)


@pytest.mark.parametrize('installer', ['source', 'compiled'])
def test_both_installers_stop_venv_child_and_preserve_reused_pid(trees, installer):
    root, stage = trees
    compiled = installer == 'compiled'
    if compiled:
        (root / 'package').mkdir()
        (root / 'package/sender.exe').write_text('old')
        (stage / 'sender.exe').write_text('new')
    activator = ACTIVATOR.with_name('activate_sender_package.ps1') if compiled else ACTIVATOR
    stage_arg = '-StagedPackage' if compiled else '-StagedSource'
    shell = r'''
$global:state = 'Running'
$global:processes = @(New-SenderTree)
$global:reuseOnKill = 10
function Get-ItemProperty { param($LiteralPath,$ErrorAction) [pscustomobject]@{Installed=1;Version='v14.44.35211.0'} }
function Get-Item {
    param($LiteralPath,$ErrorAction,[switch]$Force)
    if ($LiteralPath -match 'System32[\\/](mfc140u|vcruntime140|vcruntime140_1)\.dll$') {
        return [pscustomobject]@{VersionInfo=[pscustomobject]@{FileVersion='14.44.35211.0'}}
    }
    Microsoft.PowerShell.Management\Get-Item -LiteralPath $LiteralPath -Force:$Force
}
function Stop-ScheduledTask {
    param($TaskName,$TaskPath)
    if ($env:INSTALLER -eq 'compiled') { $global:state = 'Ready' }
    $global:processes = @($global:processes | Where-Object ProcessId -ne 8)
}
function Stop-Process {
    param($Id,[switch]$Force,$ErrorAction)
    if ($Id -contains 10) {
        if ($global:reused) { throw 'stop attempted on reused PID' }
        $Id = @(10)
        $global:reused = $true
    }
    $global:killed += $Id
    $global:processes = @($global:processes | Where-Object { $Id -notcontains $_.ProcessId })
    if ($Id -contains 10) { $global:processes += New-SenderProcess 10 1 'other.exe' '/other.exe' 'other' 100 }
}
function powershell.exe {
    if ($global:processes.Count -ne 1 -or $global:processes[0].Name -ne 'other.exe' -or $global:processes[0].ProcessId -ne 10) {
        throw 'old sender tree still running or reused PID stopped'
    }
    'tree gone; reused PID preserved'
    $global:state = 'Ready'
    $global:LASTEXITCODE = 0
}
'''
    result = run_activation(root, stage, shell + ACTIVATE.replace('-StagedSource', stage_arg),
                            ACTIVATOR=str(activator), INSTALLER=installer, WINDIR=os.environ.get('WINDIR', '/tmp'))
    assert result.returncode == 0, result.stderr
    assert 'tree gone; reused PID preserved' in result.stdout
    if compiled:
        assert (root / 'package/sender.exe').read_text() == 'new'
    else:
        assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'new'


@pytest.mark.skipif(sys.platform != 'win32', reason='needs Windows Task Scheduler and venv redirectors')
def test_real_scheduled_sender_is_replaced_as_one_chain(trees):
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        pytest.skip('requires a disposable GitHub-hosted runner')
    root, stage = (Path(os.path.realpath(path)) for path in trees)
    launcher = ACTIVATOR.with_name('start_windows_sender.ps1').read_bytes()
    for tree in (root, stage):
        (tree / 'scripts/windows/start_windows_sender.ps1').write_bytes(launcher)
        agents = tree / 'hwmonitor_mqtt/agents'
        agents.mkdir()
        for package in (agents.parent, agents):
            (package / '__init__.py').touch()
        (agents / 'agent_sender_windows.py').write_text(
            'import os, pathlib, time\npathlib.Path("publisher-pid").write_text(str(os.getpid()))\nwhile True:\n    time.sleep(.1)\n')
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(tree / '.venv')], check=True)

    shell = r'''
$root = $env:ROOT
$global:fixtureTaskName = 'HWMonitorMQTTSender'
$launcher = Join-Path $root 'scripts/windows/start_windows_sender.ps1'
$python = Join-Path $root '.venv/Scripts/python.exe'
$marker = Join-Path $root 'publisher-pid'
$shell = Join-Path $env:WINDIR 'System32/WindowsPowerShell/v1.0/powershell.exe'
$testArguments = '-NoProfile -ExecutionPolicy Bypass -File "' + $launcher + '" -ProjectRoot "' + $root + '" -PythonExe "' + $python + '"'
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) -or
        (Get-ScheduledTask -TaskName $global:fixtureTaskName -ErrorAction SilentlyContinue)) { exit 66 }

function Get-Command {
    param($Name,$CommandType,$ErrorAction)
    if ($Name -eq 'docker.exe') { return }
    Microsoft.PowerShell.Core\Get-Command -Name $Name -CommandType $CommandType -ErrorAction $ErrorAction
}
function Register-TestTask {
    $action = New-ScheduledTaskAction -Execute $shell -Argument $testArguments
    $system = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew
    $task = New-ScheduledTask -Action $action -Principal $system -Settings $settings -Trigger (New-ScheduledTaskTrigger -AtStartup)
    Register-ScheduledTask -TaskName $global:fixtureTaskName -InputObject $task | Out-Null
}
function powershell.exe {
    Register-TestTask
    $global:LASTEXITCODE = 0
}
function Get-TestTree {
    $rows = @(Get-CimInstance -ClassName Win32_Process)
    $roots = @($rows | Where-Object { $_.Name -ieq 'powershell.exe' -and $_.ProcessId -ne $PID -and $_.CommandLine -like "*$launcher*" })
    $ids = [Collections.Generic.HashSet[uint32]]::new()
    foreach ($p in $roots) { [void]$ids.Add($p.ProcessId) }
    do {
        $before = $ids.Count
        foreach ($p in $rows) {
            if ($ids.Contains($p.ParentProcessId)) { [void]$ids.Add($p.ProcessId) }
        }
    } while ($ids.Count -gt $before)
    $rows | Where-Object { $ids.Contains($_.ProcessId) -and $_.Name -in @('python.exe', 'powershell.exe') }
}

$owned = @()
try {
    Register-TestTask
    Start-ScheduledTask -TaskName $global:fixtureTaskName
    for ($i = 0; $i -lt 40 -and -not (Test-Path -LiteralPath $marker); $i++) { Start-Sleep -Milliseconds 500 }
    $old = @(Get-TestTree)
    $owned += $old
    if ($old.Count -ne 3 -or -not (Test-Path -LiteralPath $marker)) { throw 'Could not observe the real old venv chain.' }
    $oldPublisher = [int](Get-Content -LiteralPath $marker)
    & $env:ACTIVATOR -ProjectRoot $root -StagedSource $env:STAGE -Source ('a' * 40)
    $new = @(Get-TestTree)
    $owned += $new
    if ($new.Count -ne 3) { throw 'Expected one real new venv chain.' }
    $rows = @(Get-CimInstance -ClassName Win32_Process)
    foreach ($p in $old) {
        if ($rows.Where({ $_.ProcessId -eq $p.ProcessId -and $_.CreationDate -eq $p.CreationDate }).Count) {
            throw 'Old Windows task process still exists.'
        }
    }
    $newPublisher = [int](Get-Content -LiteralPath $marker)
    if ($oldPublisher -eq $newPublisher -or $new.ProcessId -notcontains $newPublisher) {
        throw 'Replacement did not publish from the new task.'
    }
} finally {
    $owned += @(Get-TestTree)
    $testTask = Get-ScheduledTask -TaskName $global:fixtureTaskName -TaskPath '\' -ErrorAction SilentlyContinue
    if ($testTask -and $testTask.Actions.Count -eq 1 -and $testTask.Actions[0].Execute -ieq $shell -and
            $testTask.Actions[0].Arguments -ceq $testArguments) {
        Stop-ScheduledTask -TaskName $global:fixtureTaskName -TaskPath '\' -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $global:fixtureTaskName -TaskPath '\' -Confirm:$false -ErrorAction SilentlyContinue
    }
    foreach ($p in $owned) {
        $remaining = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $($p.ProcessId)"
        if ($remaining -and $remaining.CreationDate -eq $p.CreationDate) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    }
}
'''
    result = _pwsh.run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage)})
    if result.returncode == 66:
        pytest.skip('cannot own a real sender task on this Windows host')
    assert result.returncode == 0, result.stdout + result.stderr
    assert (root / '.hwmonitor-mqtt-bootstrap').read_text() == 'a' * 40 + '\n'
