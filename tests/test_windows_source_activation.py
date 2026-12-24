import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import _pwsh


ACTIVATOR = Path(__file__).resolve().parents[1] / 'scripts/windows/activate_source.ps1'

TASK_STUBS = r'''
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State=$global:state;Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"' + $global:extraArguments)})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Stop-ScheduledTask { param($TaskName) $global:state = 'Ready' }
function Start-ScheduledTask { param($TaskName) $global:state = 'Running' }
function Register-ScheduledTask { param($TaskName, $Xml, [switch]$Force) }
function powershell.exe { $global:LASTEXITCODE = 0 }
'''


def run_pwsh(shell, **kwargs):
    # CIM only exists on Windows; elsewhere tests see no processes unless they define some.
    prefix = '' if sys.platform == 'win32' else 'function Get-CimInstance { param($ClassName) }\n'
    return _pwsh.run_pwsh(prefix + shell, **kwargs)


def source_tree(base, version):
    (base / 'hwmonitor_mqtt').mkdir(parents=True)
    (base / 'hwmonitor_mqtt' / 'sender.py').write_text(version)
    (base / 'scripts/windows').mkdir(parents=True)
    (base / 'scripts/windows/install_windows_sender_task.ps1').write_text('param($ProjectRoot, [switch]$AtStartup)\n')
    (base / 'scripts/windows/start_windows_sender.ps1').write_text(version)
    for name in ('pyproject.toml', 'uv.lock', 'install.sh', '.python-version', 'README.md'):
        (base / name).write_text(version)


def test_start_failure_restores_previous_source_runtime_and_settings(tmp_path):
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
    (root / '.env').write_text('private settings')
    staged_env = tmp_path / 'staged-env'
    staged_env.write_text('new settings')
    (root / '.venv').mkdir()
    (root / '.venv' / 'python').write_text('old runtime')
    (root / '.hwmonitor-mqtt-bootstrap').write_text('old commit')
    shell = r'''
$global:state = 'Running'
$global:attempts = 0
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State=$global:state;Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Stop-ScheduledTask { param($TaskName) $global:state = 'Ready' }
function Register-ScheduledTask { param($TaskName, $Xml, [switch]$Force) }
function Start-ScheduledTask { param($TaskName) $global:attempts++; if ($global:attempts -eq 1) { if ((Get-Content -Raw (Join-Path $env:ROOT '.env')) -ne 'new settings') { throw 'new settings missing' }; throw 'injected start failure' }; if ((Get-Content -Raw (Join-Path $env:ROOT '.env')) -ne 'private settings') { throw 'old settings not restored before restart' } }
function powershell.exe { New-Item -ItemType Directory -Path (Join-Path $env:ROOT '.venv') | Out-Null; Set-Content -LiteralPath (Join-Path $env:ROOT '.venv/new-python') -Value 'new runtime'; $global:LASTEXITCODE = 0 }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40) -StagedEnv $env:STAGED_ENV; exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage), 'STAGED_ENV': str(staged_env)})
    assert result.returncode != 0
    assert 'injected start failure' in result.stdout
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'old'
    assert (root / '.venv/python').read_text() == 'old runtime'
    assert (root / '.env').read_text() == 'private settings'
    assert (root / '.hwmonitor-mqtt-bootstrap').read_text() == 'old commit'


def test_unrecognized_task_is_not_replaced(tmp_path):
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
    shell = r'''
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State='Ready';Actions=@([pscustomobject]@{Execute='other.exe';Arguments='unrelated'})} }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage)})
    assert result.returncode != 0
    assert 'unrecognized' in result.stdout.lower()
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'old'


def test_unconfirmed_previous_stop_keeps_source_and_recovery_backup(tmp_path):
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
    shell = r'''
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State='Running';Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Stop-ScheduledTask { param($TaskName) throw 'stop transport failure' }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage)})
    assert result.returncode != 0
    assert 'unconfirmed' in result.stdout.lower()
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'old'
    assert list(root.glob('source-backup-*'))


def test_success_keeps_new_source_and_commits_version(tmp_path):
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
    (root / '.env').write_text('private settings')
    (root / '.hwmonitor-mqtt-bootstrap').write_text('old commit')
    shell = r'''
$global:state = 'Ready'
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State=$global:state;Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Start-ScheduledTask { param($TaskName) $global:state = 'Running' }
function powershell.exe { $global:LASTEXITCODE = 0 }
& $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40)
'''
    result = run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage)})
    assert result.returncode == 0, result.stderr
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'new'
    assert (root / '.python-version').read_text() == 'new'
    assert (root / 'README.md').read_text() == 'new'
    assert (root / '.env').read_text() == 'private settings'
    assert (root / '.hwmonitor-mqtt-bootstrap').read_text() == 'a' * 40 + '\n'
    assert not list(root.glob('source-backup-*'))


def test_failed_recovery_retains_old_task_definition(tmp_path):
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
    shell = r'''
$global:checks = 0
function Get-ScheduledTask { param($TaskName, $ErrorAction) $global:checks++; [pscustomobject]@{State=$(if ($global:checks -eq 1) {'Ready'} else {'Running'});Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Start-ScheduledTask { param($TaskName) throw 'injected start failure' }
function Stop-ScheduledTask { param($TaskName) throw 'injected recovery failure' }
function powershell.exe { $global:LASTEXITCODE = 0 }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage)})
    assert result.returncode != 0
    assert 'recovery failed' in result.stdout.lower()
    backups = list(root.glob('source-backup-*'))
    assert len(backups) == 1
    assert (backups[0] / 'task.xml').read_text() == '<Task />'
    assert (backups[0] / 'hwmonitor_mqtt/sender.py').read_text() == 'old'


def test_partial_copy_failure_restores_original_files(tmp_path):
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
    (root / '.env').write_text('private settings')
    shell = r'''
function Get-ScheduledTask { param($TaskName, $ErrorAction) $null }
function Copy-Item {
    param($LiteralPath, $Destination, [switch]$Recurse)
    if ($LiteralPath -eq (Join-Path $env:STAGE 'scripts')) {
        New-Item -ItemType Directory -Path $Destination | Out-Null
        Set-Content -LiteralPath (Join-Path $Destination 'partial') -Value 'partial'
        throw 'injected partial copy failure'
    }
    Microsoft.PowerShell.Management\Copy-Item -LiteralPath $LiteralPath -Destination $Destination -Recurse:$Recurse
}
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage)})
    assert result.returncode != 0
    assert 'partial copy failure' in result.stdout
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'old'
    assert (root / 'scripts/windows/start_windows_sender.ps1').read_text() == 'old'
    assert (root / '.env').read_text() == 'private settings'


def test_redirected_native_progress_does_not_abort_successful_install(tmp_path):
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
    (root / '.env').write_text('private settings')
    shell = r'''
$global:state = 'Ready'
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State=$global:state;Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Start-ScheduledTask { param($TaskName) $global:state = 'Running' }
function powershell.exe { Write-Error 'download progress'; $global:LASTEXITCODE = 0 }
& $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40) *> $env:LOG
'''
    result = run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage),
                                   'LOG': str(tmp_path / 'install.log')})
    assert result.returncode == 0, result.stderr
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'new'
    assert (root / '.env').read_text() == 'private settings'


@pytest.mark.parametrize(('state', 'quote'), [('Running', '"'), ('Ready', '')])
def test_leftover_sender_processes_are_stopped_before_replacement(tmp_path, state, quote):
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
    shell = TASK_STUBS + r'''
$global:state = $env:STATE
$custom = Join-Path $env:ROOT 'custom-name.exe'
$global:extraArguments = ' -SenderExe ' + $env:QUOTE + $custom + $env:QUOTE
$module = '-m hwmonitor_mqtt.agents.agent_sender_windows'
$inside = Join-Path $env:ROOT '.venv/python.exe'
$global:processes = @(
    [pscustomobject]@{ProcessId=10;CreationDate=[datetime]::new(2026,1,1).AddSeconds(1);ParentProcessId=9;Name='python.exe';ExecutablePath=$inside;CommandLine="$inside $module"}
    [pscustomobject]@{ProcessId=11;CreationDate=[datetime]::new(2026,1,1).AddSeconds(2);ParentProcessId=10;Name='python.exe';ExecutablePath='/base/python.exe';CommandLine="`"C:\Program Files\Python311\python.exe`" $module"}
    [pscustomobject]@{ProcessId=12;CreationDate=[datetime]::new(2026,1,1).AddSeconds(3);ParentProcessId=1;Name='sender.exe';ExecutablePath=(Join-Path $env:ROOT 'package/sender.exe');CommandLine='sender.exe'}
    [pscustomobject]@{ProcessId=20;CreationDate=[datetime]::new(2026,1,1).AddSeconds(4);ParentProcessId=1;Name='python.exe';ExecutablePath='/base/python.exe';CommandLine="python $module"}
    [pscustomobject]@{ProcessId=21;CreationDate=[datetime]::new(2026,1,1).AddSeconds(5);ParentProcessId=1;Name='python.exe';ExecutablePath=($env:ROOT + '-other/python.exe');CommandLine="python $module"}
    [pscustomobject]@{ProcessId=22;CreationDate=[datetime]::new(2026,1,1).AddSeconds(6);ParentProcessId=1;Name='python.exe';ExecutablePath=$inside;CommandLine="$inside -V"}
    [pscustomobject]@{ProcessId=23;CreationDate=[datetime]::new(2026,1,1).AddSeconds(7);ParentProcessId=1;Name='python.exe';ExecutablePath=$inside;CommandLine="$inside -c `"note='hwmonitor_mqtt.agents.agent_sender_windows'`""}
    [pscustomobject]@{ProcessId=24;CreationDate=[datetime]::new(2026,1,1).AddSeconds(8);ParentProcessId=1;Name='python.exe';ExecutablePath=$inside;CommandLine="$inside $module --dump-sensors"}
    [pscustomobject]@{ProcessId=25;CreationDate=[datetime]::new(2026,1,1).AddSeconds(9);ParentProcessId=1;Name='python.exe';ExecutablePath=$inside;CommandLine="$inside -c `"pass`" $module"}
    [pscustomobject]@{ProcessId=13;CreationDate=[datetime]::new(2026,1,1).AddSeconds(10);ParentProcessId=1;Name='custom-name.exe';ExecutablePath=$custom;CommandLine="`"$custom`""}
    [pscustomobject]@{ProcessId=4;CreationDate=[datetime]::new(2026,1,1).AddSeconds(0);ParentProcessId=0;Name='System';ExecutablePath=$null;CommandLine=$null}
)
function Get-CimInstance { param($ClassName) $global:processes }
function Stop-Process { param($Id, [switch]$Force, $ErrorAction)
    if ((Get-Content -Raw (Join-Path $env:ROOT 'hwmonitor_mqtt/sender.py')) -ne 'old') { throw 'source replaced before the old sender stopped' }
    if ($Id -contains 10) { $Id = @(10) }  # the child outlives its parent for one round
    $global:processes = @($global:processes | Where-Object { $Id -notcontains $_.ProcessId }) }
& $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40)
'left:' + ($global:processes.ProcessId -join ',')
'''
    result = run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage), 'STATE': state, 'QUOTE': quote})
    assert result.returncode == 0, result.stderr
    assert 'left:20,21,22,23,24,25,4' in result.stdout
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'new'


@pytest.mark.parametrize('parent_exits', [False, True])
@pytest.mark.parametrize('state', ['Running', 'Ready'])
def test_sender_that_cannot_be_stopped_keeps_old_source(tmp_path, state, parent_exits):
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
    shell = TASK_STUBS + r'''
$global:state = $env:STATE
$module = '-m hwmonitor_mqtt.agents.agent_sender_windows'
$inside = Join-Path $env:ROOT '.venv/python.exe'
$global:processes = @(
    [pscustomobject]@{ProcessId=10;CreationDate=[datetime]::new(2026,1,1);ParentProcessId=9;Name='python.exe';ExecutablePath=$inside;CommandLine="$inside $module"}
    [pscustomobject]@{ProcessId=11;CreationDate=[datetime]::new(2026,1,2);ParentProcessId=10;Name='python.exe';ExecutablePath='/base/python.exe';CommandLine="python $module"}
)
function Get-CimInstance { param($ClassName) $global:processes }
function Stop-Process { param($Id, [switch]$Force, $ErrorAction) if ($env:PARENT_EXITS -eq 'True') { $global:processes = @($global:processes | Where-Object { $_.ProcessId -ne 10 }) } }
function Start-Sleep { param($Milliseconds) }
function Start-ScheduledTask { param($TaskName) Write-Output 'task restarted' }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage), 'PARENT_EXITS': str(parent_exits), 'STATE': state})
    assert result.returncode != 0
    assert 'Previous sender process did not stop' in result.stdout
    assert 'task restarted' not in result.stdout
    # With an idle task nothing has changed yet, so there is nothing to keep a backup for.
    assert bool(list(root.glob('source-backup-*'))) == (state == 'Running')
    assert (root / 'hwmonitor_mqtt/sender.py').read_text() == 'old'


def test_reused_pid_is_not_stopped(tmp_path):
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
    shell = TASK_STUBS + r'''
$global:state = 'Running'
$global:stops = 0
$global:processes = @([pscustomobject]@{ProcessId=12;CreationDate=[datetime]::new(2026,1,1);ParentProcessId=1;Name='sender.exe';ExecutablePath=(Join-Path $env:ROOT 'package/sender.exe');CommandLine='sender.exe'})
function Get-CimInstance { param($ClassName) $global:processes }
function Stop-Process { param($Id, [switch]$Force, $ErrorAction) $global:stops++; $global:processes = @([pscustomobject]@{ProcessId=12;CreationDate=[datetime]::new(2026,1,2);ParentProcessId=1;Name='other.exe';ExecutablePath='/other.exe';CommandLine='other'}) }
& $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40)
"stops:$($global:stops)"
'''
    result = run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage)})
    assert result.returncode == 0, result.stderr
    assert 'stops:1' in result.stdout


@pytest.mark.skipif(sys.platform != 'win32', reason='needs real Windows processes')
def test_real_orphaned_sender_is_stopped(tmp_path):
    tmp_path = Path(os.path.realpath(tmp_path))
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    source_tree(root, 'old')
    source_tree(stage, 'new')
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
        shell = TASK_STUBS + r'''
$global:state = 'Running'
& $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedSource $env:STAGE -Source ('a' * 40)
'''
        result = run_pwsh(shell, env={'ACTIVATOR': str(ACTIVATOR), 'ROOT': str(root), 'STAGE': str(stage)})
        assert result.returncode == 0, result.stderr
        sender.wait(timeout=5)
        last = beat.read_text()
        time.sleep(1)
        assert beat.read_text() == last
    finally:
        sender.kill()
