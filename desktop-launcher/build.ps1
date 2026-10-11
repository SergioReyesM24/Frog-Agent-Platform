param(
    [string]$OutputName = 'Iniciar Orquestador.exe'
)

$ErrorActionPreference = 'Stop'

$desktopPath = [Environment]::GetFolderPath([Environment+SpecialFolder]::DesktopDirectory)
$repositoryPath = Split-Path -Parent $PSScriptRoot
$scriptPath = Join-Path $repositoryPath 'Iniciar Orquestador.ps1'
$outputPath = Join-Path $desktopPath $OutputName
$sourcePath = Join-Path $PSScriptRoot 'Program.cs'

if ([IO.Path]::GetFileName($OutputName) -ne $OutputName -or [IO.Path]::GetExtension($OutputName) -ne '.exe') {
    throw 'OutputName debe ser el nombre de un archivo .exe.'
}

if (-not (Test-Path -LiteralPath $scriptPath)) {
    throw "No encuentro el lanzador de PowerShell en el repositorio: $scriptPath"
}

$compilerCandidates = @(
    (Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'),
    (Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe')
)
$compilerPath = $compilerCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1

if (-not $compilerPath) {
    throw 'No encuentro el compilador de .NET Framework (csc.exe).'
}

& $compilerPath /nologo /target:exe "/out:$outputPath" $sourcePath
if ($LASTEXITCODE -ne 0) {
    throw "La compilacion termino con codigo $LASTEXITCODE."
}

Write-Host "Lanzador creado: $outputPath"
