import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from _pwsh import run_pwsh as _run_pwsh


def run_pwsh(script, env=None):
    mocks = r"""
function Get-ItemProperty { param($LiteralPath, $ErrorAction) [pscustomobject]@{Installed=1; Version='v14.44.35211.0'} }
function Get-Item { param($LiteralPath, $ErrorAction, [switch]$Force) if ($LiteralPath -match 'System32[\\/](mfc140u|vcruntime140|vcruntime140_1)\.dll$') { return [pscustomobject]@{VersionInfo=[pscustomobject]@{FileVersion='14.44.35211.0'}} }; Microsoft.PowerShell.Management\Get-Item -LiteralPath $LiteralPath -Force:$Force }
"""
    if sys.platform != 'win32':
        mocks += 'function Get-CimInstance { param($ClassName, $Filter) }\n'
    return _run_pwsh(mocks + script, env={**(env or {}), 'WINDIR': os.environ.get('WINDIR', '/tmp')})


def test_start_failure_restores_previous_package_and_settings(tmp_path):
    root = tmp_path / "installed"
    old = root / "package"
    old.mkdir(parents=True)
    (old / "sender.exe").write_text("old")
    (root / ".env").write_text("BROKER_HOST=preserved\n")
    stage = tmp_path / "stage"
    scripts = stage / "scripts/windows"
    scripts.mkdir(parents=True)
    (stage / "sender.exe").write_text("new")
    (scripts / "install_windows_sender_task.ps1").write_text('param($ProjectRoot, $SenderExe, [switch]$AtStartup)\n')
    script = Path(__file__).resolve().parents[1] / "scripts/windows/activate_sender_package.ps1"
    shell = r'''
$global:state = 'Running'
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State=$global:state;Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Stop-ScheduledTask { param($TaskName) $global:state = 'Ready' }
function Register-ScheduledTask { param($TaskName, $Xml, [switch]$Force) }
$global:attempts = 0
function Start-ScheduledTask { param($TaskName) $global:attempts++; if ($global:attempts -eq 1) { throw 'injected start failure' } }
function powershell.exe { $global:LASTEXITCODE = 0 }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={"ACTIVATOR": str(script), "ROOT": str(root), "STAGE": str(stage)})
    assert result.returncode != 0
    assert "injected start failure" in result.stdout
    assert (old / "sender.exe").read_text() == "old"
    assert (root / ".env").read_text() == "BROKER_HOST=preserved\n"


def test_public_bootstrap_does_not_download_private_source():
    source = (Path(__file__).resolve().parents[1] / "bootstrap.ps1").read_text()
    assert "api.github.com/repos/KarlSideProjects/hwmonitor-mqtt-releases/releases/latest" in source
    assert "github.com/KarlSideProjects/hwmonitor-mqtt/archive/" not in source


def test_sender_that_exits_after_initial_running_rolls_back(tmp_path):
    root = tmp_path / "installed"
    old = root / "package"
    old.mkdir(parents=True)
    (old / "sender.exe").write_text("old")
    stage = tmp_path / "stage"
    scripts = stage / "scripts/windows"
    scripts.mkdir(parents=True)
    (stage / "sender.exe").write_text("new")
    (scripts / "install_windows_sender_task.ps1").write_text('param($ProjectRoot, $SenderExe, [switch]$AtStartup)\n')
    script = Path(__file__).resolve().parents[1] / "scripts/windows/activate_sender_package.ps1"
    shell = r'''
$global:state = 'Running'
$global:newChecks = 0
function Get-ScheduledTask { param($TaskName, $ErrorAction) if ($global:state -eq 'New') { $global:newChecks++; return [pscustomobject]@{State= $(if ($global:newChecks -eq 1) {'Running'} else {'Ready'});Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }; [pscustomobject]@{State=$global:state;Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Stop-ScheduledTask { param($TaskName) $global:state = 'Ready' }
function Register-ScheduledTask { param($TaskName, $Xml, [switch]$Force) }
function Start-ScheduledTask { param($TaskName) $global:state = 'New' }
function Start-Sleep { param($Milliseconds) }
function powershell.exe { $global:LASTEXITCODE = 0 }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={"ACTIVATOR": str(script), "ROOT": str(root), "STAGE": str(stage)})
    assert result.returncode != 0
    assert "stopped during startup" in result.stdout
    assert (old / "sender.exe").read_text() == "old"


def test_task_installer_nonzero_restores_previous_package(tmp_path):
    root = tmp_path / "installed"
    old = root / "package"
    old.mkdir(parents=True)
    (old / "sender.exe").write_text("old")
    stage = tmp_path / "stage"
    scripts = stage / "scripts/windows"
    scripts.mkdir(parents=True)
    (stage / "sender.exe").write_text("new")
    (scripts / "install_windows_sender_task.ps1").write_text('exit 23\n')
    script = Path(__file__).resolve().parents[1] / "scripts/windows/activate_sender_package.ps1"
    shell = r'''
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State='Ready';Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Stop-ScheduledTask { param($TaskName) }
function Register-ScheduledTask { param($TaskName, $Xml, [switch]$Force) }
function powershell.exe { $global:LASTEXITCODE = 23 }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={"ACTIVATOR": str(script), "ROOT": str(root), "STAGE": str(stage)})
    assert result.returncode != 0
    assert "exit code 23" in result.stdout
    assert (old / "sender.exe").read_text() == "old"


def test_bootstrap_checks_release_asset_against_its_checksum(tmp_path):
    import hashlib

    asset = tmp_path / "sender-windows-x64.zip"
    asset.write_bytes(b"downloaded bytes")
    digest = hashlib.sha256(asset.read_bytes()).hexdigest()
    (tmp_path / "sender-windows-x64.zip.sha256").write_text(f"{digest}  sender-windows-x64.zip\n")
    download = tmp_path / "download"
    download.mkdir()
    source = (Path(__file__).resolve().parents[1] / "bootstrap.ps1").read_text()
    functions = source[source.index("    function Download-ReleaseAsset"):source.index("    $versionPath")]
    shell = r'''
$release = @{assets = @(@{name='sender-windows-x64.zip'}, @{name='sender-windows-x64.zip.sha256'})}
$base = 'https://example.invalid/release'
$temp = $env:DOWNLOAD_DIR
function Invoke-WebRequest { param([switch]$UseBasicParsing, $Uri, $OutFile) Copy-Item -LiteralPath (Join-Path $env:ASSET_DIR (Split-Path $Uri -Leaf)) -Destination $OutFile }
''' + functions + r'''
$result = Download-VerifiedAsset 'sender-windows-x64.zip'
Write-Output $result.Sha256
'''
    result = run_pwsh(shell, env={"ASSET_DIR": str(tmp_path), "DOWNLOAD_DIR": str(download)})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == digest
    asset.write_bytes(b"changed bytes")
    result = run_pwsh(shell, env={"ASSET_DIR": str(tmp_path), "DOWNLOAD_DIR": str(download)})
    assert result.returncode != 0
    assert "mismatch" in result.stderr.lower()


def test_failed_rollback_preserves_backup_and_reports_original_error(tmp_path):
    root = tmp_path / "installed"
    old = root / "package"
    old.mkdir(parents=True)
    (old / "sender.exe").write_text("old")
    stage = tmp_path / "stage"
    scripts = stage / "scripts/windows"
    scripts.mkdir(parents=True)
    (stage / "sender.exe").write_text("new")
    (scripts / "install_windows_sender_task.ps1").write_text('param($ProjectRoot, $SenderExe, [switch]$AtStartup)\n')
    script = Path(__file__).resolve().parents[1] / "scripts/windows/activate_sender_package.ps1"
    shell = r'''
$global:checks = 0
function Get-ScheduledTask { param($TaskName, $ErrorAction) $global:checks++; [pscustomobject]@{State= $(if ($global:checks -eq 1) {'Ready'} else {'Running'});Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Stop-ScheduledTask { param($TaskName) throw 'injected rollback stop failure' }
function Start-ScheduledTask { param($TaskName) throw 'injected start failure' }
function powershell.exe { $global:LASTEXITCODE = 0 }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={"ACTIVATOR": str(script), "ROOT": str(root), "STAGE": str(stage)})
    assert result.returncode != 0
    assert "injected start failure" in result.stdout
    assert "injected rollback stop failure" in result.stdout
    backups = list(root.glob("package-backup-*/sender.exe"))
    assert len(backups) == 1 and backups[0].read_text() == "old"
    recovery = list(root.glob("task-recovery-*.xml"))
    assert len(recovery) == 1 and recovery[0].read_text() == "<Task />"


def test_privileged_install_rejects_untrusted_write_access(tmp_path):
    source = (Path(__file__).resolve().parents[1] / "bootstrap.ps1").read_text()
    assert "function Assert-TrustedItem" in source
    functions = source[source.index("function Assert-TrustedItem"):source.index("# End trusted path checks")]
    shell = r'''
$trustedSids = @('S-1-5-18', 'S-1-5-32-544')
function Get-Item { param($LiteralPath, [switch]$Force) [pscustomobject]@{Attributes=[IO.FileAttributes]::Directory} }
function Get-Acl { param($LiteralPath)
    $acl = [pscustomobject]@{}
    $acl | Add-Member ScriptMethod GetOwner { param($type) [pscustomobject]@{Value='S-1-5-18'} }
    $acl | Add-Member ScriptMethod GetAccessRules { param($a,$b,$type) @([pscustomobject]@{IdentityReference=[pscustomobject]@{Value='S-1-5-21-123'}; AccessControlType='Allow'; FileSystemRights=[Security.AccessControl.FileSystemRights]::WriteData; IsInherited=$true; PropagationFlags=[Security.AccessControl.PropagationFlags]::None}) }
    return $acl
}
''' + functions + r'''
Assert-TrustedItem $env:ITEM $false
'''
    result = run_pwsh(shell, env={"ITEM": str(tmp_path)})
    assert result.returncode != 0
    assert "untrusted" in result.stderr.lower()


def test_privileged_install_rejects_reparse_path(tmp_path):
    source = (Path(__file__).resolve().parents[1] / "bootstrap.ps1").read_text()
    functions = source[source.index("function Assert-TrustedItem"):source.index("# End trusted path checks")]
    shell = r'''
$trustedSids = @('S-1-5-18', 'S-1-5-32-544')
function Get-Item { param($LiteralPath, [switch]$Force) [pscustomobject]@{Attributes=[IO.FileAttributes]::ReparsePoint} }
''' + functions + r'''
Assert-TrustedItem $env:ITEM $false
'''
    result = run_pwsh(shell, env={"ITEM": str(tmp_path)})
    assert result.returncode != 0
    assert "reparse" in result.stderr.lower()


def test_running_task_that_does_not_stop_keeps_old_package(tmp_path):
    root = tmp_path / "installed"
    old = root / "package"
    old.mkdir(parents=True)
    (old / "sender.exe").write_text("old")
    stage = tmp_path / "stage"
    scripts = stage / "scripts/windows"
    scripts.mkdir(parents=True)
    (stage / "sender.exe").write_text("new")
    (scripts / "install_windows_sender_task.ps1").write_text('param($ProjectRoot, $SenderExe, [switch]$AtStartup)\n')
    script = Path(__file__).resolve().parents[1] / "scripts/windows/activate_sender_package.ps1"
    shell = r'''
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State='Running';Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Stop-ScheduledTask { param($TaskName) }
function Register-ScheduledTask { param($TaskName, $Xml, [switch]$Force) }
function Start-ScheduledTask { param($TaskName) throw 'should not start' }
function Start-Sleep { param($Milliseconds) }
function powershell.exe { $global:LASTEXITCODE = 0 }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={"ACTIVATOR": str(script), "ROOT": str(root), "STAGE": str(stage)})
    assert result.returncode != 0
    assert "did not stop" in result.stdout
    assert (old / "sender.exe").read_text() == "old"
    assert (stage / "sender.exe").read_text() == "new"


def test_bootstrap_requires_confirmed_version_and_source_identity():
    source = (Path(__file__).resolve().parents[1] / "bootstrap.ps1").read_text()
    check = next(line.strip() for line in source.splitlines() if line.strip().startswith("if ($version.version -isnot"))
    script = "$tag = $env:TAG; $version = @{ version = $env:VERSION; source = $env:SOURCE }; " + check
    valid = run_pwsh(script, env={"TAG": "v1.2.3", "VERSION": "1.2.3", "SOURCE": "a" * 40})
    assert valid.returncode == 0, valid.stderr
    mismatch = run_pwsh(script, env={"TAG": "v1.2.3", "VERSION": "1.2.4", "SOURCE": "a" * 40})
    assert mismatch.returncode != 0
    invalid_source = run_pwsh(script, env={"TAG": "v1.2.3", "VERSION": "1.2.3", "SOURCE": "A" * 40})
    assert invalid_source.returncode != 0


def test_failed_first_activation_leaves_settings_and_is_recognized_for_retry(tmp_path):
    root = tmp_path / "installed"
    root.mkdir()
    (root / ".hwmonitor-mqtt-bootstrap-pending").write_text("")
    (root / ".env").write_text("BROKER_HOST=preserved\n")
    stage = tmp_path / "stage"
    scripts = stage / "scripts/windows"
    scripts.mkdir(parents=True)
    (stage / "sender.exe").write_text("new")
    (scripts / "install_windows_sender_task.ps1").write_text('param($ProjectRoot, $SenderExe, [switch]$AtStartup)\n')
    repo = Path(__file__).resolve().parents[1]
    source = (repo / "bootstrap.ps1").read_text()
    guard = source[source.index("if (Test-Path $root) {"):source.index("New-Item -ItemType Directory -Path $temp")]
    shell = r'''
function Get-ScheduledTask { param($TaskName, $ErrorAction) $null }
function Stop-ScheduledTask { param($TaskName) }
function Start-ScheduledTask { param($TaskName) throw 'injected first start failure' }
function Unregister-ScheduledTask { param($TaskName, [switch]$Confirm, $ErrorAction) }
function powershell.exe { $global:LASTEXITCODE = 0 }
function Assert-TrustedItem { param($Path, $Ancestor) }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40) } catch { }
$root = $env:ROOT
''' + guard + "\nWrite-Output 'retry recognized'\n"
    result = run_pwsh(shell, env={"ACTIVATOR": str(repo / "scripts/windows/activate_sender_package.ps1"), "ROOT": str(root), "STAGE": str(stage)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "retry recognized" in result.stdout
    assert (root / ".env").read_text() == "BROKER_HOST=preserved\n"
    assert not (root / "package").exists()


def test_secret_acl_rejects_untrusted_read_and_accepts_restricted_access(tmp_path):
    secret = tmp_path / ".env"
    secret.write_text("MQTT_PASS=preserved\n")
    source = (Path(__file__).resolve().parents[1] / "bootstrap.ps1").read_text()
    functions = source[source.index("function Assert-TrustedItem"):source.index("# End trusted path checks")]
    shell = r'''
$trustedSids = @('S-1-5-18', 'S-1-5-32-544')
function Get-Item { param($LiteralPath, [switch]$Force) [pscustomobject]@{Attributes=[IO.FileAttributes]::Normal} }
function Get-Acl { param($LiteralPath)
    $acl = [pscustomobject]@{}
    $acl | Add-Member ScriptMethod GetOwner { param($type) [pscustomobject]@{Value='S-1-5-18'} }
    $acl | Add-Member ScriptMethod GetAccessRules { param($a,$b,$type) @([pscustomobject]@{IdentityReference=[pscustomobject]@{Value=$env:SID}; AccessControlType='Allow'; FileSystemRights=[Security.AccessControl.FileSystemRights]::ReadData}) }
    return $acl
}
''' + functions + r'''
Assert-TrustedItem $env:ITEM $false $true
'''
    broad = run_pwsh(shell, env={"ITEM": str(secret), "SID": "S-1-1-0"})
    assert broad.returncode != 0
    assert "untrusted" in broad.stderr.lower()
    restricted = run_pwsh(shell, env={"ITEM": str(secret), "SID": "S-1-5-18"})
    assert restricted.returncode == 0, restricted.stderr
    assert secret.read_text() == "MQTT_PASS=preserved\n"


def test_ancestor_inherit_only_permission_is_not_effective_on_ancestor(tmp_path):
    source = (Path(__file__).resolve().parents[1] / "bootstrap.ps1").read_text()
    functions = source[source.index("function Assert-TrustedItem"):source.index("# End trusted path checks")]
    shell = r'''
$trustedSids = @('S-1-5-18', 'S-1-5-32-544')
function Get-Item { param($LiteralPath, [switch]$Force) [pscustomobject]@{Attributes=[IO.FileAttributes]::Directory} }
function Get-Acl { param($LiteralPath)
    $acl = [pscustomobject]@{}
    $acl | Add-Member ScriptMethod GetOwner { param($type) [pscustomobject]@{Value='S-1-5-18'} }
    $acl | Add-Member ScriptMethod GetAccessRules { param($a,$b,$type) @([pscustomobject]@{IdentityReference=[pscustomobject]@{Value='S-1-1-0'}; AccessControlType='Allow'; FileSystemRights=[Security.AccessControl.FileSystemRights]::Modify; PropagationFlags=[Security.AccessControl.PropagationFlags]::InheritOnly}) }
    return $acl
}
''' + functions + r'''
Assert-TrustedItem $env:ITEM $true
'''
    result = run_pwsh(shell, env={"ITEM": str(tmp_path)})
    assert result.returncode == 0, result.stderr


def test_unrecognized_task_is_not_stopped_or_replaced(tmp_path):
    root = tmp_path / "installed"
    old = root / "package"
    old.mkdir(parents=True)
    (old / "sender.exe").write_text("old")
    stage = tmp_path / "stage"
    scripts = stage / "scripts/windows"
    scripts.mkdir(parents=True)
    (stage / "sender.exe").write_text("new")
    (scripts / "install_windows_sender_task.ps1").write_text('param($ProjectRoot, $SenderExe, [switch]$AtStartup)\n')
    script = Path(__file__).resolve().parents[1] / "scripts/windows/activate_sender_package.ps1"
    shell = r'''
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State='Running';Actions=@([pscustomobject]@{Execute='other.exe';Arguments=''})} }
function Stop-ScheduledTask { param($TaskName) throw 'unexpected stop' }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={"ACTIVATOR": str(script), "ROOT": str(root), "STAGE": str(stage)})
    assert result.returncode != 0
    assert "unrecognized" in result.stdout.lower()
    assert (old / "sender.exe").read_text() == "old"
    assert (stage / "sender.exe").read_text() == "new"


def test_secret_acl_rejects_unmapped_generic_read(tmp_path):
    source = (Path(__file__).resolve().parents[1] / "bootstrap.ps1").read_text()
    functions = source[source.index("function Assert-TrustedItem"):source.index("# End trusted path checks")]
    shell = r'''
$trustedSids = @('S-1-5-18', 'S-1-5-32-544')
function Get-Item { param($LiteralPath, [switch]$Force) [pscustomobject]@{Attributes=[IO.FileAttributes]::Normal} }
function Get-Acl { param($LiteralPath)
    $acl = [pscustomobject]@{}
    $acl | Add-Member ScriptMethod GetOwner { param($type) [pscustomobject]@{Value='S-1-5-18'} }
    $acl | Add-Member ScriptMethod GetAccessRules { param($a,$b,$type) @([pscustomobject]@{IdentityReference=[pscustomobject]@{Value='S-1-1-0'}; AccessControlType='Allow'; FileSystemRights=[int]::MinValue}) }
    return $acl
}
''' + functions + r'''
Assert-TrustedItem $env:ITEM $false $true
'''
    result = run_pwsh(shell, env={"ITEM": str(tmp_path)})
    assert result.returncode != 0
    assert "untrusted" in result.stderr.lower()


def test_bootstrap_stages_on_same_volume_as_installation(tmp_path):
    source = (Path(__file__).resolve().parents[1] / "bootstrap.ps1").read_text()
    declarations = "\n".join(line for line in source.splitlines() if line.startswith("$root =") or line.startswith("$temp ="))
    result = run_pwsh(declarations + '; Write-Output $root; Write-Output $temp', env={"ProgramData": str(tmp_path / "programdata"), "TEMP": str(tmp_path / "other-volume")})
    assert result.returncode == 0, result.stderr
    root, stage = result.stdout.splitlines()
    assert Path(root).parent == Path(stage).parent


def test_successful_activation_commits_source_marker_with_new_package(tmp_path):
    root = tmp_path / "installed"
    old = root / "package"
    old.mkdir(parents=True)
    (old / "sender.exe").write_text("old")
    (root / ".hwmonitor-mqtt-bootstrap").write_text("old-source\n")
    stage = tmp_path / "stage"
    scripts = stage / "scripts/windows"
    scripts.mkdir(parents=True)
    (stage / "sender.exe").write_text("new")
    (scripts / "install_windows_sender_task.ps1").write_text('param($ProjectRoot, $SenderExe, [switch]$AtStartup)\n')
    script = Path(__file__).resolve().parents[1] / "scripts/windows/activate_sender_package.ps1"
    shell = r'''
$global:state = 'Ready'
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State=$global:state;Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Start-ScheduledTask { param($TaskName) $global:state = 'Running' }
function Start-Sleep { param($Milliseconds) }
function powershell.exe { $global:LASTEXITCODE = 0 }
& $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40)
'''
    result = run_pwsh(shell, env={"ACTIVATOR": str(script), "ROOT": str(root), "STAGE": str(stage)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert (root / ".hwmonitor-mqtt-bootstrap").read_text() == "a" * 40 + "\n"
    assert (root / "package/sender.exe").read_text() == "new"


def test_late_completed_stop_restarts_previous_sender(tmp_path):
    root = tmp_path / 'installed'
    old = root / 'package'
    old.mkdir(parents=True)
    (old / 'sender.exe').write_text('old')
    stage = tmp_path / 'stage'
    scripts = stage / 'scripts/windows'
    scripts.mkdir(parents=True)
    (stage / 'sender.exe').write_text('new')
    (scripts / 'install_windows_sender_task.ps1').write_text('')
    script = Path(__file__).resolve().parents[1] / 'scripts/windows/activate_sender_package.ps1'
    shell = r'''
$global:checks = 0
function Get-ScheduledTask { param($TaskName, $ErrorAction) $global:checks++; [pscustomobject]@{State=$(if ($global:checks -le 21) {'Running'} else {'Ready'});Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Stop-ScheduledTask { param($TaskName) }
function Start-ScheduledTask { param($TaskName) [IO.File]::WriteAllText((Join-Path $env:ROOT 'restarted'), 'yes') }
function Start-Sleep { param($Milliseconds) }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
'''
    result = run_pwsh(shell, env={'ACTIVATOR': str(script), 'ROOT': str(root), 'STAGE': str(stage)})
    assert result.returncode != 0
    assert 'did not stop' in result.stdout
    assert (root / 'restarted').read_text() == 'yes'
    assert (old / 'sender.exe').read_text() == 'old'


def test_settings_write_failure_cleans_partial_and_retry_succeeds(tmp_path):
    source = (Path(__file__).resolve().parents[1] / 'bootstrap.ps1').read_text()
    start = source.index("        $envTemp = Join-Path $root ('.env-'")
    end = source.index('        Remove-Variable password, securePassword', start)
    block = source[start:end]
    acl_start = block.index('            $acl = ')
    acl_end = block.index('            [IO.File]::WriteAllText', acl_start)
    block = block[:acl_start] + block[acl_end:]
    write = '            [IO.File]::WriteAllText($envTemp, $content + "`n", [Text.UTF8Encoding]::new($false))'
    assert write in block
    failure = block.replace(write, "            [IO.File]::WriteAllText($envTemp, 'partial'); throw 'injected settings write failure'")
    prelude = "$root = $env:ROOT; $envFile = Join-Path $root '.env'; $content = 'BROKER_HOST=preserved'\n"
    result = run_pwsh(prelude + failure, env={'ROOT': str(tmp_path)})
    assert result.returncode != 0
    assert not (tmp_path / '.env').exists()
    assert not list(tmp_path.glob('.env-*'))
    result = run_pwsh(prelude + block + '\nexit 0', env={'ROOT': str(tmp_path)})
    assert result.returncode == 0, result.stderr
    assert (tmp_path / '.env').read_text() == 'BROKER_HOST=preserved\n'
    result = run_pwsh(prelude.replace('preserved', 'replacement') + block, env={'ROOT': str(tmp_path)})
    assert result.returncode != 0
    assert (tmp_path / '.env').read_text() == 'BROKER_HOST=preserved\n'
    assert not list(tmp_path.glob('.env-*'))


def test_missing_vc_runtime_fails_before_replacing_existing_sender(tmp_path):
    root = tmp_path / 'installed'
    old = root / 'package'
    old.mkdir(parents=True)
    (old / 'sender.exe').write_bytes(b'old')
    stage = tmp_path / 'stage'
    (stage / 'scripts/windows').mkdir(parents=True)
    (stage / 'sender.exe').write_bytes(b'new')
    (stage / 'scripts/windows/install_windows_sender_task.ps1').write_text('')
    script = Path(__file__).resolve().parents[1] / 'scripts/windows/activate_sender_package.ps1'
    result = _run_pwsh(r'''
function Get-ItemProperty { param($LiteralPath, $ErrorAction) return $null }
function Get-ScheduledTask { throw 'task must not be touched' }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40); exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
''', env={'ACTIVATOR': str(script), 'ROOT': str(root), 'STAGE': str(stage)})
    assert result.returncode != 0
    assert 'Visual C++' in result.stdout
    assert 'https://aka.ms/vc14/vc_redist.x64.exe' in result.stdout
    assert (old / 'sender.exe').read_bytes() == b'old'
    assert (stage / 'sender.exe').read_bytes() == b'new'


def test_outdated_or_incomplete_vc_runtime_fails_without_modification(tmp_path):
    stage = tmp_path / 'stage'
    (stage / 'scripts/windows').mkdir(parents=True)
    (stage / 'sender.exe').write_bytes(b'new')
    (stage / 'scripts/windows/install_windows_sender_task.ps1').write_text('')
    script = Path(__file__).resolve().parents[1] / 'scripts/windows/activate_sender_package.ps1'
    for version, file_version in [('v14.44.35210.0', '14.44.35211.0'), ('v14.44.35211.0', '14.44.35111.0')]:
        result = _run_pwsh(r'''
function Get-ItemProperty { param($LiteralPath, $ErrorAction) [pscustomobject]@{Installed=1;Version=$env:REG_VERSION} }
function Get-Item { param($LiteralPath, $ErrorAction) [pscustomobject]@{VersionInfo=[pscustomobject]@{FileVersion=$env:FILE_VERSION}} }
function Get-ScheduledTask { throw 'task must not be touched' }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40) -CheckPrerequisitesOnly; exit 0 } catch { Write-Output $_.Exception.Message; exit 1 }
''', env={'ACTIVATOR': str(script), 'ROOT': str(tmp_path / 'not-created'), 'STAGE': str(stage), 'REG_VERSION': version, 'FILE_VERSION': file_version, 'WINDIR': os.environ.get('WINDIR', '/tmp')})
        assert result.returncode != 0
        assert 'Visual C++' in result.stdout
        assert not (tmp_path / 'not-created').exists()


ACTIVATOR = Path(__file__).resolve().parents[1] / 'scripts/windows/activate_sender_package.ps1'


def package_trees(tmp_path):
    root, stage = tmp_path / 'root', tmp_path / 'stage'
    (root / 'package').mkdir(parents=True)
    (root / 'package/sender.exe').write_text('old')
    (stage / 'scripts/windows').mkdir(parents=True)
    (stage / 'sender.exe').write_text('new')
    (stage / 'scripts/windows/install_windows_sender_task.ps1').write_text('')
    return root, stage


PROCESS_STUBS = r'''
$global:state = $env:STATE
$global:processes = @([pscustomobject]@{ProcessId=42;CreationDate=[datetime]::new(2026,1,1);Name='sender.exe';ExecutablePath=(Join-Path $env:ROOT 'package/sender.exe');CommandLine='sender.exe'},
    [pscustomobject]@{ProcessId=43;CreationDate=[datetime]::new(2026,1,1);Name='sender.exe';ExecutablePath=($env:ROOT + '-other/sender.exe');CommandLine='sender.exe'})
function Get-CimInstance { param($ClassName, $Filter) if ($Filter) { $id = [int]($Filter -replace '\D', ''); return @($global:processes | Where-Object { $_.ProcessId -eq $id }) }; $global:processes }
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State=$global:state;Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function Stop-ScheduledTask { param($TaskName) $global:state = 'Ready' }
function Register-ScheduledTask { param($TaskName, $Xml, [switch]$Force) }
function Start-ScheduledTask { param($TaskName) Write-Output 'restarted'; $global:state = 'Running' }
function Start-Sleep { param($Milliseconds) }
'''


@pytest.mark.parametrize('state', ['Running', 'Ready'])
def test_leftover_stopped_before_swap_and_outside_untouched(tmp_path, state):
    root, stage = package_trees(tmp_path)
    shell = PROCESS_STUBS + r'''
function Stop-Process { param($Id, [switch]$Force, $ErrorAction)
    if ((Get-Content -Raw (Join-Path $env:ROOT 'package/sender.exe')) -ne 'old') { throw 'swapped before stop' }
    if ($Id -ne 42) { throw 'outside process stopped' }
    $global:processes = @($global:processes | Where-Object { $Id -notcontains $_.ProcessId }) }
function powershell.exe { $global:LASTEXITCODE = 23 }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40) } catch { Write-Output $_.Exception.Message }
'left:' + ($global:processes.ProcessId -join ',')
'''
    result = run_pwsh(shell, env={'ROOT': str(root), 'STAGE': str(stage), 'ACTIVATOR': str(ACTIVATOR), 'STATE': state})
    assert result.returncode == 0, result.stderr
    assert 'exit code 23' in result.stdout and 'left:43' in result.stdout
    assert (root / 'package/sender.exe').read_text() == 'old'


@pytest.mark.parametrize('state', ['Running', 'Ready'])
def test_unstoppable_leftover_aborts_without_swap_or_restart(tmp_path, state):
    root, stage = package_trees(tmp_path)
    shell = PROCESS_STUBS + r'''
function Stop-Process { param($Id, [switch]$Force, $ErrorAction) }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40) } catch { Write-Output $_.Exception.Message }
'''
    result = run_pwsh(shell, env={'ROOT': str(root), 'STAGE': str(stage), 'ACTIVATOR': str(ACTIVATOR), 'STATE': state})
    assert 'Previous sender process did not stop' in result.stdout
    assert 'restarted' not in result.stdout
    assert (root / 'package/sender.exe').read_text() == 'old'
    assert (stage / 'sender.exe').read_text() == 'new'


def test_rollback_stops_new_leftover_before_restore_and_restart(tmp_path):
    root, stage = package_trees(tmp_path)
    shell = PROCESS_STUBS + r'''
$global:processes = @()
function Stop-Process { param($Id, [switch]$Force, $ErrorAction) if ((Get-Content -Raw (Join-Path $env:ROOT 'package/sender.exe')) -ne 'new') { throw 'restored too soon' }; $global:processes = @() }
function powershell.exe { $global:processes = @([pscustomobject]@{ProcessId=42;CreationDate=[datetime]::new(2026,1,1);Name='sender.exe';ExecutablePath=(Join-Path $env:ROOT 'package/sender.exe');CommandLine='sender.exe'}); $global:LASTEXITCODE = 23 }
function Start-ScheduledTask { param($TaskName) if ($global:processes.Count) { throw 'restarted while sender remains' }; Write-Output 'restarted' }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40) } catch { Write-Output $_.Exception.Message }
'''
    result = run_pwsh(shell, env={'ROOT': str(root), 'STAGE': str(stage), 'ACTIVATOR': str(ACTIVATOR), 'STATE': 'Running'})
    assert 'exit code 23' in result.stdout and 'restarted' in result.stdout.splitlines()
    assert 'Rollback failed' not in result.stdout
    assert (root / 'package/sender.exe').read_text() == 'old'


def test_reused_pid_is_not_stopped(tmp_path):
    root, stage = package_trees(tmp_path)
    shell = PROCESS_STUBS + r'''
$global:stops = 0
function Stop-Process { param($Id, [switch]$Force, $ErrorAction) $global:stops++; $global:processes = @([pscustomobject]@{ProcessId=42;CreationDate=[datetime]::new(2026,1,2);ParentProcessId=1;Name='other.exe';ExecutablePath='/other.exe';CommandLine='other'}) }
function powershell.exe { $global:LASTEXITCODE = 23 }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40) } catch { Write-Output $_.Exception.Message }
"stops:$($global:stops)"
'''
    result = run_pwsh(shell, env={'ROOT': str(root), 'STAGE': str(stage), 'ACTIVATOR': str(ACTIVATOR), 'STATE': 'Ready'})
    assert 'exit code 23' in result.stdout and 'stops:1' in result.stdout


@pytest.mark.skipif(sys.platform != 'win32', reason='needs real Windows processes')
def test_real_sender_process_is_stopped(tmp_path):
    import shutil

    root, stage = package_trees(Path(os.path.realpath(tmp_path)))
    executable = root / 'package/sender.exe'
    shutil.copyfile(os.environ['COMSPEC'], executable)
    process = subprocess.Popen([str(executable), '/c', 'pause'], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        time.sleep(1)
        assert process.poll() is None
        shell = PROCESS_STUBS.split('$global:processes =')[0] + r'''
function Get-ScheduledTask { param($TaskName, $ErrorAction) [pscustomobject]@{State='Ready';Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Export-ScheduledTask { param($TaskName) '<Task />' }
function powershell.exe { $global:LASTEXITCODE = 23 }
function Register-ScheduledTask { param($TaskName, $Xml, [switch]$Force) }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40) } catch { Write-Output $_.Exception.Message }
'''
        result = run_pwsh(shell, env={'ROOT': str(root), 'STAGE': str(stage), 'ACTIVATOR': str(ACTIVATOR), 'STATE': 'Ready'})
        assert 'exit code 23' in result.stdout, result.stderr + result.stdout
        process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_rollback_unstoppable_sender_preserves_backup_and_does_not_restart(tmp_path):
    root, stage = package_trees(tmp_path)
    shell = PROCESS_STUBS + r'''
$global:processes = @()
function Stop-Process { param($Id, [switch]$Force, $ErrorAction) }
function powershell.exe { $global:processes = @([pscustomobject]@{ProcessId=42;CreationDate=[datetime]::new(2026,1,1);Name='sender.exe';ExecutablePath=(Join-Path $env:ROOT 'package/sender.exe');CommandLine='sender.exe'}); $global:LASTEXITCODE = 23 }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40) } catch { Write-Output $_.Exception.Message }
'''
    result = run_pwsh(shell, env={'ROOT': str(root), 'STAGE': str(stage), 'ACTIVATOR': str(ACTIVATOR), 'STATE': 'Running'})
    assert 'Rollback failed' in result.stdout and 'Previous sender process did not stop' in result.stdout
    assert 'restarted' not in result.stdout
    assert (root / 'package/sender.exe').read_text() == 'new'
    assert [p.read_text() for p in root.glob('package-backup-*/sender.exe')] == ['old']


def test_late_stop_does_not_restart_while_sender_remains(tmp_path):
    root, stage = package_trees(tmp_path)
    shell = PROCESS_STUBS + r'''
$global:checks = 0
function Get-ScheduledTask { param($TaskName, $ErrorAction) $global:checks++; [pscustomobject]@{State=$(if ($global:checks -le 21) {'Running'} else {'Ready'});Actions=@([pscustomobject]@{Execute='powershell.exe';Arguments=('-File "' + (Join-Path $env:ROOT 'package/scripts/windows/start_windows_sender.ps1') + '" -ProjectRoot "' + $env:ROOT + '"')})} }
function Stop-ScheduledTask { param($TaskName) }
function Stop-Process { param($Id, [switch]$Force, $ErrorAction) }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40) } catch { Write-Output $_.Exception.Message }
'''
    result = run_pwsh(shell, env={'ROOT': str(root), 'STAGE': str(stage), 'ACTIVATOR': str(ACTIVATOR), 'STATE': 'Running'})
    assert 'Rollback failed' in result.stdout and 'Previous sender process did not stop' in result.stdout
    assert 'restarted' not in result.stdout
    assert (root / 'package/sender.exe').read_text() == 'old'
    assert (stage / 'sender.exe').read_text() == 'new'


def test_sender_cleanup_functions_match():
    source = ACTIVATOR.with_name('activate_source.ps1').read_text()
    package = ACTIVATOR.read_text()
    def cleanup(text):
        return text[text.index('function Stop-LeftoverSender {'):text.index('function Stop-TaskAndWait {')]
    assert cleanup(source) == cleanup(package), 'Stop-LeftoverSender must be changed in both installers together'


def test_venv_child_outside_installation_stops_before_swap(tmp_path):
    root, stage = package_trees(tmp_path)
    shell = PROCESS_STUBS + r'''
$python = Join-Path $env:ROOT '.venv/Scripts/python.exe'
$module = '-m hwmonitor_mqtt.agents.agent_sender_windows'
$global:processes = @(
    [pscustomobject]@{ProcessId=10;CreationDate=[datetime]::new(2026,1,1);ParentProcessId=1;Name='python.exe';ExecutablePath=$python;CommandLine="`"$python`" $module"},
    [pscustomobject]@{ProcessId=11;CreationDate=[datetime]::new(2026,1,2);ParentProcessId=10;Name='python.exe';ExecutablePath='/outside/python.exe';CommandLine="python $module"},
    [pscustomobject]@{ProcessId=12;CreationDate=[datetime]::new(2026,1,3);ParentProcessId=1;Name='python.exe';ExecutablePath='/outside/python.exe';CommandLine="python $module"})
function Stop-Process { param($Id, [switch]$Force, $ErrorAction)
    if ((Get-Content -Raw (Join-Path $env:ROOT 'package/sender.exe')) -ne 'old') { throw 'swapped before child stopped' }
    if ($Id -contains 12) { throw 'unrelated process stopped' }
    if ($Id -contains 10) { $Id = @(10) }
    $global:processes = @($global:processes | Where-Object { $Id -notcontains $_.ProcessId }) }
function powershell.exe { $global:LASTEXITCODE = 23 }
try { & $env:ACTIVATOR -ProjectRoot $env:ROOT -StagedPackage $env:STAGE -Source ('a' * 40) } catch { Write-Output $_.Exception.Message }
'left:' + ($global:processes.ProcessId -join ',')
'''
    result = run_pwsh(shell, env={'ROOT': str(root), 'STAGE': str(stage), 'ACTIVATOR': str(ACTIVATOR), 'STATE': 'Ready'})
    assert 'exit code 23' in result.stdout and 'left:12' in result.stdout
    assert (root / 'package/sender.exe').read_text() == 'old'


def test_windows_only_test_files_are_run_under_both_powershell_versions():
    import ast
    import re

    root = ACTIVATOR.parents[2]
    windows_only = set()
    for path in (root / 'tests').glob('test_*.py'):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or node.func.attr != 'skipif' or not node.args:
                continue
            condition = node.args[0]
            allowed = (ast.Expression, ast.Compare, ast.BoolOp, ast.UnaryOp, ast.Constant,
                       ast.Attribute, ast.Name, ast.Load, ast.Eq, ast.NotEq, ast.In, ast.NotIn,
                       ast.And, ast.Or, ast.Not, ast.Tuple, ast.List)
            if not all(isinstance(part, allowed) for part in ast.walk(condition)):
                continue
            if any(isinstance(part, ast.Name) and part.id != 'sys' for part in ast.walk(condition)):
                continue
            if any(isinstance(part, ast.Attribute) and ast.unparse(part) != 'sys.platform' for part in ast.walk(condition)):
                continue
            code = compile(ast.Expression(condition), str(path), 'eval')
            class Platform:
                def __init__(self, value):
                    self.platform = value
            if not eval(code, {'__builtins__': {}, 'sys': Platform('win32')}) and eval(code, {'__builtins__': {}, 'sys': Platform('linux')}):
                windows_only.add(path.relative_to(root).as_posix())
    assert windows_only, 'No Windows-only tests detected'

    workflow = (root / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    job = re.search(r'(?ms)^  windows-sender:\s*\n(.*?)(?=^  [\w-]+:\s*$|\Z)', workflow)
    assert job, 'windows-sender job is missing'
    steps = re.split(r'(?m)^      - name: ', job.group(1))[1:]
    selected = {}
    for step in steps:
        shell = re.search(r'(?m)^          PWSH_EXE: (powershell\.exe|pwsh)\s*$', step)
        if not shell:
            continue
        run = re.search(r'(?ms)^        run: \|\s*\n((?:          .*\n|\s*\n)*)', step)
        assert run, f'Missing run block for {shell.group(1)}'
        commands = run.group(1)
        variables = {}
        for name, pattern in re.findall(r'\$(\w+)\s*=\s*@\(Get-ChildItem\s+(tests/[^\s|)]+)', commands):
            variables[name.lower()] = {p.relative_to(root).as_posix() for p in root.glob(pattern)}
        covered = set()
        for line in commands.splitlines():
            if not re.search(r'\bpytest\b', line) or re.search(r'(?:^|\s)-k(?:\s|=)', line):
                continue
            for pattern in re.findall(r'(?<![\w/])(tests/[^\s]+\.py)', line):
                covered.update(p.relative_to(root).as_posix() for p in root.glob(pattern))
            for name in re.findall(r'@(\w+)', line):
                assert name.lower() in variables, f'Unknown pytest file list: {name}'
                covered.update(variables[name.lower()])
        assert shell.group(1) not in selected, 'Duplicate PowerShell test step'
        selected[shell.group(1)] = covered
    assert set(selected) == {'powershell.exe', 'pwsh'}, 'Both PowerShell test steps are required'
    for shell, covered in selected.items():
        assert windows_only <= covered, f'{shell} is missing Windows-only tests: {sorted(windows_only - covered)}'


@pytest.mark.parametrize(('executable', 'cleared'), [
    ('powershell.exe', True),
    (r'C:\Windows\System32\WindowsPowerShell\v1.0\PowerShell.EXE', True),
    ('pwsh', False),
    ('pwsh.exe', False),
])
def test_pwsh_child_module_path_matches_selected_shell(monkeypatch, executable, cleared):
    import _pwsh

    calls = []
    monkeypatch.setenv('PSModulePath', 'inherited')
    monkeypatch.setattr(_pwsh, 'pwsh_executable', lambda: executable)
    monkeypatch.setattr(_pwsh.subprocess, 'run', lambda args, **kwargs: calls.append((args, kwargs)))
    _pwsh.run_pwsh('test', env={'pSmOdUlEpAtH': 'override', 'TEST_VALUE': 'kept'})
    args, kwargs = calls[0]
    assert args[0] == executable
    assert kwargs['env']['TEST_VALUE'] == 'kept'
    paths = {key: value for key, value in kwargs['env'].items() if key.lower() == 'psmodulepath'}
    if cleared:
        assert paths == {}
    else:
        assert paths.get('pSmOdUlEpAtH') == 'override'
