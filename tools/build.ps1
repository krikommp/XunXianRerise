$ErrorActionPreference='Stop'
dotnet build "$PSScriptRoot/../XunXian.Server/XunXian.Server.slnx" -c Release --nologo
if ($LASTEXITCODE) { throw 'Build failed' }
