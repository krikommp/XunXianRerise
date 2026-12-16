#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$ClientPath,
    [string]$DpkPath,
    [string]$SaveDirectory,
    [string]$SceneNavigation,
    [ValidateRange(1,65535)][int]$SceneId = 133,
    [ValidateRange(1,65535)][int]$LinePort = 13184,
    [ValidateRange(1,65535)][int]$WorldPort = 15064,
    [ValidateRange(0,120)][int]$LoginDelaySeconds = 0,
    [switch]$NoAutoLogin,
    [switch]$ServerOnly,
    [switch]$NoBuild
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$project = Join-Path $root 'XunXian.Server/src/XunXian.Server/XunXian.Server.csproj'
$app = Join-Path (Split-Path $project -Parent) 'bin/Release/net10.0/Server.dll'
if (!$DpkPath) { $DpkPath = Join-Path $root 'resources/server-mb-current.dpk' }
$dpk = (Resolve-Path -LiteralPath $DpkPath).Path
if ($SceneNavigation) { $SceneNavigation = (Resolve-Path -LiteralPath $SceneNavigation).Path }
if ($LinePort % 4 -or $WorldPort -in @(3100,$LinePort)) { throw 'The line port must be divisible by four and separate from the world port.' }
$linePorts = @(3100,$LinePort) | Select-Object -Unique
foreach ($port in @($linePorts) + @($WorldPort)) {
    if (Get-NetUDPEndpoint -LocalPort $port -ErrorAction SilentlyContinue) { throw "UDP port $port is already in use. Stop the previous test gateway or choose separate ports." }
}

if (!$ServerOnly) {
    if (!$ClientPath) {
        $candidate = Join-Path (Split-Path $root -Parent) 'runtime/xiaosangcun-client-pilot/client-wendao95-bzs-01a268bf/release/tty3d.exe'
        if (Test-Path -LiteralPath $candidate -PathType Leaf) { $ClientPath = $candidate }
        else { $ClientPath = Read-Host 'Path to the local test client tty3d.exe' }
    }
    $ClientPath = (Resolve-Path -LiteralPath $ClientPath).Path
    if ([IO.Path]::GetFileName($ClientPath) -ine 'tty3d.exe') { throw 'Expected tty3d.exe.' }
    if (Get-Process tty3d -ErrorAction SilentlyContinue) { throw 'Close the existing client before starting this test.' }
}
if (!$NoBuild) { dotnet build $project -c Release --nologo; if ($LASTEXITCODE) { throw 'Build failed.' } }
if (!(Test-Path -LiteralPath $app -PathType Leaf)) { throw 'Gateway DLL is missing. Build it first.' }

$state = Join-Path $root '.local-client-test'
if (!$SaveDirectory) { $SaveDirectory = Join-Path $state 'saves' }
$saves = (New-Item -ItemType Directory -Path $SaveDirectory -Force).FullName
$run = (New-Item -ItemType Directory -Path (Join-Path $state ('run-' + (New-Guid))) -Force).FullName
$stdout = Join-Path $run 'server.out.log'
$stderr = Join-Path $run 'server.err.log'
function Quote-Path([string]$path) { '"' + $path.TrimEnd('\') + '"' }
$launch = @((Quote-Path $app),'gateway','--host','127.0.0.1','--port',$WorldPort,'--dpk',(Quote-Path $dpk),'--saves',(Quote-Path $saves),'--scene-id',$SceneId)
foreach ($port in $linePorts) { $launch += @('--line-port',$port) }
if ($SceneNavigation) { $launch += @('--scene-navigation',(Quote-Path $SceneNavigation)) }
$server = Start-Process dotnet -WorkingDirectory $root -ArgumentList ($launch -join ' ') -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru
try {
    $deadline = (Get-Date).AddSeconds(60)
    do {
        if ($server.HasExited) { throw "Gateway exited. See $stderr" }
        $ready = (Get-Content -LiteralPath $stdout -ErrorAction SilentlyContinue) -contains "GATEWAY READY 127.0.0.1:$WorldPort"
        if (!$ready) { Start-Sleep -Milliseconds 250 }
    } until ($ready -or (Get-Date) -ge $deadline)
    if (!$ready) { throw "Gateway startup timed out. See $stderr" }
} catch {
    if (!$server.HasExited) { $server.Kill() }
    throw
}
Write-Host "C# gateway PID $($server.Id); logs: $run"
if ($ServerOnly) { return }

if (!$NoAutoLogin) {
    $account = Read-Host 'Test account (blank skips auto login)'
    if ($account) { $password = Read-Host 'Test password' -AsSecureString }
}
$clientRoot = Split-Path (Split-Path $ClientPath -Parent) -Parent
$info = New-Object Diagnostics.ProcessStartInfo
$info.FileName = $ClientPath
$info.WorkingDirectory = $clientRoot
$info.Arguments = '-g "127.0.0.1:' + $LinePort + ',Xunxian"'
$info.UseShellExecute = $false
$client = [Diagnostics.Process]::Start($info)
Write-Host "Test client PID $($client.Id) -> 127.0.0.1:$LinePort"
if (!$password) { return }

try {
    if ($LoginDelaySeconds -eq 0) {
        [void](Read-Host 'When the login screen appears, click the account field, return here, and press Enter')
    } else {
        Write-Host "Auto login in $LoginDelaySeconds seconds. The account field must have focus."
        Start-Sleep -Seconds $LoginDelaySeconds
    }
    if ($client.HasExited) { throw 'The client exited before login.' }
    Add-Type -AssemblyName System.Windows.Forms
    if (!('LocalLoginWindow' -as [type])) {
        Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class LocalLoginWindow {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
}
'@
    }
    $shell = New-Object -ComObject WScript.Shell
    if (!$shell.AppActivate([int]$client.Id)) { throw 'Could not activate the login window.' }
    Start-Sleep -Milliseconds 250
    function Send-ClientKeys([string]$keys) {
        [uint32]$foregroundId = 0
        [void][LocalLoginWindow]::GetWindowThreadProcessId([LocalLoginWindow]::GetForegroundWindow(),[ref]$foregroundId)
        if ($foregroundId -ne $client.Id) { throw 'Client lost focus. Auto login stopped.' }
        [Windows.Forms.SendKeys]::SendWait($keys)
    }
    function Escape-Keys([string]$text) { [regex]::Replace($text,'[+^%~(){}\[\]]',{ param($match) '{' + $match.Value + '}' }) }
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($password)
    try {
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
        if ($account -match '[\x00-\x1f\x7f]' -or $plain -match '[\x00-\x1f\x7f]') { throw 'Unsupported control character in login fields.' }
        Send-ClientKeys ('^a' + (Escape-Keys $account) + '{TAB}')
        Send-ClientKeys ('^a' + (Escape-Keys $plain) + '{ENTER}')
    } finally {
        $plain = $null
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    }
    Write-Host 'Login submitted. Check the client window for the result.'
} finally { $password.Dispose() }
