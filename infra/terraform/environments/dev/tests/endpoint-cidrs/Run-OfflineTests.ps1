$ErrorActionPreference = "Stop"

$terraformCommand = Get-Command terraform -ErrorAction Stop
$devDirectory = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\.."))
$tempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
$testDirectory = Join-Path $tempRoot ("frog-endpoint-cidr-tests-" + [guid]::NewGuid().ToString("N"))

New-Item -ItemType Directory -Path $testDirectory | Out-Null

try {
    Copy-Item -LiteralPath (Join-Path $devDirectory "variables.tf") -Destination $testDirectory
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "main.tf") -Destination $testDirectory
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "endpoint-cidrs.tftest.hcl") -Destination $testDirectory

    Push-Location $testDirectory
    try {
        & $terraformCommand.Source test -no-color
        if ($LASTEXITCODE -ne 0) {
            throw "Terraform endpoint CIDR tests failed with exit code $LASTEXITCODE."
        }
    }
    finally {
        Pop-Location
    }
}
finally {
    $resolvedTestDirectory = [System.IO.Path]::GetFullPath($testDirectory)
    $resolvedTempRoot = $tempRoot.TrimEnd([System.IO.Path]::DirectorySeparatorChar) + [System.IO.Path]::DirectorySeparatorChar
    if (-not $resolvedTestDirectory.StartsWith($resolvedTempRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to remove temporary test directory outside the system temp directory: $resolvedTestDirectory"
    }
    Remove-Item -LiteralPath $resolvedTestDirectory -Recurse -Force
}
