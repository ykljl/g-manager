# 限制新建项目的本地令牌、浏览器会话目录和数据。
function Protect-GmPath([string] $GmPath) {
    $GmItem = Get-Item -LiteralPath $GmPath -Force
    if ($GmItem.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'The G Manager data path must not be a symbolic link or junction.'
    }
    # DACL 只给 Windows 当前用户和 SYSTEM 访问权限，并让新建子目录继承。
    $GmDirectory = $GmItem.PSIsContainer
    $GmAcl = if ($GmDirectory) { [Security.AccessControl.DirectorySecurity]::new() } else { [Security.AccessControl.FileSecurity]::new() }
    $GmAcl.SetAccessRuleProtection($true, $false)
    $GmInheritance = if ($GmDirectory) { 'ContainerInherit,ObjectInherit' } else { 'None' }
    $GmIdentities = @([Security.Principal.WindowsIdentity]::GetCurrent().User, [Security.Principal.SecurityIdentifier]::new('S-1-5-18'))
    foreach ($GmIdentity in $GmIdentities) {
        $GmRule = [Security.AccessControl.FileSystemAccessRule]::new($GmIdentity, 'FullControl', $GmInheritance, 'None', 'Allow')
        $GmAcl.AddAccessRule($GmRule)
    }
    # 只写 DACL，兼容 Windows PowerShell 5.1 与 PowerShell 7。
    if ($PSVersionTable.PSEdition -eq 'Desktop') {
        $GmItem.SetAccessControl($GmAcl)
    } else {
        [IO.FileSystemAclExtensions]::SetAccessControl($GmItem, $GmAcl)
    }
}
