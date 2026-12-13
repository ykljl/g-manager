; *** Inno Setup 6.5.0+ 简体中文语言文件 ***

[LangOptions]
LanguageName=简体中文
LanguageID=$0804
LanguageCodePage=936
DialogFontName=Microsoft YaHei UI
DialogFontSize=9

[Messages]

; *** 应用程序标题
SetupAppTitle=安装程序
SetupWindowTitle=安装 - %1
UninstallAppTitle=卸载
UninstallAppFullTitle=卸载 %1

; *** 通用提示标题
InformationTitle=提示信息
ConfirmTitle=确认
ErrorTitle=错误

; *** 启动器消息
SetupLdrStartupMessage=即将开始安装 %1，是否继续？
LdrCannotCreateTemp=无法创建临时文件，安装已中止
LdrCannotExecTemp=无法在临时目录中执行文件，安装已中止
HelpTextNote=

; *** 启动错误消息
LastErrorMessage=%1。%n%n错误 %2：%3
SetupFileMissing=安装目录中缺少文件 %1。请修正问题或重新获取程序安装包。
SetupFileCorrupt=安装文件已损坏，请重新获取程序安装包。
SetupFileCorruptOrWrongVer=安装文件已损坏，或与当前安装程序版本不兼容。请重新获取程序安装包。
InvalidParameter=命令行传入了无效参数：%n%n%1
SetupAlreadyRunning=安装程序已在运行中。
WindowsVersionNotSupported=本程序不支持当前电脑运行的 Windows 版本。
WindowsServicePackRequired=本程序需要 %1 Service Pack %2 或更高版本。
NotOnThisPlatform=本程序无法在 %1 上运行。
OnlyOnThisPlatform=本程序必须在 %1 上运行。
OnlyOnTheseArchitectures=本程序仅支持安装在以下处理器架构的 Windows 系统上：%n%n%1
WinVersionTooLowError=本程序需要 %1 %2 或更高版本。
WinVersionTooHighError=本程序无法安装在 %1 %2 或更高版本上。
AdminPrivilegesRequired=安装本程序需要管理员权限。
PowerUserPrivilegesRequired=安装本程序需要管理员或 Power Users 组成员权限。
SetupAppRunningError=安装程序检测到 %1 正在运行。%n%n请先关闭桌面上所有正在运行的旧版窗口，再点击“确定”继续，或点击“取消”退出。
UninstallAppRunningError=卸载程序检测到 %1 正在运行。%n%n请先关闭所有正在运行的实例，再点击“确定”继续，或点击“取消”退出。

; *** 安装模式选择
PrivilegesRequiredOverrideTitle=选择安装模式
PrivilegesRequiredOverrideInstruction=请选择安装模式
PrivilegesRequiredOverrideText1=%1 可为所有用户安装（需要管理员权限），或仅为您当前用户安装。
PrivilegesRequiredOverrideText2=%1 可仅为您当前用户安装，或为所有用户安装（需要管理员权限）。
PrivilegesRequiredOverrideAllUsers=为所有用户安装(&A)
PrivilegesRequiredOverrideAllUsersRecommended=为所有用户安装(&A)（推荐）
PrivilegesRequiredOverrideCurrentUser=仅为我安装(&M)
PrivilegesRequiredOverrideCurrentUserRecommended=仅为我安装(&M)（推荐）

; *** 杂项错误
ErrorCreatingDir=安装程序无法创建目录“%1”
ErrorTooManyFilesInDir=无法在目录“%1”中创建文件，因为该目录包含过多文件

; *** 安装程序通用消息
ExitSetupTitle=退出安装
ExitSetupMessage=安装尚未完成。如果现在退出，程序将不会被安装。%n%n您可以稍后再次运行安装程序以完成安装。%n%n确定要退出安装吗？
AboutSetupMenuItem=关于安装程序(&A)...
AboutSetupTitle=关于安装程序
AboutSetupMessage=%1 版本 %2%n%3%n%n%1 主页：%n%4
AboutSetupNote=
TranslatorNote=

; *** 按钮文本
ButtonBack=< 上一步(&B)
ButtonNext=下一步(&N) >
ButtonInstall=安装(&I)
ButtonOK=确定
ButtonCancel=取消
ButtonYes=是(&Y)
ButtonYesToAll=全部是(&A)
ButtonNo=否(&N)
ButtonNoToAll=全部否(&O)
ButtonFinish=完成(&F)
ButtonBrowse=浏览(&R)...
ButtonWizardBrowse=浏览(&R)...
ButtonNewFolder=新建文件夹(&M)

; *** 选择语言对话框
SelectLanguageTitle=选择安装语言
SelectLanguageLabel=请选择安装过程中使用的语言。

; *** 通用向导文本
ClickNext=单击“下一步”继续，或单击“取消”退出安装。
BeveledLabel=
BrowseDialogTitle=浏览文件夹
BrowseDialogLabel=请在下方列表中选择一个文件夹，然后单击“确定”。
NewFolderName=新建文件夹

; *** 欢迎页
WelcomeLabel1=欢迎使用 [name] 安装向导
WelcomeLabel2=即将在您的电脑上安装 [name/ver]。%n%n建议在继续前先关闭其他所有应用程序。

; *** 密码页
WizardPassword=密码验证
PasswordLabel1=此安装过程受密码保护。
PasswordLabel3=请输入密码，然后单击“下一步”继续。密码区分大小写。
PasswordEditLabel=密码(&P)：
IncorrectPassword=输入的密码不正确，请重试。

; *** 许可协议页
WizardLicense=许可协议
LicenseLabel=在继续之前，请阅读以下重要信息。
LicenseLabel3=请阅读以下许可协议。您必须接受此协议的条款才能继续安装。
LicenseAccepted=我接受协议(&A)
LicenseNotAccepted=我不接受协议(&D)

; *** 信息页
WizardInfoBefore=重要说明
InfoBeforeLabel=在继续之前，请阅读以下重要信息。
InfoBeforeClickLabel=准备好继续安装后，请单击“下一步”。
WizardInfoAfter=补充说明
InfoAfterLabel=在继续之前，请阅读以下重要信息。
InfoAfterClickLabel=准备好继续后，请单击“下一步”。

; *** 用户信息页
WizardUserInfo=用户信息
UserInfoDesc=请输入您的信息。
UserInfoName=用户名(&U)：
UserInfoOrg=组织(&O)：
UserInfoSerial=序列号(&S)：
UserInfoNameRequired=必须输入用户名。

; *** 选择目标位置页
WizardSelectDir=选择目标位置
SelectDirDesc=您想将 [name] 安装到何处？
SelectDirLabel3=安装程序将把 [name] 安装到以下文件夹中。
SelectDirBrowseLabel=单击“下一步”继续；如需更换其他文件夹，请单击“浏览”。
DiskSpaceGBLabel=至少需要 [gb] GB 可用磁盘空间。
DiskSpaceMBLabel=至少需要 [mb] MB 可用磁盘空间。
CannotInstallToNetworkDrive=安装程序无法安装到网络驱动器。
CannotInstallToUNCPath=安装程序无法安装到 UNC 网络路径。
InvalidPath=必须输入包含盘符的完整路径，例如：%n%nC:\APP%n%n或以下格式的 UNC 路径：%n%n\\server\share
InvalidDrive=您选择的驱动器或 UNC 共享不可用，请重新选择。
DiskSpaceWarningTitle=磁盘空间不足
DiskSpaceWarning=安装至少需要 %1 KB 可用磁盘空间，但所选磁盘当前仅剩 %2 KB 可用。%n%n是否仍要继续？
DirNameTooLong=文件夹名称或路径过长。
InvalidDirName=文件夹名称无效。
BadDirName32=文件夹名称不能包含以下任何字符：%n%n%1
DirExistsTitle=文件夹已存在
DirExists=文件夹：%n%n%1%n%n已经存在。确定要安装到此文件夹吗？
DirDoesntExistTitle=文件夹不存在
DirDoesntExist=文件夹：%n%n%1%n%n尚未存在。是否立即创建该文件夹？

; *** 选择组件页
WizardSelectComponents=选择安装版本
SelectComponentsDesc=请选择需要安装的运行版本
SelectComponentsLabel2=请勾选要安装的版本，取消勾选不需要的项目，准备好后单击“下一步”。
FullInstallation=完整安装
CompactInstallation=精简安装
CustomInstallation=自定义安装
NoUninstallWarningTitle=组件已存在
NoUninstallWarning=安装程序检测到您的电脑上已安装以下组件：%n%n%1%n%n取消勾选这些组件并不会将其卸载。%n%n确定要继续吗？
ComponentSize1=%1 KB
ComponentSize2=%1 MB
ComponentsDiskSpaceGBLabel=当前选择至少需要 [gb] GB 磁盘空间。
ComponentsDiskSpaceMBLabel=当前选择至少需要 [mb] MB 磁盘空间。

; *** 选择附加任务页
WizardSelectTasks=选择附加任务
SelectTasksDesc=您希望安装程序执行哪些附加任务？
SelectTasksLabel2=请选择在安装 [name] 期间要执行的附加操作，然后单击“下一步”。

; *** 选择开始菜单文件夹页
WizardSelectProgramGroup=选择开始菜单文件夹
SelectStartMenuFolderDesc=安装程序应将快捷方式放在何处？
SelectStartMenuFolderLabel3=安装程序将在以下“开始菜单”文件夹中创建程序快捷方式。
SelectStartMenuFolderBrowseLabel=单击“下一步”继续；如需更换文件夹，请单击“浏览”。
MustEnterGroupName=必须输入文件夹名称。
GroupNameTooLong=文件夹名称或路径过长。
InvalidGroupName=文件夹名称无效。
BadGroupName=文件夹名称不能包含以下任何字符：%n%n%1
NoProgramGroupCheck2=不创建开始菜单文件夹(&D)

; *** 准备安装页
WizardReady=准备安装
ReadyLabel1=安装程序现已准备就绪，即将在您的电脑上安装 [name]。
ReadyLabel2a=单击“安装”开始安装；如需查看或修改设置，请单击“上一步”。
ReadyLabel2b=单击“安装”继续安装。
ReadyMemoUserInfo=用户信息：
ReadyMemoDir=目标安装位置：
ReadyMemoType=安装模式：
ReadyMemoComponents=已选版本：
ReadyMemoGroup=开始菜单文件夹：
ReadyMemoTasks=附加任务：

; *** 下载进度页
DownloadingLabel2=正在下载文件...
ButtonStopDownload=停止下载(&S)
StopDownload=确定要停止下载吗？
ErrorDownloadAborted=下载已中止
ErrorDownloadFailed=下载失败：%1 %2
ErrorDownloadSizeFailed=获取文件大小失败：%1 %2
ErrorProgress=进度无效：%1 / %2
ErrorFileSize=文件大小无效：预期 %1，实际 %2

; *** 解压进度页
ExtractingLabel=正在解压文件...
ButtonStopExtraction=停止解压(&S)
StopExtraction=确定要停止解压吗？
ErrorExtractionAborted=解压已中止
ErrorExtractionFailed=解压失败：%1

; *** 压缩包解压错误
ArchiveIncorrectPassword=压缩包密码不正确
ArchiveIsCorrupted=压缩包已损坏
ArchiveUnsupportedFormat=不支持的压缩包格式

; *** 准备安装阶段
WizardPreparing=正在准备安装
PreparingDesc=安装程序正在准备将 [name] 安装到您的电脑上。
PreviousInstallNotCompleted=此前另一个程序的安装或卸载尚未完成，需要重启电脑后才能继续。%n%n请重启电脑后再运行安装程序完成 [name] 的安装。
CannotContinue=安装无法继续，请单击“取消”退出。
ApplicationsFound=以下程序正在占用需要更新的文件。建议允许安装程序自动关闭这些程序。
ApplicationsFound2=以下程序正在占用需要更新的文件。建议允许安装程序自动关闭这些程序，安装完成后安装程序会尝试重新启动它们。
CloseApplications=自动关闭这些程序(&A)
DontCloseApplications=不要关闭这些程序(&D)
ErrorCloseApplications=安装程序未能自动关闭所有占用的程序。建议您在继续前手动关闭相关程序。
PrepareToInstallNeedsRestart=安装程序必须重启您的电脑。重启后请再次运行安装程序以完成 [name] 的安装。%n%n是否立即重启？

; *** 正在安装页
WizardInstalling=正在安装
InstallingLabel=正在将 [name] 安装到您的电脑上，请稍候...

; *** 安装完成页
FinishedHeadingLabel=[name] 安装向导完成
FinishedLabelNoIcons=已在您的电脑上完成 [name] 安装。
FinishedLabel=已在您的电脑上完成 [name] 安装。您可以通过桌面或开始菜单中的快捷方式启动软件。
ClickFinish=单击“完成”退出安装向导。
FinishedRestartLabel=需要重启您的电脑才能完成 [name] 的安装。是否立即重启？
FinishedRestartMessage=需要重启您的电脑才能完成 [name] 的安装。%n%n是否立即重启？
ShowReadmeCheck=是，立即查看自述文档
YesRadio=是，立即重启电脑(&Y)
NoRadio=否，稍后手动重启(&N)
RunEntryExec=运行 %1
RunEntryShellExec=查看 %1

; *** 换盘提示
ChangeDiskTitle=安装程序需要下一张磁盘
SelectDiskLabel2=请插入磁盘 %1 并单击“确定”。%n%n如果文件位于下方路径之外的其他目录，请输入正确路径或单击“浏览”。
PathLabel=路径(&P)：
FileNotInDir2=在“%2”中找不到文件“%1”。请插入正确的磁盘或选择其他文件夹。
SelectDirectoryLabel=请指定下一张磁盘所在位置。

; *** 安装错误交互
SetupAborted=安装未能完成。%n%n请修正问题后重新运行安装程序。
AbortRetryIgnoreSelectAction=请选择操作
AbortRetryIgnoreRetry=重试(&T)
AbortRetryIgnoreIgnore=忽略错误并继续(&I)
AbortRetryIgnoreCancel=取消安装
RetryCancelSelectAction=请选择操作
RetryCancelRetry=重试(&T)
RetryCancelCancel=取消

; *** 安装状态提示
StatusClosingApplications=正在关闭占用程序...
StatusCreateDirs=正在创建目录...
StatusExtractFiles=正在释放程序文件...
StatusDownloadFiles=正在下载文件...
StatusCreateIcons=正在创建快捷方式...
StatusCreateIniEntries=正在写入配置项...
StatusCreateRegistryEntries=正在写入系统注册表...
StatusRegisterFiles=正在注册组件...
StatusSavingUninstall=正在保存卸载信息...
StatusRunProgram=正在完成最后配置...
StatusRestartingApplications=正在重新启动程序...
StatusRollback=正在回滚更改...

; *** 杂项错误
ErrorInternal2=内部错误：%1
ErrorFunctionFailedNoCode=%1 失败
ErrorFunctionFailed=%1 失败；错误码 %2
ErrorFunctionFailedWithMessage=%1 失败；错误码 %2。%n%3
ErrorExecutingProgram=无法执行文件：%n%1

; *** 注册表错误
ErrorRegOpenKey=打开注册表项失败：%n%1\%2
ErrorRegCreateKey=创建注册表项失败：%n%1\%2
ErrorRegWriteKey=写入注册表项失败：%n%1\%2

; *** INI 错误
ErrorIniEntry=在文件“%1”中写入 INI 配置失败。

; *** 文件复制错误
FileAbortRetryIgnoreSkipNotRecommended=跳过此文件（不推荐）(&S)
FileAbortRetryIgnoreIgnoreNotRecommended=忽略错误并继续（不推荐）(&I)
SourceIsCorrupted=源文件已损坏
SourceDoesntExist=源文件“%1”不存在
SourceVerificationFailed=源文件校验失败：%1
VerificationSignatureDoesntExist=签名文件“%1”不存在
VerificationSignatureInvalid=签名文件“%1”无效
VerificationKeyNotFound=签名文件“%1”使用了未知密钥
VerificationFileNameIncorrect=文件名不匹配
VerificationFileTagIncorrect=文件标签不匹配
VerificationFileSizeIncorrect=文件大小不匹配
VerificationFileHashIncorrect=文件哈希值不匹配
ExistingFileReadOnly2=现有文件被设为只读，无法直接替换。
ExistingFileReadOnlyRetry=移除只读属性并重试(&R)
ExistingFileReadOnlyKeepExisting=保留现有文件(&K)
ErrorReadingExistingDest=读取目标现有文件时发生错误：
FileExistsSelectAction=请选择操作
FileExists2=目标文件已存在。
FileExistsOverwriteExisting=覆盖现有文件(&O)
FileExistsKeepExisting=保留现有文件(&K)
FileExistsOverwriteOrKeepAll=后续冲突均按此处理(&D)
ExistingFileNewerSelectAction=请选择操作
ExistingFileNewer2=目标文件比当前安装程序中的文件更新。
ExistingFileNewerOverwriteExisting=覆盖现有文件(&O)
ExistingFileNewerKeepExisting=保留现有文件（推荐）(&K)
ExistingFileNewerOverwriteOrKeepAll=后续冲突均按此处理(&D)
ErrorChangingAttr=修改现有文件属性时出错：
ErrorCreatingTemp=在目标目录创建临时文件时出错：
ErrorReadingSource=读取源文件时出错：
ErrorCopying=复制文件时出错：
ErrorDownloading=下载文件时出错：
ErrorExtracting=解压文件时出错：
ErrorReplacingExistingFile=替换现有文件时出错：
ErrorRestartReplace=计划重启替换文件失败：
ErrorRenamingTemp=在目标目录重命名临时文件时出错：
ErrorRegisterServer=无法注册 DLL/OCX 组件：%1
ErrorRegSvr32Failed=RegSvr32 执行失败，退出码 %1
ErrorRegisterTypeLib=无法注册类型库：%1

; *** 卸载展示标记
UninstallDisplayNameMark=%1 (%2)
UninstallDisplayNameMarks=%1 (%2, %3)
UninstallDisplayNameMark32Bit=32位
UninstallDisplayNameMark64Bit=64位
UninstallDisplayNameMarkAllUsers=所有用户
UninstallDisplayNameMarkCurrentUser=当前用户

; *** 安装后错误
ErrorOpeningReadme=打开自述文件时出错。
ErrorRestartingComputer=安装程序无法自动重启电脑，请手动重启。

; *** 卸载程序消息
UninstallNotFound=文件“%1”不存在，无法卸载。
UninstallOpenError=无法打开文件“%1”，无法卸载
UninstallUnsupportedVer=当前版本卸载程序无法识别卸载日志“%1”的格式，无法卸载
UninstallUnknownEntry=卸载日志中遇到未知条目（%1）
ConfirmUninstall=确定要彻底卸载 %1 及其所有组件吗？
UninstallOnlyOnWin64=此软件只能在 64 位 Windows 系统上卸载。
OnlyAdminCanUninstall=此软件需要管理员权限才能卸载。
UninstallStatusLabel=正在从您的电脑中移除 %1，请稍候...
UninstalledAll=已成功从您的电脑中卸载 %1。
UninstalledMost=%1 卸载完成。%n%n部分文件或残留项未能自动清除，您可手动删除。
UninstalledAndNeedsRestart=需要重启电脑才能完成 %1 的完全卸载。%n%n是否立即重启？
UninstallDataCorrupted=卸载记录文件“%1”已损坏，无法卸载

; *** 卸载阶段消息
ConfirmDeleteSharedFileTitle=是否移除共享文件？
ConfirmDeleteSharedFile2=系统提示以下共享文件已不再被其他程序使用。是否由卸载程序将其删除？%n%n如果仍有程序依赖此文件而将其移除，可能导致这些程序无法正常运行。如不确定请选择“否”，保留它不会带来危害。
SharedFileNameLabel=文件名：
SharedFileLocationLabel=位置：
WizardUninstalling=卸载进度
StatusUninstalling=正在卸载 %1...

; *** 关机阻止原因
ShutdownBlockReasonInstallingApp=正在安装 %1。
ShutdownBlockReasonUninstallingApp=正在卸载 %1。

[CustomMessages]
NameAndVersion=%1 版本 %2
AdditionalIcons=附加快捷方式：
CreateDesktopIcon=创建桌面快捷方式(&D)
CreateQuickLaunchIcon=创建快速启动快捷方式(&Q)
ProgramOnTheWeb=访问 %1 主页
UninstallProgram=卸载 %1
LaunchProgram=启动 %1
AssocFileExtension=将 %1 与 %2 文件扩展名关联(&A)
AssocingFileExtension=正在将 %1 与 %2 文件扩展名关联...
AutoStartProgramGroupDescription=开机启动：
AutoStartProgram=开机自动启动 %1
AddonHostProgramNotFound=在所选目录中未找到 %1。%n%n是否仍要继续？
