[CmdletBinding()]
param(
    [string] $ImageTag,
    [switch] $Apply,
    [string] $ConfigPath = 'deploy/kubernetes/config.example.json',
    [string] $TerraformDirectory = (Join-Path $PSScriptRoot '..\infra\terraform\environments\dev'),
    [string] $KubeconfigPath,
    [string] $ExpectedContext
)

$ErrorActionPreference = 'Stop'
$repositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$terraformPath = (Resolve-Path -LiteralPath $TerraformDirectory).Path
$script:KubectlPrefix = @()
if (-not [string]::IsNullOrWhiteSpace($KubeconfigPath)) {
    if (-not (Test-Path -LiteralPath $KubeconfigPath -PathType Leaf)) {
        throw 'KubeconfigPath must identify an existing dedicated kubeconfig file.'
    }
    $KubeconfigPath = [System.IO.Path]::GetFullPath($KubeconfigPath)
    $script:KubectlPrefix += @('--kubeconfig', $KubeconfigPath)
}
if (-not [string]::IsNullOrWhiteSpace($ExpectedContext)) {
    $script:KubectlPrefix += @('--context', $ExpectedContext)
}
if (-not [string]::IsNullOrWhiteSpace($KubeconfigPath)) {
    if ([string]::IsNullOrWhiteSpace($ExpectedContext)) {
        throw 'ExpectedContext is required when KubeconfigPath is supplied.'
    }
    $prefix = $script:KubectlPrefix
    $currentContext = (& kubectl @prefix config current-context).Trim()
    if ($LASTEXITCODE -ne 0 -or $currentContext -ne $ExpectedContext) {
        throw 'The explicit kubeconfig context does not match ExpectedContext.'
    }
}
Push-Location $repositoryRoot

function Get-TerraformOutput([string] $Name) {
    $value = & terraform "-chdir=$terraformPath" output -raw $Name
    if ($LASTEXITCODE -ne 0) {
        throw "Could not read Terraform output '$Name'. Run terraform apply first."
    }
    return ($value -join "`n").Trim()
}

function Invoke-Kubectl([string[]] $Arguments) {
    $prefix = $script:KubectlPrefix
    & kubectl @prefix @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "kubectl failed: $($Arguments -join ' ')"
    }
}

function Assert-KubeconfigTargetsTerraformCluster([string] $TerraformEndpoint) {
    $prefix = $script:KubectlPrefix
    $selectedEndpoint = & kubectl @prefix config view --minify -o 'jsonpath={.clusters[0].cluster.server}'
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace(($selectedEndpoint -join '').Trim())) {
        throw 'Could not read the API endpoint selected by kubeconfig/context.'
    }
    $selected = ($selectedEndpoint -join '').Trim().TrimEnd('/')
    $expected = $TerraformEndpoint.Trim().TrimEnd('/')
    if (-not [StringComparer]::OrdinalIgnoreCase.Equals($selected, $expected)) {
        throw 'The selected kubeconfig/context does not target the cluster endpoint recorded by Terraform.'
    }
}

function Invoke-AwsJson([string[]] $Arguments) {
    $output = & aws @Arguments --output json 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw 'AWS read-only validation failed; no EKS NodeClass or NodePool was applied.'
    }
    try {
        return ($output -join "`n") | ConvertFrom-Json -ErrorAction Stop
    }
    catch {
        throw 'AWS returned invalid access-entry metadata; no EKS NodeClass or NodePool was applied.'
    }
}

function Get-FrogRunnerNodePool {
    $nodePoolPath = Join-Path $repositoryRoot 'deploy/kubernetes/frog-runners-nodepool.yaml'
    $prefix = $script:KubectlPrefix
    $raw = & kubectl @prefix create --dry-run=client -f $nodePoolPath -o json
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not render the dedicated Frog runner NodePool.'
    }
    try {
        $nodePool = ($raw -join "`n") | ConvertFrom-Json -ErrorAction Stop
    }
    catch {
        throw 'The Frog runner NodePool JSON was invalid.'
    }
    $labels = $nodePool.spec.template.metadata.labels
    $labelProperties = @($labels.PSObject.Properties)
    $nodeClassRef = $nodePool.spec.template.spec.nodeClassRef
    if (
        $labelProperties.Count -eq 0 -or
        [string]::IsNullOrWhiteSpace([string] $nodePool.metadata.name) -or
        $nodeClassRef.group -ne 'eks.amazonaws.com' -or
        $nodeClassRef.kind -ne 'NodeClass' -or
        [string]::IsNullOrWhiteSpace([string] $nodeClassRef.name)
    ) {
        throw 'The runner NodePool must define labels, a name, and an EKS NodeClass reference.'
    }
    $selector = @{}
    foreach ($label in $labelProperties) {
        if ([string]::IsNullOrWhiteSpace([string] $label.Name) -or [string]::IsNullOrWhiteSpace([string] $label.Value)) {
            throw 'The runner NodePool contains an empty template label.'
        }
        $selector[[string] $label.Name] = [string] $label.Value
    }
    return [pscustomobject]@{
        Name = [string] $nodePool.metadata.name
        NodeClassName = [string] $nodeClassRef.name
        NodeSelector = $selector
        ManifestPath = $nodePoolPath
    }
}

function Get-DefaultAutoModeNodeClass {
    $raw = Invoke-Kubectl @('get', 'nodeclass', 'default', '-o', 'json')
    try {
        $nodeClass = ($raw -join "`n") | ConvertFrom-Json -ErrorAction Stop
    }
    catch {
        throw 'Could not read the managed EKS Auto Mode default NodeClass.'
    }
    if (
        $nodeClass.apiVersion -ne 'eks.amazonaws.com/v1' -or
        $nodeClass.kind -ne 'NodeClass' -or
        $nodeClass.metadata.name -ne 'default' -or
        [string]::IsNullOrWhiteSpace([string] $nodeClass.spec.role) -or
        @($nodeClass.spec.subnetSelectorTerms).Count -eq 0 -or
        @($nodeClass.spec.securityGroupSelectorTerms).Count -eq 0
    ) {
        throw 'The default NodeClass lacks the EKS role/subnet/security-group configuration needed to clone it.'
    }
    return $nodeClass
}

function Assert-ExistingAutoNodeAccessEntry($NodeClass, [string] $ClusterName, [string] $Region) {
    $roleLeaf = ([string] $NodeClass.spec.role -split '/')[-1]
    $entries = Invoke-AwsJson @(
        'eks', 'list-access-entries', '--region', $Region, '--cluster-name', $ClusterName
    )
    $matchingPrincipals = @($entries.accessEntries | Where-Object {
        (([string] $_ -split '/')[-1]) -eq $roleLeaf
    })
    if ($matchingPrincipals.Count -ne 1) {
        throw 'The default NodeClass role has no unique existing EKS Access Entry; stop before applying a custom NodeClass.'
    }

    $principalArn = [string] $matchingPrincipals[0]
    $entry = Invoke-AwsJson @(
        'eks', 'describe-access-entry', '--region', $Region,
        '--cluster-name', $ClusterName, '--principal-arn', $principalArn
    )
    if ($entry.accessEntry.type -ne 'EC2') {
        throw 'The default NodeClass Access Entry is not type EC2; stop before applying a custom NodeClass.'
    }

    $associations = Invoke-AwsJson @(
        'eks', 'list-associated-access-policies', '--region', $Region,
        '--cluster-name', $ClusterName, '--principal-arn', $principalArn
    )
    $autoNodePolicy = @($associations.associatedAccessPolicies | Where-Object {
        ([string] $_.policyArn).EndsWith('/AmazonEKSAutoNodePolicy', [System.StringComparison]::Ordinal) -and
        $_.accessScope.type -eq 'cluster'
    })
    if ($autoNodePolicy.Count -ne 1) {
        throw 'The existing EC2 Access Entry lacks the cluster-scoped AmazonEKSAutoNodePolicy; no IAM changes were made.'
    }
}

function Ensure-FrogRunnerNodePool($NodePool, [string] $ClusterName, [string] $Region) {
    $source = Get-DefaultAutoModeNodeClass
    Assert-ExistingAutoNodeAccessEntry $source $ClusterName $Region

    # Copy only the live provider configuration so the custom NodeClass keeps
    # the exact role, subnet and security-group selectors used by this cluster.
    $spec = ($source.spec | ConvertTo-Json -Depth 100) | ConvertFrom-Json -ErrorAction Stop
    if ($spec.PSObject.Properties['networkPolicy']) {
        $spec.networkPolicy = 'DefaultDeny'
    }
    else {
        $spec | Add-Member -NotePropertyName networkPolicy -NotePropertyValue 'DefaultDeny'
    }
    $customNodeClass = @{
        apiVersion = $source.apiVersion
        kind = 'NodeClass'
        metadata = @{ name = $NodePool.NodeClassName }
        spec = $spec
    }

    $nodeClassFile = New-TemporaryFile
    $temporaryFiles.Add($nodeClassFile.FullName)
    [IO.File]::WriteAllText(
        $nodeClassFile.FullName,
        ($customNodeClass | ConvertTo-Json -Depth 100),
        [Text.UTF8Encoding]::new($false)
    )
    Invoke-Kubectl @('apply', '--dry-run=client', '-f', $nodeClassFile.FullName) | Out-Null
    Invoke-Kubectl @('apply', '--dry-run=client', '-f', $NodePool.ManifestPath) | Out-Null
    # Check the live EKS CRD schemas for both resources before mutating either.
    Invoke-Kubectl @('apply', '--dry-run=server', '-f', $nodeClassFile.FullName) | Out-Null
    Invoke-Kubectl @('apply', '--dry-run=server', '-f', $NodePool.ManifestPath) | Out-Null

    Invoke-Kubectl @('apply', '-f', $nodeClassFile.FullName)
    Invoke-Kubectl @('wait', '--for=condition=Ready', "nodeclass/$($NodePool.NodeClassName)", '--timeout=5m') | Out-Null
    Invoke-Kubectl @('apply', '-f', $NodePool.ManifestPath)
    Invoke-Kubectl @('wait', '--for=condition=Ready', "nodepool/$($NodePool.Name)", '--timeout=5m') | Out-Null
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
    if ($Apply) {
        Assert-KubeconfigTargetsTerraformCluster (Get-TerraformOutput 'cluster_endpoint')
    }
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
        $clusterName = Get-TerraformOutput 'cluster_name'
        $runnerNodePool = Get-FrogRunnerNodePool
        $runnerNodeSelector = $runnerNodePool.NodeSelector
        $resolvedConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path
        $config = Get-Content -Raw -LiteralPath $resolvedConfigPath | ConvertFrom-Json
        if ($null -eq $config.agent_runner -or $config.agent_runner.backend -ne 'kubernetes') {
            throw 'The supplied config must define agent_runner.backend as kubernetes.'
        }
        $config.agent_runner.image = $runnerImage
        if ($null -eq $config.agent_runner.kubernetes) {
            $config.agent_runner | Add-Member -NotePropertyName kubernetes -NotePropertyValue ([pscustomobject]@{})
        }
        $config.agent_runner.kubernetes | Add-Member `
            -NotePropertyName node_selector -NotePropertyValue $runnerNodeSelector -Force
        $reviewBackend = if ($config.review_runner.backend) { $config.review_runner.backend } else { $config.agent_runner.backend }
        if ($reviewBackend -eq 'kubernetes' -and $null -ne $config.review_runner.kubernetes) {
            $config.review_runner.kubernetes | Add-Member `
                -NotePropertyName node_selector -NotePropertyValue $runnerNodeSelector -Force
        }

        $runnerSecretNames = @(
            $config.agent_runner.kubernetes.secrets.PSObject.Properties | ForEach-Object { $_.Value.name }
            $config.review_runner.kubernetes.secrets.PSObject.Properties | ForEach-Object { $_.Value.name }
        ) | Where-Object { -not [string]::IsNullOrWhiteSpace([string] $_) } | Sort-Object -Unique

        Invoke-Kubectl @('apply', '-f', 'deploy/kubernetes/namespace.yaml')
        Invoke-Kubectl @('apply', '-f', 'deploy/kubernetes/eks-auto-mode-network-policy.yaml')
        Ensure-FrogRunnerNodePool $runnerNodePool $clusterName $region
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

        $kubectlPrefix = $script:KubectlPrefix
        $configMapYaml = & kubectl @kubectlPrefix create configmap frog-config `
            --namespace frog `
            "--from-file=config.json=$($temporaryConfig.FullName)" `
            --dry-run=client `
            -o yaml
        if ($LASTEXITCODE -ne 0) {
            throw 'Could not generate the frog-config ConfigMap manifest.'
        }
        [IO.File]::WriteAllText($temporaryConfigMap.FullName, ($configMapYaml -join "`n"), [Text.UTF8Encoding]::new($false))

        $deploymentPath = Join-Path $repositoryRoot 'deploy/kubernetes/control-plane-deployment.yaml'
        $deploymentJson = & kubectl @kubectlPrefix create --dry-run=client -f $deploymentPath -o json
        if ($LASTEXITCODE -ne 0) {
            throw 'Could not render the control-plane Deployment as JSON.'
        }
        try {
            $deployment = ($deploymentJson -join "`n") | ConvertFrom-Json -ErrorAction Stop
        }
        catch {
            throw 'The control-plane Deployment JSON was invalid.'
        }
        $serverContainers = @($deployment.spec.template.spec.containers | Where-Object { $_.name -eq 'server' })
        if ($serverContainers.Count -ne 1 -or $serverContainers[0].image -ne 'frog-control-plane:dev') {
            throw 'Expected one control-plane server container with the image placeholder.'
        }
        $serverContainers[0].image = $controlPlaneImage
        $deployment.spec.template.spec | Add-Member `
            -NotePropertyName nodeSelector `
            -NotePropertyValue @{ 'karpenter.sh/nodepool' = 'general-purpose' } `
            -Force
        $deploymentJson = $deployment | ConvertTo-Json -Depth 100
        [IO.File]::WriteAllText($temporaryDeployment.FullName, $deploymentJson, [Text.UTF8Encoding]::new($false))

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
        $dnsPolicy | ConvertTo-Json -Depth 12 | & kubectl @kubectlPrefix apply -f -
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
