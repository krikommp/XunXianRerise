$ErrorActionPreference='Stop'
$app="$PSScriptRoot/../XunXian.Server/src/XunXian.Server/bin/Release/net10.0/Server.dll"
if (!(Test-Path $app)) { & "$PSScriptRoot/build.ps1" | Out-Host }
if ($args.Count) { dotnet $app @args }
else { 'event-status' | dotnet $app worker (Join-Path ([IO.Path]::GetTempPath()) (New-Guid).ToString()) 8 --realtime }
if ($LASTEXITCODE) { throw 'Server exited with an error' }
