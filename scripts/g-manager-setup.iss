; G Manager Windows x64 标准图形化安装向导脚本（Inno Setup 6）
#ifndef AppVersion
  #define AppVersion "0.5.11"
#endif
#ifndef StageDir
  #define StageDir "..\dist\v" + AppVersion
#endif
#ifndef OutputDir
  #define OutputDir StageDir
#endif
#ifndef RepoRoot
  #define RepoRoot "D:\Project_AI\g-manager"
#endif

[Setup]
AppId={{9A6B5C4E-8F2D-4C3A-B1E9-72C8D0F510A4}
AppName=G Manager
AppVersion={#AppVersion}
AppVerName=G Manager v{#AppVersion}
AppPublisher=G Manager
DefaultDirName={code:DefaultInstallDir}
DefaultGroupName=G Manager
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
AppMutex=Local\GManagerDesktopSingleInstance
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
OutputDir={#OutputDir}
OutputBaseFilename=G-Manager-{#AppVersion}-win-x64-Setup
#ifdef IconFile
SetupIconFile={#IconFile}
#endif
UninstallDisplayIcon={app}\G Manager.exe
UninstallDisplayName=G Manager v{#AppVersion}

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"

[Messages]
SetupWindowTitle=安装 %1
SetupAppRunningError=安装程序检测到 %1 正在运行。%n%n请先关闭桌面上已打开的所有旧版 G Manager 窗口，再点击“确定”继续安装，或点击“取消”退出。
WelcomeLabel1=欢迎使用 [name] 安装向导
WelcomeLabel2=即将在您的电脑上安装 [name/Ver]（Windows 64位 x64）。%n%n安装程序会自动把软件部署到您指定的文件夹，并在桌面添加快捷方式，安装完成后直接双击桌面快捷方式即可使用。%n%n建议先关闭正在运行的旧版本窗口，再继续安装。
ClickNext=单击“下一步”继续，或单击“取消”退出安装。
SelectDirLabel3=安装程序将把 [name] 安装到以下文件夹中。
SelectDirBrowseLabel=如果要选择其他文件夹，请单击“浏览(R)...”。推荐安装在 D 盘目录，避免占用 C 盘空间。
SelectComponentsLabel2=请选择要安装的运行版本：
TypesComboLabel=安装版本：
SelectTasksLabel2=请选择在安装 [name] 期间要执行的附加操作，然后单击“下一步”。
ReadyLabel1=安装程序现已准备就绪，即将开始安装 [name]。
FinishedHeadingLabel=[name] 安装完成
FinishedLabelNoIcons=已在您的电脑上安装 [name]。
FinishedLabel=已在您的电脑上安装 [name]。您可以直接双击桌面上的「G Manager」快捷方式启动软件。
ClickFinish=单击“完成”退出安装向导。
ButtonNext=下一步(&N) >
ButtonBack=< 上一步(&B)
ButtonCancel=取消
ButtonFinish=完成(&F)
ButtonInstall=安装(&I)
ButtonBrowse=浏览(&R)...

[Types]
Name: "local"; Description: "Windows 本地版（本机全套运行 · 默认推荐）"
Name: "server"; Description: "服务器版（连接自建云端服务器，无需本机后台）"

[Components]
Name: "local"; Description: "Windows 本地版（独立桌面软件 + 本机环境与采集运行）"; Types: local; Flags: exclusive
Name: "server"; Description: "服务器版（仅桌面工作台，所有检测与保活在服务器运行）"; Types: server; Flags: exclusive

[Tasks]
Name: "desktopicon"; Description: "在桌面自动创建 G Manager 快捷方式"; GroupDescription: "桌面快捷方式："

[Files]
Source: "{#StageDir}\Windows本地版\*"; DestDir: "{app}"; Components: local; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\服务器版\*"; DestDir: "{app}"; Components: server; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\G Manager"; Filename: "{app}\G Manager.exe"; Comment: "G Manager Google 账号地区核验与环境管理"
Name: "{autodesktop}\G Manager"; Filename: "{app}\G Manager.exe"; Tasks: desktopicon; Comment: "双击打开 G Manager"

[Run]
Filename: "{app}\G Manager.exe"; Description: "立即启动 G Manager"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\project-root.txt"

[Code]
function DefaultInstallDir(Param: String): String;
begin
  if DirExists('D:\') then
    Result := 'D:\Program Files\G Manager'
  else
    Result := ExpandConstant('{autopf}\G Manager');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  RepoPath: String;
begin
  if CurStep = ssPostInstall then
  begin
    RepoPath := '{#RepoRoot}';
    if DirExists(RepoPath + '\scripts') then
      SaveStringToFile(ExpandConstant('{app}\project-root.txt'), RepoPath + #13#10, False);
  end;
end;
