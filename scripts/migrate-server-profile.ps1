# 仅导出单个 G Manager 浏览器配置，并通过已登录管理员会话上传到服务器。
param(
  [Parameter(Mandatory=$true)][string]$Site,
  [Parameter(Mandatory=$true)][int]$EnvironmentId,
  [Parameter(Mandatory=$true)][string]$ProfileId,
  [Parameter(Mandatory=$true)][string]$ProfileRoot,
  [Parameter(Mandatory=$true)][string]$AdminSessionCookie,
  [string]$ProxyUsername,
  [string]$ProxyPassword
)
$ErrorActionPreference='Stop'
$root=(Resolve-Path $ProfileRoot).Path
$found=@(Get-ChildItem $root -Directory -Recurse | Where-Object Name -EQ $ProfileId)
if($found.Count -ne 1){throw "Expected exactly one profile named $ProfileId; found $($found.Count)."}
$source=$found[0].FullName
$kind=Split-Path (Split-Path $source -Parent) -Leaf
if($kind -notin @('chrome','edge')){throw 'The selected profile is not Chrome or Edge.'}
if(Get-ChildItem $source -Filter '.g-manager-profile.lock' -ErrorAction SilentlyContinue){throw 'Close the local browser and collector before exporting.'}
$temp=Join-Path $env:TEMP ('gm-profile-'+[guid]::NewGuid().ToString('N')+'.zip')
$zip=$null
try {
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  $files=Get-ChildItem $source -Recurse -File | Where-Object {
    $_.Name -notin @('SingletonLock','SingletonCookie','SingletonSocket','LOCK') -and
    $_.FullName -notmatch '[\\/](Cache|Code Cache|GPUCache|Crashpad|ShaderCache|GrShaderCache|DawnCache)[\\/]'
  }
  if(-not $files){throw 'No profile data was found.'}
  $zip=[System.IO.Compression.ZipFile]::Open($temp,[System.IO.Compression.ZipArchiveMode]::Create)
  foreach($file in $files){
    $relative=$file.FullName.Substring($source.Length).TrimStart('\','/') -replace '\\','/'
    [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip,$file.FullName,"$ProfileId/$relative") | Out-Null
  }
  $zip.Dispose();$zip=$null
  $headers=@{'X-GM-Request'='1';Cookie="gm_session=$AdminSessionCookie"}
  $registry=@{worker_id='server-runner';environments=@($EnvironmentId);include_credentials=$false}|ConvertTo-Json -Depth 4
  $saved=Invoke-RestMethod -Uri "$Site/api/collector/runner/registry" -Method Post -Headers $headers -ContentType 'application/json' -Body $registry
  if(-not $saved.saved){throw 'Could not save the selected runner environment.'}
  $form=@{environment_id="$EnvironmentId";archive=(Get-Item $temp)}
  $result=Invoke-RestMethod -Uri "$Site/api/collector/runner/profile/$ProfileId" -Method Post -Headers $headers -Form $form
  Write-Output "Browser profile uploaded: $($result.kind)/$($result.profile_id). Google may require a new sign-in on the server."
  if($ProxyUsername -or $ProxyPassword){
    if(-not $ProxyUsername -or -not $ProxyPassword){throw 'Provide both proxy username and password.'}
    $proxyId=Read-Host 'Enter the selected environment proxy ID'
    $body=@{proxy_id=[int]$proxyId;username=$ProxyUsername;password=$ProxyPassword}|ConvertTo-Json -Depth 4
    Invoke-RestMethod -Uri "$Site/api/collector/runner/credentials" -Method Post -Headers $headers -ContentType 'application/json' -Body $body | Out-Null
    Write-Output 'Proxy credentials saved in the server private runner volume.'
  }
} finally {
  if($zip){$zip.Dispose()}
  Remove-Item $temp -Force -ErrorAction SilentlyContinue
  $ProxyPassword=$null
}
