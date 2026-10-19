$ErrorActionPreference = 'Stop'

$repositoryPath = $PSScriptRoot
$pythonPath = Join-Path $repositoryPath '.venv\Scripts\python.exe'
$configPath = Join-Path $repositoryPath 'config.json'

if (-not (Test-Path -LiteralPath (Join-Path $repositoryPath 'app\__main__.py'))) {
    throw "No encuentro la aplicacion en: $repositoryPath"
}
if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "No encuentro el entorno Python del proyecto: $pythonPath"
}
if (-not (Test-Path -LiteralPath $configPath)) {
    Write-Host 'No hay configuracion local. Se iniciara el asistente de puesta en marcha.'
    Push-Location -LiteralPath $repositoryPath
    try {
        & $pythonPath -m app setup
        if ($LASTEXITCODE -ne 0) {
            throw "El asistente termino con codigo $LASTEXITCODE."
        }
    }
    finally {
        Pop-Location
    }
    return
}

# Codex Desktop may install its CLI in a versioned directory that is not on PATH.
if (-not (Get-Command codex -ErrorAction SilentlyContinue) -and $env:LOCALAPPDATA) {
    $codexBinRoot = Join-Path $env:LOCALAPPDATA 'OpenAI\Codex\bin'
    if (Test-Path -LiteralPath $codexBinRoot) {
        $codexExecutable = Get-ChildItem -LiteralPath $codexBinRoot -Directory -ErrorAction SilentlyContinue |
            ForEach-Object {
                Get-Item -LiteralPath (Join-Path $_.FullName 'codex.exe') -ErrorAction SilentlyContinue
            } |
            Sort-Object -Property LastWriteTime -Descending |
            Select-Object -First 1
        if ($codexExecutable) {
            $env:PATH = "$($codexExecutable.DirectoryName);$env:PATH"
        }
    }
}

Write-Host 'Iniciando el orquestador. Para detenerlo, pulsa Ctrl+C.'

Push-Location -LiteralPath $repositoryPath
try {
    & $pythonPath -m app run
    if ($LASTEXITCODE -ne 0) {
        throw "La aplicación terminó con código $LASTEXITCODE."
    }
}
finally {
    Pop-Location
}
