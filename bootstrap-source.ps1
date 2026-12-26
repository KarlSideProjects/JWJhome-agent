param([string]$Commit = '', [switch]$Doctor)

if ($Doctor -and $PSBoundParameters.ContainsKey('Commit')) { throw 'Doctor checks the installed source and does not take a commit.' }
if ($PSBoundParameters.ContainsKey('Commit') -and $Commit -cnotmatch '\A[a-f0-9]{40}\z') { throw 'Invalid source commit.' }
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:ProgramData 'hwmonitor-mqtt'
# Begin source download
function Get-VerifiedSource([string]$WorkDirectory, [string]$PinnedCommit = '') {
    $commit = $PinnedCommit
    if (-not $commit) {
        try {
            $commit = [string](Invoke-RestMethod -Uri 'https://api.github.com/repos/KarlSideProjects/hwmonitor-mqtt/commits/master' -Headers @{ 'User-Agent' = 'hwmonitor-mqtt-bootstrap' }).sha
        } catch {
            $refs = Join-Path $WorkDirectory 'source-refs'
            Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/KarlSideProjects/hwmonitor-mqtt.git/info/refs?service=git-upload-pack' -OutFile $refs
            if ((Get-Item -LiteralPath $refs).Length -gt 10485760) { throw 'Invalid source references.' }
            $data = [IO.File]::ReadAllText($refs, [Text.Encoding]::ASCII)
            $packets = [Collections.Generic.List[object]]::new()
            $offset = 0
            while ($offset -lt $data.Length) {
                if ($offset + 4 -gt $data.Length) { throw 'Invalid source commit.' }
                $header = $data.Substring($offset, 4)
                if ($header -cnotmatch '^[0-9a-f]{4}$') { throw 'Invalid source commit.' }
                $size = [Convert]::ToInt32($header, 16)
                $offset += 4
                if ($size -eq 0) { $packets.Add($null); continue }
                if ($size -lt 4 -or $offset + $size - 4 -gt $data.Length) { throw 'Invalid source commit.' }
                $packets.Add($data.Substring($offset, $size - 4))
                $offset += $size - 4
            }
            if ($packets.Count -lt 4 -or $packets[0] -cne "# service=git-upload-pack`n" -or $null -ne $packets[1] -or $null -ne $packets[$packets.Count - 1]) { throw 'Invalid source commit.' }
            $found = [Collections.Generic.List[string]]::new()
            foreach ($packet in $packets[2..($packets.Count - 2)]) {
                if ($null -eq $packet) { throw 'Invalid source commit.' }
                if ($packet -cmatch '^([0-9a-f]{40}) refs/heads/master(?:\x00[^\n]*)?\n$') { $found.Add($Matches[1]) }
            }
            if ($found.Count -ne 1) { throw 'Invalid source commit.' }
            $commit = $found[0]
        }
    }
    if ($commit -cnotmatch '\A[a-f0-9]{40}\z') { throw 'Invalid source commit.' }
    $validator = Join-Path $WorkDirectory 'validate_source_archive.ps1'
    $archive = Join-Path $WorkDirectory 'source.zip'
    $destination = Join-Path $WorkDirectory 'unpacked'
    Invoke-WebRequest -UseBasicParsing -Uri "https://raw.githubusercontent.com/KarlSideProjects/hwmonitor-mqtt/$commit/scripts/windows/validate_source_archive.ps1" -OutFile $validator
    Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/KarlSideProjects/hwmonitor-mqtt/archive/$commit.zip" -OutFile $archive
    $staged = & ([scriptblock]::Create([IO.File]::ReadAllText($validator))) -Archive $archive -Destination $destination -Source $commit
    return [pscustomobject]@{ Commit = $commit; Path = $staged }
}
# End source download
# Begin dotenv settings
function Quote-EnvValue([string]$Value) {
    $escaped = $Value.Replace('\', '\\').Replace("'", "\'")
    # python-dotenv expands the empty-name default to empty, keeping a trailing backslash away from the closing quote.
    if ($Value.EndsWith('\')) { $escaped += '${:-}' }
    return "'$escaped'"
}

function Get-EnvBindings([string]$Text) {
    $pattern = @'
(?x) (?<![^\r\n]) [^\S\r\n]* (?:export[^\S\r\n]+)?
(?<key>'[^']+'|[^'=\#\s][^=\#\s]*) [^\S\r\n]*
(?:=[^\S\r\n]*(?<value>(?>'(?:\\'|[^'])*'|"(?:\\"|[^"])*"|(?!['"])[^\r\n]*)))?
[^\S\r\n]* (?:\#[^\r\n]*)? (?<eol>\r\n|\n|\r|\z)
'@
    $bindings = [Collections.Generic.List[object]]::new()
    foreach ($match in [regex]::Matches($Text, $pattern)) {
        $key = $match.Groups['key'].Value
        if ($key.StartsWith("'")) { $key = $key.Substring(1, $key.Length - 2) }
        if ($key -cnotin @('BROKER_HOST', 'BROKER_PORT', 'MQTT_USER', 'MQTT_PASS')) { continue }
        $value = $match.Groups['value'].Value
        if ($value.StartsWith("'") -and $value.EndsWith("'") -and $value.Length -ge 2) {
            $value = [regex]::Replace($value.Substring(1, $value.Length - 2), '\\([\\''])', { param($m) $m.Groups[1].Value })
        } elseif ($value.StartsWith('"') -and $value.EndsWith('"') -and $value.Length -ge 2) {
            $value = [regex]::Replace($value.Substring(1, $value.Length - 2), '\\([\\"''abfnrtv])', {
                param($m) switch ($m.Groups[1].Value) { 'n' { "`n" } 'r' { "`r" } 't' { "`t" } 'a' { "`a" } 'b' { "`b" } 'f' { "`f" } 'v' { "`v" } default { $m.Groups[1].Value } }
            })
        } else { $value = [regex]::Replace($value, '\s+#.*$', '').TrimEnd() }
        $bindings.Add([pscustomobject]@{ Key = $key; Value = $value.Replace('${:-}', ''); HasValue = $match.Groups['value'].Success
            Index = $match.Index; Length = $match.Length; EndOfLine = $match.Groups['eol'].Value })
    }
    return ,$bindings
}
function Update-EnvBindings([string]$Text, $Bindings, [Collections.IDictionary]$Replacement) {
    $builder = [Text.StringBuilder]::new()
    $updated = @{}
    $offset = 0
    foreach ($binding in $Bindings) {
        [void]$builder.Append($Text, $offset, ($binding.Index - $offset))
        if ($binding.HasValue -and -not $updated.ContainsKey($binding.Key)) {
            [void]$builder.Append($Replacement[$binding.Key]).Append($binding.EndOfLine)
            $updated[$binding.Key] = $true
        }
        $offset = $binding.Index + $binding.Length
    }
    [void]$builder.Append($Text, $offset, ($Text.Length - $offset))
    foreach ($key in $Replacement.Keys) {
        if ($updated.ContainsKey($key)) { continue }
        if ($builder.Length -gt 0 -and $builder[$builder.Length - 1] -notin @("`n", "`r")) { [void]$builder.Append("`n") }
        [void]$builder.Append($Replacement[$key]).Append("`n")
    }
    return $builder.ToString()
}
# End dotenv settings
# Begin 64-bit handoff
function Invoke-Native64BitBootstrap {
    param(
        [Parameter(Mandatory = $true)][string]$ScriptText,
        [Parameter(Mandatory = $true)][string]$WorkDirectory,
        [string]$PinnedCommit = '',
        [string]$NativePowerShell = (Join-Path ([Environment]::GetFolderPath('Windows')) 'Sysnative\WindowsPowerShell\v1.0\powershell.exe')
    )
    if (-not (Test-Path -LiteralPath $NativePowerShell -PathType Leaf)) {
        throw 'Only Windows x64 with 64-bit PowerShell is supported.'
    }
    $relaunchScript = Join-Path $WorkDirectory 'bootstrap-source.ps1'
    [IO.File]::WriteAllText($relaunchScript, $ScriptText, [Text.UTF8Encoding]::new($true))
    $argsList = [Collections.Generic.List[string]]@('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $relaunchScript)
    if ($PinnedCommit) {
        $argsList.Add('-Commit')
        $argsList.Add($PinnedCommit)
    }
    $previousErrorPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $NativePowerShell @argsList
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorPreference
    }
    if ($exitCode -ne 0) {
        throw "64-bit PowerShell bootstrap failed with exit code $exitCode."
    }
}
# End 64-bit handoff
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run this bootstrap from an elevated PowerShell window.' }
$osArch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
if (-not [Environment]::Is64BitOperatingSystem -or $osArch -ine 'AMD64') { throw 'Only Windows x64 is supported.' }
$trustedSids = @('S-1-5-18', 'S-1-5-32-544', 'S-1-3-0', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464', $identity.User.Value)
function Assert-TrustedItem([string]$Path, [bool]$Ancestor, [bool]$Secret = $false) {
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "Untrusted reparse path: $Path" }
    $acl = Get-Acl -LiteralPath $Path
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $trustedSids) { throw "Untrusted owner: $Path" }
    $mask = [int][Security.AccessControl.FileSystemRights]::Delete -bor [int][Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor [int][Security.AccessControl.FileSystemRights]::ChangePermissions -bor [int][Security.AccessControl.FileSystemRights]::TakeOwnership -bor 0x10000000
    if (-not $Ancestor) { $mask = $mask -bor [int][Security.AccessControl.FileSystemRights]::Write -bor 0x40000000 }
    if ($Secret) { $mask = $mask -bor [int][Security.AccessControl.FileSystemRights]::ReadData -bor [int]::MinValue }
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($Ancestor -and (($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -ne 0)) { continue }
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $trustedSids -and (([int]$rule.FileSystemRights -band $mask) -ne 0)) { throw "Untrusted write access: $Path" }
    }
}
# Begin Python alias check
function Assert-TrustedPythonAlias($Item) {
    $targets = @($Item.Target)
    if ($Item.LinkType -ne 'Junction' -or $targets.Count -ne 1) { throw 'Untrusted Python runtime alias.' }
    $runtimeRoot = [IO.Path]::GetFullPath((Join-Path $root '.uv-python')).TrimEnd([IO.Path]::DirectorySeparatorChar)
    $target = [IO.Path]::GetFullPath([string]$targets[0]).TrimEnd([IO.Path]::DirectorySeparatorChar)
    if (-not [string]::Equals([IO.Path]::GetDirectoryName($target), $runtimeRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Untrusted Python runtime alias target.'
    }
    Assert-TrustedItem $target $false
}
# End Python alias check
# End trusted path checks

function Get-ActivationParameterNames([string]$Path) {
    $ast = [scriptblock]::Create([IO.File]::ReadAllText($Path)).Ast
    $ast.ParamBlock.Parameters.Name.VariablePath.UserPath
}

function Invoke-SourceDoctor {
    $activator = Join-Path $root 'scripts/windows/activate_source.ps1'
    $lock = $null
    try {
        try {
            Assert-TrustedItem $root $false
            $lockPath = Join-Path $root '.source-install.lock'
            Assert-TrustedItem $lockPath $false
            $lock = [IO.File]::Open($lockPath, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
            foreach ($relative in @('scripts', 'scripts/windows', 'scripts/windows/activate_source.ps1', '.hwmonitor-mqtt-bootstrap')) {
                Assert-TrustedItem (Join-Path $root $relative) $false
            }
            $parameters = @(Get-ActivationParameterNames $activator)
        } catch { throw 'Cannot inspect a trusted Windows source installation. An installation may be in progress.' }
        if ('Doctor' -notin $parameters) { throw 'The installed Windows source does not support Doctor. Sender state and MQTT are not verified.' }
        & $activator -ProjectRoot $root -Doctor
    } finally { if ($lock) { $lock.Dispose() } }
}

$ancestor = Split-Path -Parent $root
while ($ancestor) {
    Assert-TrustedItem $ancestor $true
    $next = Split-Path -Parent $ancestor
    if ($next -eq $ancestor) { break }
    $ancestor = $next
}
if ($Doctor) {
    if ([IntPtr]::Size -ne 8) { throw 'Run Doctor from elevated 64-bit PowerShell.' }
    Invoke-SourceDoctor
    return
}
if ([IntPtr]::Size -ne 8) {
    $relaunchDir = Join-Path $env:ProgramData ('hwmonitor-mqtt-relaunch-' + [guid]::NewGuid().ToString('N'))
    try {
        New-Item -ItemType Directory -Path $relaunchDir | Out-Null
        $relaunchAcl = [Security.AccessControl.DirectorySecurity]::new()
        $relaunchAcl.SetAccessRuleProtection($true, $false)
        foreach ($sid in @('S-1-5-32-544', 'S-1-5-18')) {
            $rule = [Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new($sid), 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
            $relaunchAcl.AddAccessRule($rule)
        }
        Set-Acl -LiteralPath $relaunchDir -AclObject $relaunchAcl
        $scriptText = if ($PSCommandPath) { [IO.File]::ReadAllText($PSCommandPath) } else { $MyInvocation.MyCommand.ScriptBlock.ToString() }
        Invoke-Native64BitBootstrap -ScriptText $scriptText -WorkDirectory $relaunchDir -PinnedCommit $Commit
    } finally {
        Remove-Item -LiteralPath $relaunchDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    return
}
$temp = Join-Path $env:ProgramData ('hwmonitor-mqtt-stage-' + [guid]::NewGuid().ToString('N'))
$lockHandle = $null
if (Test-Path $root) {
    Assert-TrustedItem $root $false
    foreach ($relative in @('.env', '.hwmonitor-mqtt-bootstrap', '.hwmonitor-mqtt-bootstrap-pending',
            '.source-install.lock', 'scripts', 'package', 'hwmonitor_mqtt', '.venv', '.uv-cache',
            '.uv-python', 'third_party', 'pyproject.toml', 'uv.lock', 'install.sh', '.python-version', 'README.md')) {
        $path = Join-Path $root $relative
        if (Test-Path -LiteralPath $path) {
            Assert-TrustedItem $path $false ($relative -eq '.env')
            if ((Get-Item -LiteralPath $path -Force).PSIsContainer) {
                Get-ChildItem -LiteralPath $path -Force -Recurse | ForEach-Object {
                    if ($relative -eq '.uv-python' -and (($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
                        Assert-TrustedPythonAlias $_
                    } else { Assert-TrustedItem $_.FullName $false }
                }
            }
        }
    }
    $oldInstall = (Test-Path (Join-Path $root 'install.sh')) -and (Test-Path (Join-Path $root 'scripts/windows/install_windows_sender_task.ps1'))
    $compiledInstall = Test-Path (Join-Path $root 'package/sender.exe') -PathType Leaf
    $pendingInstall = (Test-Path (Join-Path $root '.hwmonitor-mqtt-bootstrap-pending')) -and -not (Test-Path (Join-Path $root 'package'))
    if (-not $pendingInstall -and (-not (Test-Path (Join-Path $root '.hwmonitor-mqtt-bootstrap')) -or -not ($oldInstall -or $compiledInstall))) { throw "Refusing to use existing unrecognized directory: $root" }
    if (-not $pendingInstall) {
        $installed = "$(Get-Content -Raw (Join-Path $root '.hwmonitor-mqtt-bootstrap'))".Trim()
        if (-not $installed) { $installed = 'unknown' }
        Write-Output "Installed source: $installed"
    }
    $lockPath = Join-Path $root '.source-install.lock'
    $lockHandle = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
}
try {
    New-Item -ItemType Directory -Path $temp | Out-Null
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in @('S-1-5-32-544', 'S-1-5-18')) {
        $rule = [Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new($sid), 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
        $acl.AddAccessRule($rule)
    }
    Set-Acl -Path $temp -AclObject $acl
    $verified = Get-VerifiedSource -WorkDirectory $temp -PinnedCommit $Commit
    $staged = $verified.Path
    $activator = Join-Path $staged 'scripts/windows/activate_source.ps1'
    $activationParameters = @(Get-ActivationParameterNames $activator)
    if (-not (Test-Path $root)) {
        New-Item -ItemType Directory -Path $root | Out-Null
        $rootAcl = [Security.AccessControl.DirectorySecurity]::new()
        $rootAcl.SetAccessRuleProtection($true, $false)
        foreach ($sid in @('S-1-5-32-544', 'S-1-5-18')) {
            $rule = [Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new($sid), 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
            $rootAcl.AddAccessRule($rule)
        }
        Set-Acl -Path $root -AclObject $rootAcl
        New-Item -ItemType File -Path (Join-Path $root '.hwmonitor-mqtt-bootstrap-pending') | Out-Null
    }
    Assert-TrustedItem $root $false
    if (-not $lockHandle) {
        $lockPath = Join-Path $root '.source-install.lock'
        if (Test-Path -LiteralPath $lockPath) { Assert-TrustedItem $lockPath $false }
        $lockHandle = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    }

    $envFile = Join-Path $root '.env'
    $existingEnv = Test-Path -LiteralPath $envFile
    $envText = ''
    $bindings = @()
    $overwrite = $false
    if ($existingEnv) {
        $envText = [IO.File]::ReadAllText($envFile, [Text.UTF8Encoding]::new($false, $true))
        $bindings = Get-EnvBindings $envText
        $saved = @{}
        foreach ($binding in $bindings) { $saved[$binding.Key] = $binding.Value }
        foreach ($entry in @(@('BROKER_HOST', 'MQTT broker host'), @('BROKER_PORT', 'MQTT broker port'), @('MQTT_USER', 'MQTT username'))) {
            $shown = if ($saved[$entry[0]]) { $saved[$entry[0]] -replace '[\p{Cc}\p{Cf}]', ' ' } else { '(not set)' }
            Write-Output "$($entry[1]): $shown"
        }
        $presence = if ($saved['MQTT_PASS']) { 'set' } else { 'not set' }
        Write-Output "MQTT password: $presence"
        try { $answer = Read-Host 'Overwrite MQTT settings? [y/N]' } catch {
            if ($_.FullyQualifiedErrorId -ne 'InvalidOperation,Microsoft.PowerShell.Commands.ReadHostCommand') { throw }
            $answer = ''
        }
        $overwrite = "$answer".Trim() -in @('y', 'yes')
    }
    if (-not $existingEnv -or $overwrite) {
        if ($overwrite -and 'StagedEnv' -notin $activationParameters) {
            throw 'The selected source commit does not support overwriting MQTT settings.'
        }
        $interactive = -not [Console]::IsInputRedirected
        Write-Host 'MQTT setup: enter the broker name or IP, then the port. Press Enter for 1883. Ctrl+C cancels.'
        while ($true) {
            $hostName = Read-Host 'MQTT broker host'
            if ($null -eq $hostName) { throw 'MQTT setup cancelled.' }
            $hostName = $hostName.Trim()
            if ($hostName -cmatch '^[A-Za-z0-9.-]+$') { break }
            if (-not $interactive) { throw 'Use a DNS name or IPv4 address for MQTT broker host.' }
            Write-Host 'Enter a DNS name or IPv4 address, e.g. broker.local, without a URL scheme or port.'
        }
        while ($true) {
            $port = Read-Host 'MQTT broker port [1883]'
            if ($null -eq $port) { throw 'MQTT setup cancelled.' }
            $port = $port.Trim()
            if (-not $port) { $port = '1883' }
            if ($port -match '^[0-9]{1,5}$' -and [int]$port -ge 1 -and [int]$port -le 65535) { break }
            if (-not $interactive) { throw 'MQTT port must be between 1 and 65535.' }
            Write-Host 'Enter a port from 1 to 65535, or press Enter for 1883.'
        }
        Write-Host 'Enter your MQTT credentials. The password is hidden. Leave both blank for anonymous access.'
        $user = Read-Host 'MQTT username'
        $securePassword = Read-Host 'MQTT password' -AsSecureString
        $passwordPtr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
        try { $password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($passwordPtr) }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($passwordPtr) }
        if ($user -match '\$\{[^}]*\}' -or $password -match '\$\{[^}]*\}') {
            throw 'MQTT username and password cannot contain ${...} because the existing dotenv reader expands that syntax.'
        }

        $settings = [ordered]@{
            BROKER_HOST = "BROKER_HOST=$(Quote-EnvValue $hostName)"
            BROKER_PORT = "BROKER_PORT=$(Quote-EnvValue $port)"
            MQTT_USER = "MQTT_USER=$(Quote-EnvValue $user)"
            MQTT_PASS = "MQTT_PASS=$(Quote-EnvValue $password)"
        }
        $content = Update-EnvBindings $envText $bindings $settings
        $envTemp = Join-Path $temp ('.env-' + [guid]::NewGuid().ToString('N'))
        try {
            New-Item -ItemType File -Path $envTemp | Out-Null
            $acl = [Security.AccessControl.FileSecurity]::new()
            $acl.SetAccessRuleProtection($true, $false)
            foreach ($sid in @('S-1-5-32-544', 'S-1-5-18')) {
                $rule = [Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new($sid), 'FullControl', 'Allow')
                $acl.AddAccessRule($rule)
            }
            Set-Acl -Path $envTemp -AclObject $acl
            [IO.File]::WriteAllText($envTemp, $content, [Text.UTF8Encoding]::new($false))
            if ($overwrite) { $stagedEnv = $envTemp; $envTemp = $null }
            else { [IO.File]::Move($envTemp, $envFile) }
        } finally { if ($envTemp) { Remove-Item -LiteralPath $envTemp -Force -ErrorAction SilentlyContinue } }
        Remove-Variable password, securePassword
    }

    $previousErrorPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $activationArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $activator, '-ProjectRoot', $root, '-StagedSource', $staged, '-Source', $verified.Commit)
        if ($overwrite) { $activationArgs += @('-StagedEnv', $stagedEnv) }
        & (Get-Process -Id $PID).Path @activationArgs
        $activatorExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorPreference
    }
    if ($activatorExit -ne 0) {
        throw "Source activation failed with exit code $activatorExit."
    }
    Remove-Item -LiteralPath (Join-Path $root '.hwmonitor-mqtt-bootstrap-pending') -Force -ErrorAction SilentlyContinue
    if ('Doctor' -notin $activationParameters) {
        Write-Warning 'The selected source does not support post-install verification. Sender instances and legacy startup: not verified. MQTT: not verified.'
    }
    Write-Output "Sender source $($verified.Commit) installed and started from $root."
}
finally {
    if ($lockHandle) { $lockHandle.Dispose() }
    Remove-Item -Path $temp -Recurse -Force -ErrorAction SilentlyContinue
}
