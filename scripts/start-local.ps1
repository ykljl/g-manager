[CmdletBinding()]
param([switch] $InstallOnly, [switch] $SkipBuild)

$ErrorActionPreference = 'Stop'
$GmRoot = Split-Path -Parent $PSScriptRoot
$GmRun = Join-Path $GmRoot '.local'
$GmEnvFile = Join-Path $GmRun 'server.env'
$GmEvidence = Join-Path $GmRun 'evidence'
$GmPython = Join-Path $GmRun 'server-venv\Scripts\python.exe'
$GmFrontend = Join-Path $GmRoot 'frontend'
$GmBackend = Join-Path $GmRoot 'backend'
$GmDist = Join-Path $GmFrontend 'dist'

# Keep secrets, Python wheels and Node build cache on the selected D: project.
. (Join-Path $PSScriptRoot 'windows-permissions.ps1')
[void][IO.Directory]::CreateDirectory($GmRun)
Protect-GmPath $GmRun
[void][IO.Directory]::CreateDirectory($GmEvidence)
$env:PIP_CACHE_DIR = Join-Path $GmRun 'pip-cache'
$env:npm_config_cache = Join-Path $GmRun 'npm-cache'
$env:PYTHONDONTWRITEBYTECODE = '1'

function New-GmToken {
    $GmBytes = [byte[]]::new(32)
    $GmRandom = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $GmRandom.GetBytes($GmBytes) } finally { $GmRandom.Dispose() }
    return [BitConverter]::ToString($GmBytes).Replace('-', '').ToLowerInvariant()
}

if (-not (Test-Path -LiteralPath $GmEnvFile -PathType Leaf)) {
    $GmFileHandle = [IO.File]::Open($GmEnvFile, [IO.FileMode]::CreateNew)
    $GmFileHandle.Close()
    Protect-GmPath $GmEnvFile
    $GmCredentials = @(
        ('GM_COLLECTOR_TOKEN=' + (New-GmToken)),
        'GM_CLOUD_URL=http://127.0.0.1:8010'
    )
    [IO.File]::WriteAllLines($GmEnvFile, $GmCredentials, [Text.UTF8Encoding]::new($false))
}
$GmLoginFile = Join-Path $GmRun 'admin-login.txt'
& py -3.13 (Join-Path $PSScriptRoot 'setup-admin-login.py') --initialize --env-file $GmEnvFile --credentials $GmLoginFile
if ($LASTEXITCODE -ne 0) { throw 'Unable to initialize the local administrator account.' }
if (Test-Path -LiteralPath $GmLoginFile) { Protect-GmPath $GmLoginFile }
Protect-GmPath $GmEvidence
foreach ($GmLine in Get-Content -LiteralPath $GmEnvFile) {
    if ($GmLine -match '^(GM_ADMIN_USERNAME|GM_ADMIN_PASSWORD_HASH|GM_COLLECTOR_TOKEN|GM_CLOUD_URL)=(.+)$') {
        [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2].Trim(), 'Process')
    }
}

if (-not (Test-Path -LiteralPath $GmPython)) {
    & py -3.13 -c "import sys; sys.exit(sys.version_info[:3] != (3, 13, 17))"
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.13.17 was not found by the Windows Python launcher.' }
    & py -3.13 -m venv (Join-Path $GmRun 'server-venv')
    if ($LASTEXITCODE -ne 0) { throw 'Unable to create the local Python environment.' }
}
& $GmPython -c "import sys; sys.exit(sys.version_info[:3] != (3, 13, 17))"
if ($LASTEXITCODE -ne 0) { throw 'The server environment must use Python 3.13.17.' }
& $GmPython -m pip --disable-pip-version-check install -r (Join-Path $GmBackend 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Backend dependency installation failed.' }
if (-not $SkipBuild) {
    Push-Location $GmFrontend
    try {
        & npm.cmd ci --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed.' }
        & npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed.' }
    } finally { Pop-Location }
}
if (-not (Test-Path -LiteralPath (Join-Path $GmDist 'index.html'))) { throw 'Frontend output missing. Run without -SkipBuild.' }

$env:GM_DATABASE_URL = 'sqlite:///' + (Join-Path $GmRun 'g-manager.sqlite3').Replace('\', '/')
$env:GM_EVIDENCE_DIR = $GmEvidence
$env:GM_STATIC_DIR = $GmDist
$env:GM_DEPLOY_MODE = 'local'
$env:GM_NO_AUTH = '1'
$env:GM_REQUIRE_HTTPS = '0'

# 本地版同时维护本机采集配置文件，并拉起本机采集进程（业务与数据均保留在 Windows 本机）。
$GmCollectorDir = Join-Path $GmRoot 'collector'
$GmCollectorJson = Join-Path $GmRun 'collector.json'
if (-not (Test-Path -LiteralPath $GmCollectorJson -PathType Leaf)) {
    '{"worker_id":"windows-workstation","cloud_url":"http://127.0.0.1:8010","poll_seconds":10,"windows_notifications":true,"browser_profiles":{},"adspower_profiles":[],"proxy_profiles":{},"browser_proxy_bindings":{}}' | Set-Content -LiteralPath $GmCollectorJson -Encoding UTF8
}
$GmCollectorProc = $null
Push-Location $GmBackend
try {
    & $GmPython -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw 'Database migration failed.' }
    if ($InstallOnly) { return }
    $GmCollectorPython = Join-Path $GmRun 'collector-venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $GmCollectorPython -PathType Leaf) {
        $env:PYTHONPATH = $GmCollectorDir
        $GmCollectorProc = Start-Process -FilePath $GmCollectorPython -ArgumentList @('-m', 'gm_collector.cli', '--settings', $GmCollectorJson) -WorkingDirectory $GmCollectorDir -WindowStyle Hidden -PassThru
    }
    Write-Host 'Windows 本地版浏览器入口（免登录即开即用）: http://127.0.0.1:8010/'
    Write-Host 'Windows 本地版软件入口: G Manager (Windows 本地版).lnk'
    Write-Host ('Local admin login file: ' + $GmLoginFile)
    & $GmPython -m uvicorn server.main:app --host 127.0.0.1 --port 8010 --no-access-log --no-proxy-headers
    if ($LASTEXITCODE -ne 0) { throw 'The local server stopped with an error.' }
} finally {
    if ($GmCollectorProc -and -not $GmCollectorProc.HasExited) {
        Stop-Process -Id $GmCollectorProc.Id -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}
