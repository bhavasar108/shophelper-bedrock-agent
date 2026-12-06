<#
.SYNOPSIS
  Checks the Phase 0 prerequisites for ShopHelper (docs/PHASE0-SETUP.md).
.EXAMPLE
  .\scripts\check-prereqs.ps1          # local tools only
  .\scripts\check-prereqs.ps1 -Aws     # also check AWS sign-in and Bedrock (needs AWS_PROFILE / SSO login)
#>
param([switch]$Aws)

$results = New-Object System.Collections.Generic.List[object]
function Add-Result($Item, $Status, $Detail, $Phase) {
    $results.Add([pscustomobject]@{ Item = $Item; Status = $Status; Detail = $Detail; NeededFrom = $Phase })
}
function Test-Tool($Item, $Cmd, $VersionArgs, $Phase, [switch]$Optional) {
    $c = Get-Command $Cmd -ErrorAction SilentlyContinue
    if (-not $c) {
        if ($Optional) { Add-Result $Item 'OPTIONAL' 'not installed' $Phase } else { Add-Result $Item 'MISSING' 'not installed' $Phase }
        return
    }
    try {
        $v = (& $Cmd @VersionArgs 2>$null | Select-Object -First 1) -as [string]
        Add-Result $Item 'OK' $v.Trim() $Phase
    } catch { Add-Result $Item 'OK' 'installed' $Phase }
}

# Hardware
$ramGb = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
Add-Result 'RAM' ($(if ($ramGb -ge 16) { 'OK' } else { 'LOW' })) "$ramGb GB (16 min, 32 recommended)" 'Phase 1'
$drive = (Get-Location).Drive
$freeGb = [math]::Round($drive.Free / 1GB)
Add-Result "Free disk ($($drive.Name):)" ($(if ($freeGb -ge 30) { 'OK' } else { 'LOW' })) "$freeGb GB (30 min)" 'Phase 1'

# Virtualization: when a hypervisor is already running, Windows hides the CPU flags,
# so HypervisorPresent = True also means virtualization is enabled.
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$hv = (Get-CimInstance Win32_ComputerSystem).HypervisorPresent
if ($hv -or $cpu.VirtualizationFirmwareEnabled) { Add-Result 'Virtualization' 'OK' ($(if ($hv) { 'enabled (hypervisor running)' } else { 'enabled in firmware' })) 'Phase 1' }
else { Add-Result 'Virtualization' 'MISSING' 'enable Intel VT-x / AMD-V in BIOS/UEFI' 'Phase 1' }

# Local tools
Test-Tool 'Git'            'git'       @('--version') 'Phase 1'
$py = Get-Command py -ErrorAction SilentlyContinue
if ($py -and ((& py -3.12 --version 2>$null) -match '3\.12')) { Add-Result 'Python 3.12' 'OK' (& py -3.12 --version) 'Phase 1' }
else { Add-Result 'Python 3.12' 'MISSING' 'py -3.12 not found' 'Phase 1' }
Test-Tool 'VS Code'        'code'      @('--version') 'Phase 1' -Optional
Test-Tool 'Docker CLI'     'docker'    @('--version') 'Phase 1'
if (Get-Command docker -ErrorAction SilentlyContinue) {
    docker info --format '{{.ServerVersion}}' *> $null
    if ($LASTEXITCODE -eq 0) { Add-Result 'Docker engine' 'OK' 'running' 'Phase 1' }
    else { Add-Result 'Docker engine' 'NOT RUNNING' 'start Docker Desktop' 'Phase 1' }
}
Test-Tool 'Ollama'         'ollama'    @('--version') 'Phase 1 Step 12'
try {
    $tags = Invoke-RestMethod -Uri 'http://localhost:11434/api/tags' -TimeoutSec 3
    $names = ($tags.models | ForEach-Object { $_.name }) -join ', '
    Add-Result 'Ollama server + model' ($(if ($names) { 'OK' } else { 'NO MODEL' })) ($(if ($names) { $names } else { 'run: ollama pull qwen3:8b' })) 'Phase 1 Step 12'
} catch { Add-Result 'Ollama server + model' 'NOT RUNNING' 'start Ollama (or the compose "model" profile)' 'Phase 1 Step 12' }
Test-Tool 'Terraform'      'terraform' @('-version') 'Phase 2'
Test-Tool 'tflint'         'tflint'    @('--version') 'Phase 2' -Optional
Test-Tool 'checkov'        'checkov'   @('--version') 'Phase 2' -Optional
Test-Tool 'AWS CLI v2'     'aws'       @('--version') 'Phase 2'
Test-Tool 'Node.js'        'node'      @('--version') 'Phase 2 (AgentCore CLI)' -Optional

if (Test-Path "$PSScriptRoot\..\local\.env") { Add-Result 'local\.env' 'OK' 'present' 'Phase 1' }
else { Add-Result 'local\.env' 'MISSING' 'Copy-Item local\.env.example local\.env' 'Phase 1' }
if (Test-Path "$PSScriptRoot\..\.env") { Add-Result '.env (credentials)' 'OK' 'present, git-ignored' 'Phase 1' }
else { Add-Result '.env (credentials)' 'MISSING' 'Copy-Item .env.example .env' 'Phase 1' }
$hooks = git -C "$PSScriptRoot\.." config core.hooksPath 2>$null
if ($hooks -eq '.githooks') { Add-Result 'Secret-guard hook' 'OK' 'pre-commit blocks account IDs/keys' 'Phase 1' }
else { Add-Result 'Secret-guard hook' 'MISSING' 'git config core.hooksPath .githooks' 'Phase 1' }

# AWS (opt-in)
if ($Aws) {
    if (Test-Path "$PSScriptRoot\..\.env") { . "$PSScriptRoot\load-env.ps1" | Out-Null }
    if (-not (Get-Command aws -ErrorAction SilentlyContinue)) {
        Add-Result 'AWS sign-in' 'MISSING' 'install AWS CLI first' 'Phase 2'
    } else {
        $id = aws sts get-caller-identity --output json 2>$null | ConvertFrom-Json
        if (-not $id) { Add-Result 'AWS sign-in' 'FAIL' 'run: aws sso login --profile shophelper-dev' 'Phase 2' }
        elseif ($id.Arn -match ':root$') { Add-Result 'AWS sign-in' 'WARN' 'signed in as ROOT - use your SSO user' 'Phase 2' }
        else { Add-Result 'AWS sign-in' 'OK' ($id.Arn -replace '\d{12}', '************') 'Phase 2' }
        if ($id) {
            if (-not $env:AWS_ACCOUNT_ID) { Add-Result 'Account matches .env' 'CHECK' 'set AWS_ACCOUNT_ID in .env' 'Phase 2' }
            elseif ($env:AWS_ACCOUNT_ID -eq $id.Account) { Add-Result 'Account matches .env' 'OK' 'signed in to the account in .env' 'Phase 2' }
            else { Add-Result 'Account matches .env' 'FAIL' 'signed in to a DIFFERENT account than AWS_ACCOUNT_ID' 'Phase 2' }
        }
        $region = aws configure get region 2>$null
        Add-Result 'AWS region' ($(if ($region -eq 'us-east-1') { 'OK' } else { 'CHECK' })) "$region (spec uses us-east-1)" 'Phase 2'
        if ($id) {
            $ergo = aws bedrock list-foundation-models --query "modelSummaries[?contains(to_string(modelName), 'Ergo')].modelId" --output text 2>$null
            Add-Result 'Bedrock: Amazon Ergo' ($(if ($ergo) { 'OK' } else { 'CHECK' })) ($(if ($ergo) { $ergo } else { 'not found in this region - see PHASE0 0.14' })) 'Phase 2'
            $budgets = aws budgets describe-budgets --account-id $id.Account --query "length(Budgets)" --output text 2>$null
            Add-Result 'Cost budget' ($(if ([int]$budgets -ge 1) { 'OK' } else { 'MISSING' })) "$budgets budget(s)" 'Phase 2'
        }
    }
}

$results | Format-Table -AutoSize
$bad = $results | Where-Object { $_.Status -in @('MISSING', 'NOT RUNNING', 'FAIL', 'LOW', 'NO MODEL') }
if ($bad) { Write-Host "$($bad.Count) item(s) need attention. See docs\PHASE0-SETUP.md." -ForegroundColor Yellow; exit 1 }
Write-Host 'All required items OK.' -ForegroundColor Green
