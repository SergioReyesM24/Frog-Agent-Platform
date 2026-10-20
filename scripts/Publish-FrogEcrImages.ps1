[CmdletBinding()]
param(
    [string] $ImageTag,
    [switch] $Apply,
    [string] $ConfigPath = 'deploy/kubernetes/config.example.json',
    [string] $TerraformDirectory = (Join-Path $PSScriptRoot '..\infra\terraform\environments\dev')
)

$ErrorActionPreference = 'Stop'
$repositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$terraformPath = (Resolve-Path -LiteralPath $TerraformDirectory).Path
Push-Location $repositoryRoot

function Get-TerraformOutput([string] $Name) {
    $value = & terraform "-chdir=$terraformPath" output -raw $Name
    if ($LASTEXITCODE -ne 0) {
        throw "Could not read Terraform output '$Name'. Run terraform apply first."
    }
    return ($value -join "`n").Trim()
}

function Invoke-Kubectl([string[]] $Arguments) {
    & kubectl @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "kubectl failed: $($Arguments -join ' ')"
    }
}

$temporaryFiles = [System.Collections.Generic.List[string]]::new()
try {
    if ([string]::IsNullOrWhiteSpace($ImageTag)) {
        $workingTree = & git status --porcelain --untracked-files=all
        if ($LASTEXITCODE -ne 0) {
            throw 'Could not inspect the Git working tree.'
        }
        if ($workingTree) {
            throw 'The working tree is not clean. Commit the image source or pass a new unique -ImageTag; ECR tags are immutable.'
        }
        $ImageTag = (& git rev-parse --short=12 HEAD).Trim()
        if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($ImageTag)) {
            throw 'Could not derive an image tag from the current Git commit.'
        }
    }
    if ($ImageTag -notmatch '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$' -or $ImageTag -eq 'latest') {
        throw 'ImageTag must be an immutable-style tag of at most 128 characters and cannot be latest.'
    }

    $region = Get-TerraformOutput 'aws_region'
    $controlPlaneRepository = Get-TerraformOutput 'ecr_control_plane_repository_url'
    $runnerRepository = Get-TerraformOutput 'ecr_agent_runner_repository_url'
    $registry = ($controlPlaneRepository -split '/', 2)[0]
    $controlPlaneImage = "${controlPlaneRepository}:${ImageTag}"
    $runnerImage = "${runnerRepository}:${ImageTag}"

    $loginPassword = & aws ecr get-login-password --region $region
    if ($LASTEXITCODE -ne 0 -or -not $loginPassword) {
        throw 'Could not obtain an ECR login token. Check AWS CLI credentials and ECR permissions.'
    }
    # Write directly to stdin: PowerShell pipelines can change the encoding or
    # append line endings to the ECR token. Never put it in process arguments.
    $dockerLogin = [System.Diagnostics.Process]::new()
    try {
        $dockerCommand = Get-Command docker -CommandType Application -ErrorAction Stop | Select-Object -First 1
        $dockerLogin.StartInfo.FileName = $dockerCommand.Source
        $dockerLogin.StartInfo.Arguments = "login --username AWS --password-stdin $registry"
        $dockerLogin.StartInfo.UseShellExecute = $false
        $dockerLogin.StartInfo.CreateNoWindow = $true
        $dockerLogin.StartInfo.RedirectStandardInput = $true
        $dockerLogin.StartInfo.RedirectStandardOutput = $true
        $dockerLogin.StartInfo.RedirectStandardError = $true
        [void] $dockerLogin.Start()
        # Keep the process handle before it exits so Windows PowerShell can
        # reliably retrieve the exit code even for a short-lived login process.
        $dockerHandle = $dockerLogin.Handle
        $dockerOutput = $dockerLogin.StandardOutput.ReadToEndAsync()
        $dockerError = $dockerLogin.StandardError.ReadToEndAsync()
        $loginBytes = [Text.Encoding]::UTF8.GetBytes(($loginPassword -join "").Trim())
        $dockerLogin.StandardInput.BaseStream.Write($loginBytes, 0, $loginBytes.Length)
        $dockerLogin.StandardInput.BaseStream.Close()
        $dockerLogin.WaitForExit()
        $dockerExitCode = $dockerLogin.ExitCode
        $dockerDetails = (($dockerOutput.GetAwaiter().GetResult(), $dockerError.GetAwaiter().GetResult()) -join "`n").Trim()
        if ($loginPassword) {
            $dockerDetails = $dockerDetails.Replace(($loginPassword -join "").Trim(), '[REDACTED]')
        }
        if ($dockerExitCode -ne 0) {
            throw "Docker could not log in to '$registry' (exit code: $dockerExitCode). $dockerDetails"
        }
        if ($dockerDetails) { Write-Output $dockerDetails }
    }
    finally {
        $loginPassword = $null
        $loginBytes = $null
        $dockerLogin.Dispose()
    }

    & docker build -f Dockerfile.control-plane -t $controlPlaneImage .
    if ($LASTEXITCODE -ne 0) { throw 'Control-plane image build failed.' }
    & docker build -f Dockerfile.runner -t $runnerImage .
    if ($LASTEXITCODE -ne 0) { throw 'Runner image build failed.' }
    & docker push $controlPlaneImage
    if ($LASTEXITCODE -ne 0) { throw 'Control-plane image push failed.' }
    & docker push $runnerImage
    if ($LASTEXITCODE -ne 0) { throw 'Runner image push failed.' }

    Write-Output "Published control-plane image: $controlPlaneImage"
    Write-Output "Published runner image: $runnerImage"

    if ($Apply) {
        $resolvedConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path
        $config = Get-Content -Raw -LiteralPath $resolvedConfigPath | ConvertFrom-Json
        if ($null -eq $config.agent_runner -or $config.agent_runner.backend -ne 'kubernetes') {
            throw 'The supplied config must define agent_runner.backend as kubernetes.'
        }
        $config.agent_runner.image = $runnerImage

        $runnerSecretNames = @(
            $config.agent_runner.kubernetes.secrets.PSObject.Properties | ForEach-Object { $_.Value.name }
            $config.review_runner.kubernetes.secrets.PSObject.Properties | ForEach-Object { $_.Value.name }
        ) | Where-Object { -not [string]::IsNullOrWhiteSpace([string] $_) } | Sort-Object -Unique

        Invoke-Kubectl @('apply', '-f', 'deploy/kubernetes/namespace.yaml')
        Invoke-Kubectl @('apply', '-f', 'deploy/kubernetes/eks-auto-mode-network-policy.yaml')
        Invoke-Kubectl @('get', 'secret', 'frog-control-plane', '--namespace', 'frog', '-o', 'name')
        foreach ($secretName in $runnerSecretNames) {
            Invoke-Kubectl @('get', 'secret', $secretName, '--namespace', 'frog-runners', '-o', 'name')
        }

        $temporaryConfig = New-TemporaryFile
        $temporaryConfigMap = New-TemporaryFile
        $temporaryDeployment = New-TemporaryFile
        $temporaryFiles.Add($temporaryConfig.FullName)
        $temporaryFiles.Add($temporaryConfigMap.FullName)
        $temporaryFiles.Add($temporaryDeployment.FullName)

        $configJson = $config | ConvertTo-Json -Depth 100
        [IO.File]::WriteAllText($temporaryConfig.FullName, $configJson, [Text.UTF8Encoding]::new($false))

        $configMapYaml = & kubectl create configmap frog-config `
            --namespace frog `
            "--from-file=config.json=$($temporaryConfig.FullName)" `
            --dry-run=client `
            -o yaml
        if ($LASTEXITCODE -ne 0) {
            throw 'Could not generate the frog-config ConfigMap manifest.'
        }
        [IO.File]::WriteAllText($temporaryConfigMap.FullName, ($configMapYaml -join "`n"), [Text.UTF8Encoding]::new($false))

        $deploymentPath = Join-Path $repositoryRoot 'deploy/kubernetes/control-plane-deployment.yaml'
        $deployment = Get-Content -Raw -LiteralPath $deploymentPath
        $placeholder = 'image: frog-control-plane:dev'
        if (-not $deployment.Contains($placeholder)) {
            throw "Expected image placeholder '$placeholder' in the control-plane Deployment."
        }
        $deployment = $deployment.Replace($placeholder, "image: $controlPlaneImage")
        [IO.File]::WriteAllText($temporaryDeployment.FullName, $deployment, [Text.UTF8Encoding]::new($false))

        Invoke-Kubectl @('apply', '-f', $temporaryConfigMap.FullName)
        Invoke-Kubectl @('apply', '-f', 'deploy/kubernetes/rbac.yaml')
        Invoke-Kubectl @('apply', '-f', 'deploy/kubernetes/network-policy.yaml')
        # Auto Mode runs DNS on each node rather than in kube-dns Pods. Its
        # resolver uses address .10 of the cluster Service CIDR.
        $serviceCidr = Get-TerraformOutput 'cluster_service_cidr'
        $dnsBytes = [Net.IPAddress]::Parse(($serviceCidr -split '/')[0]).GetAddressBytes()
        $dnsBytes[3] += 10
        $dnsCidr = "$([Net.IPAddress]::new($dnsBytes))/32"
        $dnsPolicy = @{
            apiVersion = 'networking.k8s.io/v1'
            kind = 'NetworkPolicy'
            metadata = @{ name = 'runners-eks-dns'; namespace = 'frog-runners' }
            spec = @{
                podSelector = @{}
                policyTypes = @('Egress')
                egress = @(@{
                    to = @(@{ ipBlock = @{ cidr = $dnsCidr } })
                    ports = @(@{ protocol = 'UDP'; port = 53 }, @{ protocol = 'TCP'; port = 53 })
                })
            }
        }
        $dnsPolicy | ConvertTo-Json -Depth 12 | & kubectl apply -f -
        if ($LASTEXITCODE -ne 0) { throw 'Could not apply the EKS Auto Mode DNS policy.' }
        Invoke-Kubectl @('apply', '-f', 'deploy/kubernetes/control-plane-service.yaml')
        Invoke-Kubectl @('apply', '-f', $temporaryDeployment.FullName)
        Invoke-Kubectl @('rollout', 'restart', 'deployment/frog', '--namespace', 'frog')
        Invoke-Kubectl @('rollout', 'status', 'deployment/frog', '--namespace', 'frog', '--timeout=5m')
    }
}
finally {
    foreach ($temporaryFile in $temporaryFiles) {
        Remove-Item -LiteralPath $temporaryFile -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}
