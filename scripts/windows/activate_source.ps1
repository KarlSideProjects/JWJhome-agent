[CmdletBinding(DefaultParameterSetName = 'Install')]
param(
    [Parameter(Mandatory = $true)][string]$ProjectRoot,
    [Parameter(Mandatory = $true, ParameterSetName = 'Install')][string]$StagedSource,
    [Parameter(Mandatory = $true, ParameterSetName = 'Install')][string]$Source,
    [Parameter(ParameterSetName = 'Install')][string]$StagedEnv = '',
    [Parameter(Mandatory = $true, ParameterSetName = 'Doctor')][switch]$Doctor
)
$ErrorActionPreference = 'Stop'
$marker = Join-Path $ProjectRoot '.hwmonitor-mqtt-bootstrap'
$taskName = 'HWMonitorMQTTSender'
$taskPath = '\'
$sourceLauncher = Join-Path $ProjectRoot 'scripts/windows/start_windows_sender.ps1'
$compiledLauncher = Join-Path $ProjectRoot 'package/scripts/windows/start_windows_sender.ps1'
$compiledExe = Join-Path $ProjectRoot 'package/sender.exe'
$venvPython = Join-Path $ProjectRoot '.venv/Scripts/python.exe'
$exeToken = '(?:"[^"]+"|[^"\s]+)'
$senderModule = 'hwmonitor_mqtt\.agents\.agent_sender_windows'
$senderReference = '\b(?:hwmonitor[-_]?mqtt(?:sender)?|jwjhome-agent|sys-agent|agent_sender(?:_async|_windows)?)\b|\b(?:start_windows_sender\.ps1|sender\.exe)\b'
$pythonName = '^python(?:w|3(?:\.\d+)?)?\.exe$'
$pythonModules = 'hwmonitor_mqtt\.agents\.agent_sender(?:_async|_windows)?'
$pythonScripts = 'agent_sender(?:_async|_windows)?\.py'
$pythonTarget = '(?:-[a-z]*m\s*(?:"' + $pythonModules + '"|' + $pythonModules + ')|"(?:[^"]*[/\\])?' + $pythonScripts + '"|(?:[^\s"]*[/\\])?' + $pythonScripts + ')(?=\s|$)'
$pythonOptions = '(?:-[bBdEiIOPsSuvx]+\s+|-[WX]\s*' + $exeToken + '\s+|--\s+)*'

function Test-TaskArgument($Arguments, $Name, $Value) {
    $literal = [regex]::Escape($Value)
    return $Arguments -match ('(?:^|\s)-' + $Name + '\s+(?:"' + $literal + '"|' + $literal + ')(?=\s|$)')
}

function Get-StandardTask {
    param([switch]$CheckOtherLaunchers)
    $task = $null
    try { $tasks = @(Get-ScheduledTask) }
    catch { throw 'Cannot inspect Windows scheduled tasks.' }
    $standard = @($tasks | Where-Object TaskName -eq $taskName)
    if ($standard.Count -gt 1 -or ($standard.Count -eq 1 -and $standard[0].TaskPath -ne $taskPath)) {
        throw "Refusing unrecognized scheduled task: $taskName"
    }
    if ($standard.Count) {
        $task = $standard[0]
        $actions = @($task.Actions)
        if ($actions.Count -ne 1 -or -not $actions[0].Execute -or
                (Split-Path -Leaf $actions[0].Execute) -ine 'powershell.exe' -or
                $task.State -notin @('Running', 'Ready', 'Disabled') -or $task.Settings.MultipleInstances -notin @('IgnoreNew', 2)) {
            throw "Refusing unrecognized scheduled task: $taskName"
        }
        $arguments = $actions[0].Arguments
        $file = '^(?:-NoProfile\s+)?(?:-ExecutionPolicy\s+Bypass\s+)?-File\s+'
        $options = '(?:\s+-UseUv|\s+-(?:ProjectRoot|PythonExe|SenderExe|UvExe|UvCacheDir|UvPythonInstallDir|LhmPath)\s+' + $exeToken + ')*\s*$'
        $sourceAction = (Test-TaskArgument $arguments 'File' $sourceLauncher) -and $arguments -notmatch '\s-SenderExe\s'
        $compiledAction = (Test-TaskArgument $arguments 'File' $compiledLauncher) -and (Test-TaskArgument $arguments 'SenderExe' $compiledExe)
        if ($arguments -notmatch ($file + $exeToken + $options) -or -not (Test-TaskArgument $arguments 'ProjectRoot' $ProjectRoot) -or
                -not ($sourceAction -or $compiledAction)) {
            throw "Refusing unrecognized scheduled task: $taskName"
        }
    }
    if ($CheckOtherLaunchers) {
        foreach ($other in $tasks) {
            if ($other.TaskName -eq $taskName) { continue }
            if ("$($other.TaskName) $($other.Actions.Execute) $($other.Actions.Arguments) $($other.Actions.WorkingDirectory)" -match $senderReference) {
                throw 'Another sender scheduled task exists.'
            }
        }
        try { $startup = @(Get-CimInstance -ClassName Win32_Service) + @(Get-CimInstance -ClassName Win32_StartupCommand) }
        catch { throw 'Cannot inspect Windows services and startup entries.' }
        foreach ($entry in $startup) {
            if ("$($entry.Name) $($entry.DisplayName) $($entry.PathName) $($entry.Command)" -match $senderReference) {
                throw 'Another sender service or startup entry exists.'
            }
        }
        $docker = Get-Command docker.exe -CommandType Application -ErrorAction SilentlyContinue
        if ($docker) {
            $preference = $ErrorActionPreference
            try {
                $ErrorActionPreference = 'Continue'
                $containers = & $docker.Source --host npipe:////./pipe/docker_engine --tls=false --tlsverify=false ps -a --no-trunc --format '{{.Names}} {{.Image}} {{.Command}} {{.Labels}}' 2>$null
                $dockerExit = $LASTEXITCODE
            } catch { throw 'Cannot inspect the local Docker daemon.' }
            finally { $ErrorActionPreference = $preference }
            if ($dockerExit -ne 0) { throw 'Cannot inspect the local Docker daemon.' }
            if ($containers -match ($senderReference + '|(?:^|[\s"])/app/(?:sender|agent\.py)(?:\s|"|$)|(?:^|[\s,])com\.docker\.compose\.service=sys_agent(?:,|$)')) {
                throw 'Another sender container exists in local Docker.'
            }
        }
    }
    $task
}

function Get-SenderProcesses {
    try { $processes = @(Get-CimInstance -ClassName Win32_Process) }
    catch { throw 'Cannot inspect sender processes.' }
    if (-not $processes.Count) { throw 'Cannot inspect sender processes.' }
    foreach ($process in $processes) {
        if ($process.ProcessId -eq $PID) { continue }
        $command = $process.CommandLine
        $python = $process.Name -match $pythonName
        $compiled = $process.Name -in @('sender.exe', 'hwmonitor-mqtt.exe', 'jwjhome-agent.exe', 'sys-agent.exe')
        if (-not $command -and ($python -or $compiled -or $process.Name -ieq 'uv.exe')) {
            throw "Cannot inspect potential sender PID $($process.ProcessId)."
        }
        $sensorDump = $command -match 'agent_sender_windows(?:\.py)?"?\s+(?:.*\s)?(?:"--dump-sensors"|--dump-sensors)(?=\s|$)'
        if ($compiled -or
                ($python -and $command -match ('^\s*' + $exeToken + '\s+' + $pythonOptions + $pythonTarget) -and -not $sensorDump) -or
                ($process.Name -ieq 'uv.exe' -and $command -match ('\s' + $pythonTarget)) -or
                ($process.Name -in @('powershell.exe', 'pwsh.exe') -and $command -match '\s-File\s+(?:"[^"]*[/\\]?start_windows_sender\.ps1"|[^\s"]*start_windows_sender\.ps1)(?=\s|$)')) {
            $process
        }
    }
}

function Get-TaskEngineIds {
    try {
        $scheduler = New-Object -ComObject 'Schedule.Service'
        $scheduler.Connect()
        $folder = $scheduler.GetFolder($taskPath)
        $registered = $folder.GetTask($taskName)
        $instances = $registered.GetInstances(0)
        if ($instances.Count -eq 1) {
            $instances.Item(1).EnginePID
            # Current Windows can launch executable actions directly from the Schedule service.
            (Get-CimInstance -ClassName Win32_Service -Filter "Name = 'Schedule'").ProcessId
        }
    } catch {
        throw 'Cannot inspect sender task instances.'
    }
    if ($instances.Count -gt 1) { throw 'The sender task has multiple running instances.' }
}

function Get-TaskProcessChain($Task, $Processes) {
    if (-not $Task -or $Task.State -ne 'Running' -or -not $Processes.Count) { return }
    $engineIds = @(Get-TaskEngineIds | Where-Object { $_ -gt 0 })
    if (-not $engineIds.Count) { return }
    $launchArgs = $Task.Actions[0].Arguments
    $arguments = '^\s*' + $exeToken + '\s+' + [regex]::Escape($launchArgs.Trim()) + '\s*$'
    $launchers = @($Processes | Where-Object {
        $_.Name -ieq 'powershell.exe' -and ($_.ProcessId -in $engineIds -or $_.ParentProcessId -in $engineIds) -and
        $_.CreationDate -and $_.ExecutablePath -and $_.CommandLine -match $arguments
    })
    if ($launchers.Count -ne 1) { return }
    $process = $launchers[0]
    $process
    $compiled = Test-TaskArgument $launchArgs 'File' $compiledLauncher
    if ($launchArgs -match '\s-UseUv(?:\s|$)') {
        $uv = @($Processes | Where-Object { $_.ParentProcessId -eq $process.ProcessId -and $_.CreationDate -ge $process.CreationDate -and
            $_.Name -ieq 'uv.exe' -and $_.ExecutablePath -and (Test-TaskArgument $launchArgs 'UvExe' $_.ExecutablePath) })
        if ($uv.Count -ne 1) { return }
        $process = $uv[0]
        $process
    }
    for ($level = 0; $level -lt 2; $level++) {
        $children = @($Processes | Where-Object {
            $_.ParentProcessId -eq $process.ProcessId -and $_.CreationDate -ge $process.CreationDate -and $_.ExecutablePath -and
            (($compiled -and $_.Name -ieq 'sender.exe' -and ($level -eq 1 -or $_.ExecutablePath -ieq $compiledExe)) -or
             (-not $compiled -and $_.Name -match $pythonName -and $_.CommandLine -match ('^\s*' + $exeToken + '\s+-m\s+' + $senderModule + '\s*$') -and
                ($level -eq 1 -or $_.ExecutablePath -ieq $venvPython -or (Test-TaskArgument $launchArgs 'PythonExe' $_.ExecutablePath))))
        })
        if ($children.Count -ne 1) { return }
        $process = $children[0]
        $process
    }
}

function Assert-NoSender {
    if (@(Get-SenderProcesses).Count) { throw 'Another sender process is present. No sender was started.' }
}

function Get-VerifiedSourceSender {
    $task = Get-StandardTask -CheckOtherLaunchers
    if (-not $task -or $task.State -ne 'Running' -or -not (Test-TaskArgument $task.Actions[0].Arguments 'File' $sourceLauncher)) {
        throw 'The source sender task is not running.'
    }
    $senders = @(Get-SenderProcesses)
    $chain = @(Get-TaskProcessChain $task $senders)
    if ($chain.Count -ne $senders.Count) { throw 'An unexpected, detached or duplicate sender process is present.' }
    if ($chain.Count -lt 2 -or $chain[-1].Name -notmatch $pythonName -or $chain[-1].ExecutablePath -ieq $venvPython) {
        throw 'Cannot verify the source sender process.'
    }
    $chain[-1]
}

function Write-SenderReceipt($Commit, $Sender) {
    Write-Output "Source commit: $Commit"
    Write-Output "Sender instances: 1 (PID $($Sender.ProcessId))"
    Write-Output 'Legacy startup: no conflicts found'
    Write-Output 'MQTT: not verified'
}

if ($Doctor) {
    try {
        $item = Get-Item -LiteralPath $marker -Force
        if ($item.PSIsContainer -or $item.Length -gt 46) { throw 'Invalid marker.' }
        $commit = [IO.File]::ReadAllText($marker).Trim()
        if ($commit -cnotmatch '\A[a-f0-9]{40}\z') { throw 'Invalid marker.' }
    } catch { throw 'Cannot verify the installed source commit.' }
    $sender = Get-VerifiedSourceSender
    Write-SenderReceipt $commit $sender
    return
}

if ($Source -cnotmatch '\A[a-f0-9]{40}\z') { throw 'Invalid source commit.' }
foreach ($required in @('hwmonitor_mqtt', 'scripts/windows/install_windows_sender_task.ps1',
        'scripts/windows/start_windows_sender.ps1', 'pyproject.toml', 'uv.lock', 'install.sh', '.python-version', 'README.md')) {
    if (-not (Test-Path -LiteralPath (Join-Path $StagedSource $required))) { throw 'Staged source is incomplete.' }
}

function Stop-OwnedTask($Task, $KnownProcesses) {
    if ($Task.State -ne 'Disabled') { Disable-ScheduledTask -TaskName $taskName -TaskPath $taskPath | Out-Null }
    if ($Task.State -eq 'Running' -or @(Get-TaskEngineIds).Count) { Stop-ScheduledTask -TaskName $taskName -TaskPath $taskPath }
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        $remaining = @(Get-SenderProcesses)
        if (-not $remaining.Count -and (Get-ScheduledTask -TaskName $taskName -TaskPath $taskPath).State -eq 'Disabled' -and
                -not @(Get-TaskEngineIds).Count) { return }
        foreach ($known in $KnownProcesses) {
            if ($remaining.Where({ $_.ProcessId -eq $known.ProcessId -and $_.CreationDate -eq $known.CreationDate }).Count -eq 0) { continue }
            # Hold the process handle and verify the creation time before killing a saved PID.
            $process = Get-Process -Id $known.ProcessId -ErrorAction SilentlyContinue
            if (-not $process) { continue }
            try {
                $null = $process.Handle
                if ([math]::Abs(($process.StartTime - $known.CreationDate).TotalMilliseconds) -lt 0.001 -and $process.Path -ieq $known.ExecutablePath) {
                    $process.Kill()
                }
            } catch {
                if (-not $process.HasExited) { throw }
            } finally { $process.Dispose() }
        }
        Start-Sleep -Milliseconds 500
    }
    throw 'Previous sender process did not stop or another sender appeared.'
}

function Start-OnlySender {
    $task = Get-StandardTask -CheckOtherLaunchers
    if (-not $task -or $task.State -ne 'Ready') { throw 'Sender task is not ready to start.' }
    Assert-NoSender
    Start-ScheduledTask -TaskName $taskName -TaskPath $taskPath
    $deadline = [DateTime]::UtcNow.AddSeconds(15)
    $stableUntil = $null
    $previousLeaf = $null
    do {
        Start-Sleep -Milliseconds 500
        $running = Get-ScheduledTask -TaskName $taskName -TaskPath $taskPath
        $senders = @(Get-SenderProcesses)
        $chain = @(Get-TaskProcessChain $running $senders)
        if ($chain.Count) { $script:startupChain = $chain }
        if ($chain.Count -ne $senders.Count) { throw 'An unexpected or duplicate sender process appeared during startup.' }
        $leaf = if ($chain.Count -gt 1 -and $chain[-1].Name -ine 'uv.exe') { $chain[-1] } else { $null }
        if ($leaf) {
            if ($leaf.ProcessId -ne $previousLeaf.ProcessId -or $leaf.CreationDate -ne $previousLeaf.CreationDate) {
                $previousLeaf = $leaf
                $stableUntil = [DateTime]::UtcNow.AddSeconds(5)
            } elseif ([DateTime]::UtcNow -ge $stableUntil) { return $leaf }
        } elseif ($stableUntil) { throw 'Sender process stopped during startup.' }
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'Sender did not reach a stable running state.'
}

$previousTask = Get-StandardTask -CheckOtherLaunchers
$senders = @(Get-SenderProcesses)
$previousChain = @(Get-TaskProcessChain $previousTask $senders)
if ($senders.Count -ne $previousChain.Count -or ($previousTask -and $previousTask.State -eq 'Running' -and -not $previousChain.Count)) {
    throw 'An unexpected, detached or duplicate sender process is present.'
}
$previousXml = if ($previousTask) { Export-ScheduledTask -TaskName $taskName -TaskPath $taskPath } else { $null }
$wasRunning = $previousTask -and $previousTask.State -eq 'Running'
$backup = Join-Path $ProjectRoot ('source-backup-' + [guid]::NewGuid().ToString('N'))
$markerTemp = Join-Path $ProjectRoot ('.marker-' + [guid]::NewGuid().ToString('N'))
$markerBackup = Join-Path $ProjectRoot ('.marker-backup-' + [guid]::NewGuid().ToString('N'))
$names = @('hwmonitor_mqtt', 'scripts', 'pyproject.toml', 'uv.lock', 'install.sh', '.python-version', 'README.md',
           '.venv', '.uv-cache', '.uv-python', 'third_party')
$movedOld = [Collections.Generic.List[string]]::new()
$movedNew = [Collections.Generic.List[string]]::new()
$previousTaskChanged = $false
$startupChain = @()
$installerAttempted = $false
$markerCommitted = $false
$envPath = Join-Path $ProjectRoot '.env'
$envBackup = Join-Path $backup '.env'
New-Item -ItemType Directory -Path $backup | Out-Null
if ($previousXml) { [IO.File]::WriteAllText((Join-Path $backup 'task.xml'), $previousXml, [Text.UTF8Encoding]::new($false)) }
[IO.File]::WriteAllText($markerTemp, $Source + "`n", [Text.UTF8Encoding]::new($false))
try {
    if ($previousTask) {
        $previousTaskChanged = $true
        Stop-OwnedTask $previousTask $previousChain
        Unregister-ScheduledTask -TaskName $taskName -TaskPath $taskPath -Confirm:$false
    }
    Assert-NoSender
    if ($StagedEnv) {
        [IO.File]::Replace($StagedEnv, $envPath, $envBackup)
    }
    foreach ($name in $names) {
        $current = Join-Path $ProjectRoot $name
        $incoming = Join-Path $StagedSource $name
        if (Test-Path -LiteralPath $current) {
            Move-Item -LiteralPath $current -Destination (Join-Path $backup $name)
            $movedOld.Add($name)
        }
        if (Test-Path -LiteralPath $incoming) {
            $movedNew.Add($name)
            Copy-Item -LiteralPath $incoming -Destination $current -Recurse
        }
    }
    $installerAttempted = $true
    $previousErrorPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $ProjectRoot 'scripts/windows/install_windows_sender_task.ps1') -ProjectRoot $ProjectRoot -AtStartup
        $installerExit = $LASTEXITCODE
    } finally { $ErrorActionPreference = $previousErrorPreference }
    if ($installerExit -ne 0) { throw "Windows task installer failed with exit code $installerExit" }
    $stable = Start-OnlySender
    $sender = Get-VerifiedSourceSender
    if ($sender.ProcessId -ne $stable.ProcessId -or $sender.CreationDate -ne $stable.CreationDate) {
        throw 'The source sender changed after startup.'
    }
    if (Test-Path -LiteralPath $marker) { [IO.File]::Replace($markerTemp, $marker, $markerBackup) }
    else { [IO.File]::Move($markerTemp, $marker) }
    $markerCommitted = $true
} catch {
    $failure = $_
    try {
        if ($installerAttempted) {
            $currentTask = Get-StandardTask
            if ($currentTask) {
                $currentChain = @(Get-TaskProcessChain $currentTask @(Get-SenderProcesses))
                Stop-OwnedTask $currentTask ($startupChain + $currentChain)
                Unregister-ScheduledTask -TaskName $taskName -TaskPath $taskPath -Confirm:$false
            } else { Assert-NoSender }
            foreach ($name in @('.venv', '.uv-cache', '.uv-python', 'third_party')) {
                $generated = Join-Path $ProjectRoot $name
                if ((Test-Path -LiteralPath $generated) -and -not $movedNew.Contains($name)) {
                    Remove-Item -LiteralPath $generated -Recurse -Force
                }
            }
        }
        $reversedNew = @($movedNew.ToArray()); [array]::Reverse($reversedNew)
        foreach ($name in $reversedNew) {
            $current = Join-Path $ProjectRoot $name
            if (Test-Path -LiteralPath $current) { Remove-Item -LiteralPath $current -Recurse -Force }
        }
        $reversedOld = @($movedOld.ToArray()); [array]::Reverse($reversedOld)
        foreach ($name in $reversedOld) { Move-Item -LiteralPath (Join-Path $backup $name) -Destination (Join-Path $ProjectRoot $name) }
        if (Test-Path -LiteralPath $envBackup) {
            if (Test-Path -LiteralPath $envPath) { [IO.File]::Replace($envBackup, $envPath, [NullString]::Value) }
            else { [IO.File]::Move($envBackup, $envPath) }
        }
        if ($previousTaskChanged) {
            if (-not $installerAttempted) {
                $currentTask = Get-StandardTask
                if ($currentTask) {
                    Stop-OwnedTask $currentTask $previousChain
                    Unregister-ScheduledTask -TaskName $taskName -TaskPath $taskPath -Confirm:$false
                }
            }
            [void](Get-StandardTask -CheckOtherLaunchers)
            Assert-NoSender
            Register-ScheduledTask -TaskName $taskName -TaskPath $taskPath -Xml $previousXml -Force | Out-Null
            if ($wasRunning) {
                $startupChain = @()
                try { [void](Start-OnlySender) } catch {
                    $restartError = $_
                    $currentTask = Get-StandardTask
                    if ($currentTask) {
                        $currentChain = @(Get-TaskProcessChain $currentTask @(Get-SenderProcesses))
                        Stop-OwnedTask $currentTask ($startupChain + $currentChain)
                    }
                    throw $restartError
                }
            }
        }
        Remove-Item -LiteralPath $backup -Recurse -Force
    } catch {
        throw "Activation failed: $failure. Recovery failed: $_. Backup retained at $backup."
    }
    throw $failure
} finally {
    Remove-Item -LiteralPath $markerTemp -Force -ErrorAction SilentlyContinue
    if ($markerCommitted) { Remove-Item -LiteralPath $markerBackup -Force -ErrorAction SilentlyContinue }
}
try { Remove-Item -LiteralPath $backup -Recurse -Force }
catch { Write-Warning "Sender is running; previous source retained at $backup." }
Write-SenderReceipt $Source $sender
