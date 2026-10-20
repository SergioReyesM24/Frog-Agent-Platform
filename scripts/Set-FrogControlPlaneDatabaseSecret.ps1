[CmdletBinding()]
param(
    [string] $TerraformDirectory = (Join-Path $PSScriptRoot '..\infra\terraform\environments\dev')
)

$ErrorActionPreference = 'Stop'
$terraformPath = (Resolve-Path -LiteralPath $TerraformDirectory).Path

function Get-TerraformOutput([string] $Name) {
    $value = & terraform "-chdir=$terraformPath" output -raw $Name
    if ($LASTEXITCODE -ne 0) {
        throw "Could not read Terraform output '$Name'. Run terraform apply first."
    }
    return ($value -join "`n").Trim()
}

$region = Get-TerraformOutput 'aws_region'
$secretArn = Get-TerraformOutput 'rds_master_user_secret_arn'
$hostName = Get-TerraformOutput 'rds_address'
$port = Get-TerraformOutput 'rds_port'
$databaseName = Get-TerraformOutput 'rds_database_name'

$secretJson = & aws secretsmanager get-secret-value `
    --region $region `
    --secret-id $secretArn `
    --query SecretString `
    --output text
if ($LASTEXITCODE -ne 0) {
    throw 'Could not read the AWS-managed RDS secret. Check AWS Secrets Manager access.'
}

$credentials = ($secretJson -join "`n") | ConvertFrom-Json
if ([string]::IsNullOrWhiteSpace([string] $credentials.username) -or
    [string]::IsNullOrEmpty([string] $credentials.password)) {
    throw 'The AWS-managed RDS secret did not contain a username and password.'
}

$encodedUsername = [System.Uri]::EscapeDataString([string] $credentials.username)
$encodedPassword = [System.Uri]::EscapeDataString([string] $credentials.password)
$encodedDatabase = [System.Uri]::EscapeDataString($databaseName)
$databaseUrl = "postgresql+psycopg://${encodedUsername}:${encodedPassword}@${hostName}:${port}/${encodedDatabase}"
$encodedUrl = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($databaseUrl))
$manifest = @{
    apiVersion = 'v1'
    kind       = 'Secret'
    metadata   = @{
        name      = 'frog-control-plane'
        namespace = 'frog'
    }
    type       = 'Opaque'
    data       = @{ 'database-url' = $encodedUrl }
} | ConvertTo-Json -Depth 8

$temporaryManifest = New-TemporaryFile
try {
    [IO.File]::WriteAllText($temporaryManifest.FullName, $manifest, [Text.UTF8Encoding]::new($false))
    & kubectl apply -f $temporaryManifest.FullName
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not apply the frog-control-plane Secret to Kubernetes.'
    }
    Write-Output 'Applied Secret frog-control-plane in namespace frog; the database URL was not printed.'
}
finally {
    Remove-Item -LiteralPath $temporaryManifest.FullName -Force -ErrorAction SilentlyContinue
    $databaseUrl = $null
    $encodedPassword = $null
    $credentials = $null
    $secretJson = $null
}
