import os
from pathlib import Path
import shutil
import subprocess
import zipfile

import pytest
from dotenv import dotenv_values

from _pwsh import pwsh_executable, run_pwsh


ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = ROOT / 'bootstrap-source.ps1'
COMMIT = 'a' * 40


def download_function():
    text = BOOTSTRAP.read_text()
    return text.split('# Begin source download', 1)[1].split('# End source download', 1)[0]


def handoff_function():
    text = BOOTSTRAP.read_text()
    return text.split('# Begin 64-bit handoff', 1)[1].split('# End 64-bit handoff', 1)[0]


@pytest.mark.parametrize(('api_limited', 'pinned'), [(False, False), (True, False), (False, True)])
def test_download_pins_commit_and_validates_archive_before_activation(tmp_path, api_limited, pinned):
    archive = tmp_path / 'source.zip'
    prefix = 'hwmonitor-mqtt-' + COMMIT + '/'
    with zipfile.ZipFile(archive, 'w') as content:
        for name in ('hwmonitor_mqtt/agents/agent_sender_windows.py',
                     'scripts/windows/install_windows_sender_task.ps1',
                     'scripts/windows/start_windows_sender.ps1',
                     'scripts/windows/activate_source.ps1', 'pyproject.toml', 'uv.lock', 'install.sh', '.python-version', 'README.md'):
            content.writestr(prefix + name, 'content')
    stage = tmp_path / 'work'
    stage.mkdir()
    shell = r'''
$global:urls = [Collections.Generic.List[string]]::new()
function Invoke-RestMethod { param($Uri, $Headers) if ($env:PINNED -eq '1') { throw 'unexpected API call' }; if ($env:API_LIMITED -eq '1') { throw 'HTTP 403' }; @{ sha = $env:COMMIT } }
function Invoke-WebRequest { param([switch]$UseBasicParsing, $Uri, $OutFile) if ($Uri.Contains('info/refs')) { if ($env:PINNED -eq '1') { throw 'unexpected refs call' }; [IO.File]::WriteAllText($OutFile, ("001e# service=git-upload-pack`n0000003f" + $env:COMMIT + " refs/heads/master`n0000")); return }; $global:urls.Add($Uri); if ($Uri.EndsWith('.zip')) { Copy-Item $env:ARCHIVE $OutFile } else { Copy-Item $env:VALIDATOR $OutFile } }
''' + download_function() + r'''
$pin = if ($env:PINNED -eq '1') { $env:COMMIT } else { '' }
$result = Get-VerifiedSource -WorkDirectory $env:WORK -PinnedCommit $pin
if ($result.Commit -ne $env:COMMIT -or -not (Test-Path (Join-Path $result.Path 'uv.lock'))) { throw 'source missing' }
if ($global:urls.Count -ne 2 -or @($global:urls | Where-Object { -not $_.Contains($env:COMMIT) }).Count -ne 0) { throw 'URLs not pinned' }
'''
    result = run_pwsh(shell, env={'WORK': str(stage), 'COMMIT': COMMIT, 'API_LIMITED': str(int(api_limited)), 'PINNED': str(int(pinned)), 'ARCHIVE': str(archive),
                                  'VALIDATOR': str(ROOT / 'scripts/windows/validate_source_archive.ps1')})
    assert result.returncode == 0, result.stderr


def test_invalid_commit_stops_before_downloading(tmp_path):
    shell = r'''
$global:downloads = 0
function Invoke-RestMethod { param($Uri, $Headers) @{ sha = '../bad' } }
function Invoke-WebRequest { param([switch]$UseBasicParsing, $Uri, $OutFile) $global:downloads++ }
''' + download_function() + r'''
try { Get-VerifiedSource -WorkDirectory $env:WORK | Out-Null; throw 'accepted invalid commit' }
catch { if ($global:downloads -ne 0 -or $_.Exception.Message -ne 'Invalid source commit.') { throw }; exit 0 }
'''
    result = run_pwsh(shell, env={'WORK': str(tmp_path)})
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('refs', ['', '0000' + 'a' * 40 + ' refs/heads/master\n',
                                  ('003f' + 'a' * 40 + ' refs/heads/master\n') * 2,
                                  '001e# service=git-upload-pack\n0000' + ('003f' + 'a' * 40 + ' refs/heads/master\n') * 2 + '0000',
                                  'not-a-git-advertisement\n003f' + 'a' * 40 + ' refs/heads/master\n',
                                  '001e# service=git-upload-pack\n0000003f' + 'a' * 40 + ' refs/heads/master\n0008xx'])
def test_fallback_rejects_invalid_or_ambiguous_master_refs(tmp_path, refs):
    shell = r'''
function Invoke-RestMethod { param($Uri, $Headers) throw 'HTTP 403' }
function Invoke-WebRequest { param([switch]$UseBasicParsing, $Uri, $OutFile)
    if (-not $Uri.Contains('info/refs')) { throw 'unexpected download' }
    [IO.File]::WriteAllText($OutFile, $env:REFS)
}
''' + download_function() + r'''
try { Get-VerifiedSource -WorkDirectory $env:WORK | Out-Null; throw 'accepted invalid refs' }
catch { if ($_.Exception.Message -ne 'Invalid source commit.') { throw }; exit 0 }
'''
    result = run_pwsh(shell, env={'WORK': str(tmp_path), 'REFS': refs})
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('commit', ['', 'BAD', 'A' * 40, 'a' * 39, 'a' * 40 + '\n'])
def test_invalid_explicit_commit_stops_before_side_effects(tmp_path, commit):
    shell = r'''
function Invoke-WebRequest { throw 'unexpected download' }
function Invoke-RestMethod { throw 'unexpected API call' }
try { & $env:BOOTSTRAP -Commit $env:BAD_COMMIT; throw 'accepted invalid commit' }
catch { if ($_.Exception.Message -ne 'Invalid source commit.') { throw }; exit 0 }
'''
    result = run_pwsh(shell, env={'BOOTSTRAP': str(BOOTSTRAP), 'BAD_COMMIT': commit, 'ProgramData': str(tmp_path)})
    assert result.returncode == 0, result.stderr
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('pinned', ['', COMMIT])
def test_handoff_runs_native_powershell_and_forwards_optional_commit(tmp_path, pinned):
    work = tmp_path / 'relaunch'
    work.mkdir()
    marker = tmp_path / 'child-result.txt'
    child_script = (
        'param([string]$Commit = "")\n'
        '[IO.File]::WriteAllText($env:MARKER, "$($PSBoundParameters.ContainsKey(\'Commit\')):$Commit")\n'
    )
    shell = handoff_function() + r'''
Invoke-Native64BitBootstrap -ScriptText $env:CHILD_SCRIPT -WorkDirectory $env:WORK -PinnedCommit $env:PINNED -NativePowerShell $env:NATIVE_PS
'''
    native_ps = shutil.which(pwsh_executable()) or pwsh_executable()
    result = run_pwsh(shell, env={
        'CHILD_SCRIPT': child_script,
        'WORK': str(work),
        'PINNED': pinned,
        'NATIVE_PS': native_ps,
        'MARKER': str(marker),
    })
    assert result.returncode == 0, result.stderr
    expected = f'True:{COMMIT}' if pinned else 'False:'
    assert marker.read_text(encoding='utf-8').strip() == expected


def test_handoff_rejects_missing_native_powershell_and_propagates_nonzero_exit(tmp_path):
    work = tmp_path / 'relaunch'
    work.mkdir()
    missing = tmp_path / 'missing-powershell.exe'
    shell_missing = handoff_function() + r'''
try {
    Invoke-Native64BitBootstrap -ScriptText 'exit 0' -WorkDirectory $env:WORK -NativePowerShell $env:MISSING
    throw 'accepted missing powershell'
} catch {
    if ($_.Exception.Message -ne 'Only Windows x64 with 64-bit PowerShell is supported.') { throw }
    exit 0
}
'''
    result = run_pwsh(shell_missing, env={'WORK': str(work), 'MISSING': str(missing)})
    assert result.returncode == 0, result.stderr
    assert list(work.iterdir()) == []

    shell_fail = handoff_function() + r'''
try {
    Invoke-Native64BitBootstrap -ScriptText 'exit 7' -WorkDirectory $env:WORK -NativePowerShell $env:NATIVE_PS
    throw 'accepted failed child'
} catch {
    if ($_.Exception.Message -ne '64-bit PowerShell bootstrap failed with exit code 7.') { throw }
    exit 0
}
'''
    native_ps = shutil.which(pwsh_executable()) or pwsh_executable()
    result = run_pwsh(shell_fail, env={'WORK': str(work), 'NATIVE_PS': native_ps})
    assert result.returncode == 0, result.stderr


def test_handoff_switches_from_32bit_windows_powershell_to_64bit(tmp_path):
    wow64_ps = Path(r'C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe')
    if not wow64_ps.is_file():
        pytest.skip('32-bit Windows PowerShell (SysWOW64) is unavailable')
    work = tmp_path / 'relaunch'
    work.mkdir()
    marker = tmp_path / 'arch-result.txt'
    child_script = (
        'param([string]$Commit = "")\n'
        '[IO.File]::WriteAllText($env:MARKER, "$([IntPtr]::Size):$Commit")\n'
    )
    runner = tmp_path / 'run32.ps1'
    runner.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        + handoff_function()
        + "\nif ([IntPtr]::Size -ne 4) { throw 'expected 32-bit PowerShell host' }\n"
        + "Invoke-Native64BitBootstrap -ScriptText $env:CHILD_SCRIPT -WorkDirectory $env:WORK -PinnedCommit $env:PINNED\n",
        encoding='utf-8',
    )
    env = {
        **os.environ,
        'CHILD_SCRIPT': child_script,
        'WORK': str(work),
        'PINNED': COMMIT,
        'MARKER': str(marker),
    }
    result = subprocess.run(
        [str(wow64_ps), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(runner)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert marker.read_text(encoding='utf-8').strip() == f'8:{COMMIT}'


@pytest.mark.parametrize(('proc_arch', 'wow64_arch', 'expected_ok'), [
    ('AMD64', '', True),
    ('x86', 'AMD64', True),
    ('ARM64', '', False),
    ('x86', 'ARM64', False),
    ('x86', '', False),
])
def test_os_x64_check_uses_env_and_is64bit_without_runtimeinformation(proc_arch, wow64_arch, expected_ok):
    line = next(
        l for l in BOOTSTRAP.read_text(encoding='utf-8').splitlines()
        if '$osArch =' in l
    )
    check_line = next(
        l for l in BOOTSTRAP.read_text(encoding='utf-8').splitlines()
        if 'Only Windows x64 is supported.' in l
    )
    shell = f'''
$env:PROCESSOR_ARCHITECTURE = '{proc_arch}'
if ('{wow64_arch}') {{ $env:PROCESSOR_ARCHITEW6432 = '{wow64_arch}' }} else {{ Remove-Item Env:PROCESSOR_ARCHITEW6432 -ErrorAction SilentlyContinue }}
{line}
try {{
    {check_line}
    if (-not [Environment]::Is64BitOperatingSystem) {{ throw 'unexpected pass on 32-bit OS' }}
    exit 0
}} catch {{
    if ($_.Exception.Message -eq 'Only Windows x64 is supported.') {{ exit 2 }}
    throw
}}
'''
    result = run_pwsh(shell)
    if expected_ok:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode == 2, result.stderr


def test_dotenv_replacement_preserves_unrelated_multiline_and_removes_duplicates(tmp_path):
    unrelated = "# retained\r\nOTHER='first\\\\'\nBROKER_HOST=inside\nlast'\r\n"
    original = (unrelated + " export BROKER_HOST = 'old' # note\r\n"
                "CLIENT=${BROKER_HOST}\r\nBROKER_HOST=second\r\n"
                "MQTT_USER=alice#team\r\nMQTT_PASS='secret'\r\nTAIL='keep'\r\n")
    source = tmp_path / 'input'
    destination = tmp_path / 'output'
    source.write_bytes(original.encode())
    functions = BOOTSTRAP.read_text().split('# Begin dotenv settings', 1)[1].split('# End dotenv settings', 1)[0]
    shell = functions + r'''
$text = [IO.File]::ReadAllText($env:INPUT)
$bindings = Get-EnvBindings $text
if ($bindings.Count -ne 4) { throw "Unexpected binding count: $($bindings.Count)" }
if ($bindings[1].Value -ne 'second' -or $bindings[2].Value -ne 'alice#team' -or $bindings[3].Value -ne 'secret') { throw 'Wrong binding values' }
$settings = [ordered]@{BROKER_HOST="BROKER_HOST='new'"; BROKER_PORT="BROKER_PORT='42'"; MQTT_USER="MQTT_USER='bob'"
    MQTT_PASS="MQTT_PASS=$(Quote-EnvValue ' pass # literal\')"}
[IO.File]::WriteAllText($env:OUTPUT, (Update-EnvBindings $text $bindings $settings))
'''
    result = run_pwsh(shell, env={'INPUT': str(source), 'OUTPUT': str(destination)})
    assert result.returncode == 0, result.stderr
    assert destination.read_bytes() == (unrelated + "BROKER_HOST='new'\r\nCLIENT=${BROKER_HOST}\r\n"
                                        "MQTT_USER='bob'\r\nMQTT_PASS=' pass # literal\\\\${:-}'\r\nTAIL='keep'\r\nBROKER_PORT='42'\n").encode()
    parsed = dotenv_values(destination)
    assert parsed['OTHER'] == dotenv_values(source)['OTHER']
    assert parsed['CLIENT'] == 'new'
    assert parsed['MQTT_PASS'] == ' pass # literal\\'
    assert parsed['TAIL'] == 'keep'


@pytest.mark.parametrize(('user', 'password'), [
    ('line one\\nline two', 'first\nsecond\nthird'),
    ("single' and \"double\"", "\\\'quoted\\\""),
    ('使用者 café', '密碼🔑'),
    ('  user # team  ', '  pass # literal  '),
    ('ends with slash\\', 'next quoted binding'),
    ('next quoted binding', 'ends with slash\\'),
])
def test_dotenv_credentials_round_trip_through_bootstrap(tmp_path, user, password):
    destination = tmp_path / '.env'
    functions = BOOTSTRAP.read_text().split('# Begin dotenv settings', 1)[1].split('# End dotenv settings', 1)[0]
    shell = functions + r'''
$settings = [ordered]@{
    BROKER_HOST = "BROKER_HOST=old"
    MQTT_USER = "MQTT_USER=$(Quote-EnvValue $env:TEST_USER)"
    MQTT_PASS = "MQTT_PASS=$(Quote-EnvValue $env:TEST_PASS)"
}
$text = "BROKER_HOST=old`nCLIENT=`${BROKER_HOST}`nMQTT_USER=old`nMQTT_PASS=old`nTAIL='keep'`n"
[IO.File]::WriteAllText($env:OUTPUT, (Update-EnvBindings $text (Get-EnvBindings $text) $settings), [Text.UTF8Encoding]::new($false))
'''
    result = run_pwsh(shell, env={'OUTPUT': str(destination), 'TEST_USER': user, 'TEST_PASS': password})
    assert result.returncode == 0, result.stderr
    parsed = dotenv_values(destination, encoding='utf-8')
    assert parsed == {'BROKER_HOST': 'old', 'CLIENT': 'old', 'MQTT_USER': user,
                      'MQTT_PASS': password, 'TAIL': 'keep'}


@pytest.mark.parametrize(('answer', 'expected', 'password', 'presence'), [
    ('', 'False', '${:-}', 'not set'),
    ('n', 'False', 'private-secret', 'set'),
    ('yes', 'True', 'private-secret', 'set'),
    (' y ', 'True', 'private-secret', 'set'),
])
def test_existing_settings_display_and_confirmation(tmp_path, answer, expected, password, presence):
    env_file = tmp_path / '.env'
    env_file.write_bytes(f"BROKER_HOST=broker.local\rBROKER_PORT=1883\rMQTT_USER=\"al\\'ice\"\rMQTT_PASS='{password}'\r".encode())
    text = BOOTSTRAP.read_text()
    functions = text.split('# Begin dotenv settings', 1)[1].split('# End dotenv settings', 1)[0]
    confirmation = text.split('    $existingEnv = Test-Path -LiteralPath $envFile', 1)[1].split('    if (-not $existingEnv -or $overwrite) {', 1)[0]
    shell = functions + r'''
function Read-Host { param($Prompt) return $env:ANSWER }
$envFile = $env:ENV_FILE
$existingEnv = Test-Path -LiteralPath $envFile
''' + confirmation + r'''
Write-Output "OVERWRITE=$overwrite"
'''
    result = run_pwsh(shell, env={'ENV_FILE': str(env_file), 'ANSWER': answer})
    assert result.returncode == 0, result.stderr
    assert 'broker.local' in result.stdout and '1883' in result.stdout and "al'ice" in result.stdout
    assert f'MQTT password: {presence}' in result.stdout
    assert password not in result.stdout + result.stderr
    assert f'OVERWRITE={expected}' in result.stdout


def test_noninteractive_existing_settings_default_to_keep(tmp_path):
    env_file = tmp_path / '.env'
    env_file.write_text('BROKER_HOST=broker.local\nMQTT_PASS=private-secret\n')
    text = BOOTSTRAP.read_text()
    functions = text.split('# Begin dotenv settings', 1)[1].split('# End dotenv settings', 1)[0]
    confirmation = text.split('    $existingEnv = Test-Path -LiteralPath $envFile', 1)[1].split('    if (-not $existingEnv -or $overwrite) {', 1)[0]
    shell = functions + "\n$envFile = $env:ENV_FILE\n$existingEnv = Test-Path -LiteralPath $envFile\n" + confirmation + '\nWrite-Output "OVERWRITE=$overwrite"'
    result = run_pwsh(shell, env={'ENV_FILE': str(env_file)})
    assert result.returncode == 0, result.stderr
    assert 'OVERWRITE=False' in result.stdout
    assert 'private-secret' not in result.stdout + result.stderr
