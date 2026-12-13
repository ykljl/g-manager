param(
    [ValidateSet('patch','minor','major')][string] $Bump = 'patch',
    [string] $Version,
    [string] $Notes
)
$ErrorActionPreference = 'Stop'
$GmRoot = Split-Path -Parent $PSScriptRoot
$GmData = Join-Path $GmRoot '.local'
$GmBuild = Join-Path $GmData 'windows-build'
$GmEnvironment = Join-Path $GmData 'windows-build-venv'
$GmPython = Join-Path $GmEnvironment 'Scripts\python.exe'

# 保护数据目录，构建依赖、工作文件与缓存均保留在项目 D 盘目录。
. (Join-Path $PSScriptRoot 'windows-permissions.ps1')
[void][IO.Directory]::CreateDirectory($GmData)
Protect-GmPath $GmData
[void][IO.Directory]::CreateDirectory($GmBuild)
$GmOriginal = @{}
foreach ($GmName in 'TEMP','TMP','PIP_CACHE_DIR','PYINSTALLER_CONFIG_DIR','PYTHONUTF8') {
    $GmOriginal[$GmName] = [Environment]::GetEnvironmentVariable($GmName, 'Process')
}
$env:TEMP = $GmBuild
$env:TMP = $GmBuild
$env:PIP_CACHE_DIR = Join-Path $GmData 'pip-cache'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $GmBuild 'cache'
$env:PYTHONUTF8 = '1'
try {
    if (-not (Test-Path -LiteralPath $GmPython)) {
        & py -3.13 -m venv $GmEnvironment
        if ($LASTEXITCODE) { throw 'Unable to create the Windows build environment.' }
    }
    & $GmPython -c "import sys; sys.exit(sys.version_info[:3] != (3, 13, 17))"
    if ($LASTEXITCODE) { throw 'Python 3.13.17 is required to build G Manager.' }
    & $GmPython -m pip --disable-pip-version-check install -r (Join-Path $GmRoot 'collector\requirements-build.txt')
    if ($LASTEXITCODE) { throw 'Unable to install the Windows build dependencies.' }
    $GmArgs = @((Join-Path $PSScriptRoot 'release_windows.py'), '--bump', $Bump.ToLowerInvariant())
    if ($Version) { $GmArgs += "--version=$Version" }
    if ($Notes) { $GmArgs += "--notes=$Notes" }
    $GmTag = & $GmPython @GmArgs | Select-Object -Last 1
    if ($LASTEXITCODE -or $GmTag -notmatch '^v\d+\.\d+\.\d+$') { throw 'Unable to package the Windows app.' }
    $GmBundle = Join-Path (Join-Path $GmRoot 'dist') $GmTag
    $GmServerDir = Join-Path $GmBundle '服务器版'
    $GmLocalDir = Join-Path $GmBundle 'Windows本地版'
    # 在项目根目录生成清晰的双版本快捷方式：分别指向版本目录内的服务器版与 Windows 本地版子目录。
    $GmServerExe = Join-Path $GmServerDir 'G Manager.exe'
    $GmLocalExe = Join-Path $GmLocalDir 'G Manager.exe'
    $GmShell = New-Object -ComObject WScript.Shell
    foreach ($entry in @(
        @{ Name = 'G Manager.lnk'; Target = $GmServerExe; WorkDir = $GmServerDir; Args = ''; Desc = "G Manager $GmTag (服务器版)" },
        @{ Name = 'G Manager (服务器版).lnk'; Target = $GmServerExe; WorkDir = $GmServerDir; Args = ''; Desc = "G Manager $GmTag · 连接甲骨文服务器" },
        @{ Name = 'G Manager (Windows 本地版).lnk'; Target = $GmLocalExe; WorkDir = $GmLocalDir; Args = '--local'; Desc = "G Manager $GmTag · 纯桌面本地版（自动启停本机服务）" }
    )) {
        $GmShortcut = $GmShell.CreateShortcut((Join-Path $GmRoot $entry.Name))
        $GmShortcut.TargetPath = $entry.Target
        $GmShortcut.Arguments = $entry.Args
        $GmShortcut.WorkingDirectory = $entry.WorkDir
        $GmShortcut.IconLocation = "$($entry.Target),0"
        $GmShortcut.Description = $entry.Desc
        $GmShortcut.Save()
    }
    Write-Host $GmServerExe
} finally {
    foreach ($GmName in $GmOriginal.Keys) {
        [Environment]::SetEnvironmentVariable($GmName,$GmOriginal[$GmName],'Process')
    }
}
