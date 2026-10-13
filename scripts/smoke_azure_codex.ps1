param(
    [string]$Image = "frog-agent-runner:latest",
    [string]$Model = "gpt-6-luna",
    [string]$BaseUrl = "https://pruebatasacionpermisos.openai.azure.com/openai/v1"
)

$ErrorActionPreference = "Stop"
$previousKey = [Environment]::GetEnvironmentVariable("AZURE_OPENAI_API_KEY", "Process")
$loadedKeyFromFile = $false

try {
    if (-not $env:AZURE_OPENAI_API_KEY) {
        $envFile = Join-Path (Split-Path $PSScriptRoot -Parent) ".env"
        if (Test-Path -LiteralPath $envFile) {
            $entry = Get-Content -LiteralPath $envFile | Where-Object {
                $_ -match '^\s*AZURE_OPENAI_API_KEY\s*='
            } | Select-Object -First 1
            if ($entry) {
                $value = ($entry -replace '^\s*AZURE_OPENAI_API_KEY\s*=\s*', '').Trim()
                if ($value.Length -ge 2 -and $value.StartsWith('"') -and $value.EndsWith('"')) {
                    $value = $value.Substring(1, $value.Length - 2)
                } elseif ($value.Length -ge 2 -and $value.StartsWith("'") -and $value.EndsWith("'")) {
                    $value = $value.Substring(1, $value.Length - 2)
                }
                $env:AZURE_OPENAI_API_KEY = $value
                $loadedKeyFromFile = $true
            }
        }
    }

    if (-not $env:AZURE_OPENAI_API_KEY) {
        throw "Set AZURE_OPENAI_API_KEY in the process environment or .env before running this smoke test."
    }

    $dockerArgs = @(
        "run", "--rm", "--init", "--interactive", "--read-only",
        "--tmpfs", "/workspace:rw,nosuid,nodev,exec,size=128m,uid=10001,gid=10001",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m",
        "--tmpfs", "/home/runner:rw,nosuid,nodev,size=128m,uid=10001,gid=10001",
        "--tmpfs", "/home/runner/.codex:rw,nosuid,nodev,size=64m,uid=10001,gid=10001",
        "--workdir", "/workspace",
        "--env", "AZURE_OPENAI_API_KEY",
        "--entrypoint", "codex",
        $Image,
        "exec", "--dangerously-bypass-approvals-and-sandbox", "--ephemeral",
        "--skip-git-repo-check", "--json",
        "-c", "model=`"$Model`"",
        "-c", 'model_provider="azure"',
        "-c", 'model_providers.azure.name="Azure OpenAI"',
        "-c", "model_providers.azure.base_url=`"$BaseUrl`"",
        "-c", 'model_providers.azure.env_key="AZURE_OPENAI_API_KEY"',
        "-c", 'model_providers.azure.wire_api="responses"',
        "-c", 'model_providers.azure.requires_openai_auth=false',
        "-"
    )
    $prompt = 'Create or update smoke.txt so it contains exactly AZURE_CODEX_SMOKE_OK. Reply with the filename only.'
    $prompt | & docker @dockerArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Codex Azure smoke test failed with exit code $LASTEXITCODE. Review the Codex JSON output and stderr above."
    }
} finally {
    if ($loadedKeyFromFile) {
        Remove-Item Env:AZURE_OPENAI_API_KEY -ErrorAction SilentlyContinue
    } elseif ($null -ne $previousKey) {
        $env:AZURE_OPENAI_API_KEY = $previousKey
    } else {
        Remove-Item Env:AZURE_OPENAI_API_KEY -ErrorAction SilentlyContinue
    }
}
