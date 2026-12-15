param([string]$ResourceZip)
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot -Parent
if (!(dotnet --list-sdks | Where-Object { $_ -match '^10\.' })) { throw 'Install .NET 10 SDK.' }
if (!$ResourceZip) { $ResourceZip=Join-Path $root 'XunXianRerise-resources.zip' }
$dir=Join-Path $root 'resources'
if (!(Test-Path $dir) -and (Test-Path -LiteralPath $ResourceZip -PathType Leaf)) {
    if ((Get-FileHash -LiteralPath $ResourceZip).Hash -ne '46F54AC783C6763748B196939AA3F2B2304A46AB2993F44D4904EB38C30E2394') { throw 'Resource ZIP checksum mismatch' }
    Expand-Archive -LiteralPath $ResourceZip -DestinationPath $root
}
if (Test-Path $dir) {
    foreach ($line in Get-Content -LiteralPath "$PSScriptRoot/resources.sha256") {
        $hash,$path=$line -split '  ',2
        if ((Get-FileHash -LiteralPath (Join-Path $dir $path)).Hash -ne $hash) { throw "Checksum mismatch: $path" }
    }
    Write-Host 'Offline resource pack verified.'
} elseif ($PSBoundParameters.ContainsKey('ResourceZip')) { throw 'Resource ZIP not found' }
else { Write-Host 'Source-only mode. Optional resource tests will be skipped.' }
