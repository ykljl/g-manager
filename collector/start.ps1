param(
    [switch] $InstallOnly,
    [switch] $Test,
    [switch] $Client,
    [switch] $Once,
    [string] $OpenProfile,
    [ValidateSet('chrome', 'edge')]
    [string] $Browser = 'chrome',
    [int] $SetProxyCredential,
    [string] $EnvFile
)

# PowerShell 脚本统一在 D 盘项目中准备采集端，不依赖系统默认 Python。
$ErrorActionPreference = 'Stop'
if (($InstallOnly -and ($Test -or $Client -or $Once -or $OpenProfile -or $SetProxyCredential)) -or
    ($Test -and ($Client -or $Once -or $OpenProfile -or $SetProxyCredential)) -or
    ($Client -and ($Once -or $OpenProfile -or $SetProxyCredential)) -or
    ($Once -and ($OpenProfile -or $SetProxyCredential)) -or
    ($OpenProfile -and $SetProxyCredential)) {
    throw '每次只能选择一种采集端模式。'
}

$GmProjectPath = Split-Path -Parent $PSScriptRoot
$GmRuntimePath = Join-Path $GmProjectPath '.local'
$GmTempPath = Join-Path $GmRuntimePath 'collector-tmp'
$GmVirtualPath = Join-Path $GmRuntimePath 'collector-venv'
$GmSettingsPath = Join-Path $GmRuntimePath 'collector.json'
$GmPythonPath = Join-Path $GmVirtualPath 'Scripts\python.exe'
$GmPipCachePath = Join-Path $GmRuntimePath 'pip-cache'
$GmPlaywrightPath = Join-Path $GmRuntimePath 'playwright'
$GmRequirementsPath = Join-Path $PSScriptRoot 'requirements.txt'
$GmStampPath = Join-Path $GmVirtualPath 'g-manager-requirements.sha256'
$GmEnvBackup = @{}
. (Join-Path $GmProjectPath 'scripts\windows-permissions.ps1')

# 只修改当前进程的环境，结束后恢复调用 PowerShell 的原设置。
function Set-GmProcessVariable([string] $Name, [string] $Value) {
    if (-not $GmEnvBackup.ContainsKey($Name)) {
        $GmEnvBackup[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process')
    }
    [Environment]::SetEnvironmentVariable($Name, $Value, 'Process')
}

try {
    New-Item -ItemType Directory -Force -Path $GmRuntimePath | Out-Null
    Protect-GmPath $GmRuntimePath
    New-Item -ItemType Directory -Force -Path $GmTempPath, $GmPipCachePath, $GmPlaywrightPath | Out-Null
    Set-GmProcessVariable 'TEMP' $GmTempPath
    Set-GmProcessVariable 'TMP' $GmTempPath
    Set-GmProcessVariable 'PIP_CACHE_DIR' $GmPipCachePath
    Set-GmProcessVariable 'PLAYWRIGHT_BROWSERS_PATH' $GmPlaywrightPath
    Set-GmProcessVariable 'PYTHONUTF8' '1'

    if (-not (Test-Path -LiteralPath $GmPythonPath -PathType Leaf)) {
        $GmBaseVersion = & py -3.13 -c 'import platform; print(platform.python_version())'
        if ($LASTEXITCODE -ne 0 -or $GmBaseVersion -ne '3.13.17') {
            throw '请先安装 Python 3.13.17 和 Windows Python Launcher。'
        }
        & py -3.13 -m venv $GmVirtualPath
        if ($LASTEXITCODE -ne 0) { throw '采集端虚拟环境创建失败。' }
    }
    $GmVirtualVersion = & $GmPythonPath -c 'import platform; print(platform.python_version())'
    if ($LASTEXITCODE -ne 0 -or $GmVirtualVersion -ne '3.13.17') {
        throw '采集端虚拟环境要求 Python 3.13.17。'
    }

    # 用依赖文件哈希判断是否需要安装，平时启动无需访问包仓库。
    $GmRequirementsHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $GmRequirementsPath).Hash
    $GmInstalledHash = if (Test-Path -LiteralPath $GmStampPath) {
        (Get-Content -LiteralPath $GmStampPath -Raw).Trim()
    } else { '' }
    if ($GmRequirementsHash -ne $GmInstalledHash) {
        & $GmPythonPath -m pip install --disable-pip-version-check --requirement $GmRequirementsPath
        if ($LASTEXITCODE -ne 0) { throw '采集端依赖安装失败。' }
        Set-Content -LiteralPath $GmStampPath -Value $GmRequirementsHash -Encoding ASCII
    }

    if (-not (Test-Path -LiteralPath $GmSettingsPath)) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'settings.example.json') -Destination $GmSettingsPath
        Write-Host "已生成本机采集配置 $GmSettingsPath"
    }

    if ($InstallOnly) { return }

    $GmEnvPath = if ($EnvFile) { (Resolve-Path -LiteralPath $EnvFile).Path } else { '' }
    if ($GmEnvPath -and -not $Client) {
        # 只读取采集端所需字段，禁止将环境配置文件当作 PowerShell 代码执行。
        foreach ($GmEnvLine in (Get-Content -LiteralPath $GmEnvPath -Encoding UTF8)) {
            if ($GmEnvLine -match '^\s*(GM_COLLECTOR_TOKEN|GM_CLOUD_URL|GM_ADSPOWER_API_KEY|GM_COLLECTOR_CA_FILE)\s*=\s*(.*?)\s*$') {
                Set-GmProcessVariable $Matches[1] $Matches[2]
            }
        }
    }

    Push-Location -LiteralPath $PSScriptRoot
    try {
        if ($Test) {
            & $GmPythonPath -m unittest discover -s tests -v
        } elseif ($Client) {
            $GmClientArguments = @('-m', 'gm_collector.client_window')
            if ($GmEnvPath) { $GmClientArguments += @('--env-file', $GmEnvPath) }
            & $GmPythonPath @GmClientArguments
        } elseif ($OpenProfile) {
            & $GmPythonPath -m gm_collector --open-profile $OpenProfile --browser $Browser
        } elseif ($SetProxyCredential) {
            & $GmPythonPath -m gm_collector --set-proxy-credential $SetProxyCredential
        } elseif ($Once) {
            & $GmPythonPath -m gm_collector --once
        } else {
            & $GmPythonPath -m gm_collector
        }
        if ($LASTEXITCODE -ne 0) { throw ('采集端进程退出，退出码 {0}。' -f $LASTEXITCODE) }
    } finally {
        Pop-Location
    }
} finally {
    foreach ($GmEnvName in $GmEnvBackup.Keys) {
        [Environment]::SetEnvironmentVariable($GmEnvName, $GmEnvBackup[$GmEnvName], 'Process')
    }
}
