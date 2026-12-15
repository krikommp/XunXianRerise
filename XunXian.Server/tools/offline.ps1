param(
    [Parameter(Mandatory)][string]$DotnetRoot,
    [string]$Compiler = "$env:ProgramFiles\Microsoft Visual Studio\18\Professional\MSBuild\Current\Bin\Roslyn\csc.exe",
    [switch]$ModulesOnly,
    [switch]$BuildOnly,
    [string[]]$Filter = @()
)
$ErrorActionPreference = 'Stop'
$DotnetRoot = (Resolve-Path $DotnetRoot).Path
$runtime = Get-ChildItem "$DotnetRoot\shared\Microsoft.NETCore.App" -Directory -Filter '10.0.*' |
    Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
if (!$runtime) { throw 'Missing .NET 10 runtime' }
$refs = foreach ($dll in (Get-ChildItem $runtime.FullName -Filter '*.dll')) {
    try { [void][Reflection.AssemblyName]::GetAssemblyName($dll.FullName); '/reference:"' + $dll.FullName + '"' }
    catch [BadImageFormatException] { continue }
}
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $out = if ($ModulesOnly) { 'bin/modules' } else { 'bin/offline' }
    New-Item $out -ItemType Directory -Force | Out-Null
    $refs | Set-Content "$out/refs.rsp" -Encoding UTF8
    $options = @('/noconfig','/nologo','/nostdlib+','/langversion:14','/nullable:enable','/utf8output','/debug:portable','/optimize+',"@$out/refs.rsp")
    $config = '{"runtimeOptions":{"tfm":"net10.0","framework":{"name":"Microsoft.NETCore.App","version":"10.0.0"}}}'
    if ($ModulesOnly) {
        $sources = @('src/Usings.cs','src/Modules/*.cs','tests/ModulesTests.cs','tests/Runner.cs')
    } else {
        $serverSources = Get-ChildItem src -Recurse -File -Filter '*.cs' |
            Where-Object { $_.FullName -notmatch '[\\/](obj|bin)[\\/]' } |
            Sort-Object FullName | ForEach-Object { '"' + $_.FullName + '"' }
        $serverSources | Set-Content "$out/server.rsp" -Encoding UTF8
        & $Compiler @options /target:exe "/out:$out/Server.dll" "@$out/server.rsp"
        if ($LASTEXITCODE) { throw 'Server compilation failed' }
        $config | Set-Content "$out/Server.runtimeconfig.json" -Encoding ASCII
        New-Item "$out/fixtures" -ItemType Directory -Force | Out-Null
        Copy-Item 'tests/fixtures/*.txt' "$out/fixtures/"
        $sources = @('src/Usings.cs',"/reference:$out/Server.dll",'tests/*.cs')
    }
    & $Compiler @options /target:exe "/out:$out/Tests.dll" @sources
    if ($LASTEXITCODE) { throw 'Test compilation failed' }
    $config | Set-Content "$out/Tests.runtimeconfig.json" -Encoding ASCII
    if (!$BuildOnly) {
        $env:DOTNET_HOST_PATH = "$DotnetRoot\dotnet.exe"
        & $env:DOTNET_HOST_PATH "$out/Tests.dll" @Filter
        if ($LASTEXITCODE) { throw 'Regression failed' }
    }
} finally { Pop-Location }
