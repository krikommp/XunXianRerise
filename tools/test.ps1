param([switch]$Full,[switch]$NoBuild)
$ErrorActionPreference='Stop'
& "$PSScriptRoot/setup.ps1"
$dir=Join-Path (Split-Path $PSScriptRoot -Parent) 'resources'
$hasPack=Test-Path $dir
if ($Full -and !$hasPack) { throw 'Full tests require the offline resource pack.' }
if (!$NoBuild) { & "$PSScriptRoot/build.ps1" }
$paths=@{XX_MAIN_ROOT='server-mb-current.dpk'; XX_FURY_ARCHIVE='server-mb-current.dpk'; XX_SCENE_TEST_ROOT='server-mb-current.dpk'; XX_DYNAMIC_ARCHIVE='scene-tests.tar.gz'; XX_NOTICE_REFERENCE='verification/phase-notices'; XX_EVENT_REFERENCE='verification/participation-method/ordered-events.jsonl'}
$old=@{}
try {
    foreach ($key in @($paths.Keys)+@('XX_TEST_RESOURCE_ROOT','XX_FURY_ROOT','XX_NPC_TEST_ROOT','XX_EVENT_ROOT','XX_SCENE_ID')) {
        $old[$key]=[Environment]::GetEnvironmentVariable($key)
        $value=if ($hasPack -and $paths.ContainsKey($key)) { Join-Path $dir $paths[$key] }
        [Environment]::SetEnvironmentVariable($key,$value)
    }
    $summary=''
    dotnet "$PSScriptRoot/../XunXian.Server/tests/bin/Release/net10.0/Tests.dll" | ForEach-Object { $summary=$_; $_ }
    if ($LASTEXITCODE -or ($Full -and $summary -notmatch ', 0 failed, 0 skipped$')) { throw 'Regression failed or required tests skipped' }
} finally { foreach ($key in $old.Keys) { [Environment]::SetEnvironmentVariable($key,$old[$key]) } }
