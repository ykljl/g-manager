# Changelog

All notable changes to **G Manager** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.5.14] - 2026-12-14

### 新增
- 新增 GitHub Releases 自动检查更新接口（`/api/system/update`，支持 GitHub API 与 Releases 重定向回退及 30 分钟内存缓存）。
- 新增客户端新版提醒：当 GitHub 发布更高版本时，工作台顶部自动展示可关闭的更新横幅、左侧「关于软件」菜单显示「新版」徽标，并在「关于软件」弹窗内展示更新说明、手动「检查更新」按钮与一键前往下载链接。

### 修复
- 修复所有绑定代理的 Chrome / Edge 环境在手动「打开浏览器」以及服务器端云浏览器（noVNC）中无法访问非 Google 第三方网站（报错 `ERR_TUNNEL_CONNECTION_FAILED`）的问题：为手动浏览模式启用公网 HTTP/HTTPS 全放行隧道并支持任意合法端口与明文 HTTP 请求转发，同时继续拦截 `localhost`、`127.0.0.1`、`.local` 及内网私有 IP；后台自动检测仍严格保留仅限 Google 与出口证据域名的隔离白名单。
- 修复新增代理或修改代理绑定后本机采集端未自动重载 `collector.json`、导致误报「本机和台账的代理绑定不一致」的问题。
- 修复在「代理管理」添加/编辑弹窗测试连接后列表仍显示「尚未检测」及「试连出口」为空的问题，使弹窗保存与环境测连结果实时同步到代理台账。
- 修复美国邮编地区格式（如 `Jordan Valley, OR 97910`、`97910, Jordan Valley, OR`）无法识别国家/州名而长期卡在「待确认：位置」的问题，并在读取旧记录时自动按新规则回补，避免必须手动重新检测才能消除历史未知状态。
- 修复美区 Google 搜索页仅在页脚显示 `邮编, 州全称`（如 `97910, Oregon - Based on your past activity`）以及详情按钮使用 `How location is used` 文案时未能匹配定位依据的问题，并补全英文/日文常见定位依据翻译映射。
- 修复环境列表点击「重新验证账号」打开绑定弹窗时清空先前输入信息的问题，自动按环境保留邮箱、标签、备注与每周核验草稿。

### 修改
- 将「代理管理」列表默认排序调整为按默认序号 `#id` 升序排列（`#1`、`#2`、`#3`…）。
- 精简「账号台账」提示与链接：移除账号台账表格中的「证据」与「名单」快捷外链（保留账号详情弹窗内的证据入口），并将 Google AI Pro / Workspace 提示语精简为直接陈述账号条件，去掉冗余的「请确认账号类型」。

### 优化
- 将手动浏览代理通道的连接并发上限从 `32` 提升至 `256`，减少多标签网页并发加载时的排队阻塞。
- 扩充后端与采集器自动化单元测试，覆盖美区邮编解析、跨格式页脚来源提取、代理热重载、代理试连回写及公网/内网隧道放行拦截边界。

## [0.5.13] - 2026-12-13

### Added
- 为 Inno Setup 6 安装包内置完整简体中文语言包（`scripts/ChineseSimplified.isl`），将安装向导、安装模式选择、路径浏览、版本勾选、进程占用提醒及卸载流程全部汉化为简体中文。
- 正式发布 GitHub Releases 发行包，并在 `README.md` 补充 Windows x64 安装程序 / 便携版、Windows ARM64 兼容及 Linux (`x86_64` / `arm64`) Docker 源码包的直接下载链接与 `SHA256SUMS.txt` 校验清单。

## [0.5.12] - 2026-12-13

### Added
- Windows x64 桌面打开独立浏览器前等待真实可见窗口（`Chrome_WidgetWin_1`）弹出，使「正在打开独立浏览器」居中加载框与实际窗口同步出现、再自动关闭。
- 独立浏览器处于打开状态时，前端与后端（`/api/checks`、`/api/environments/{id}/check`、`/api/environments/{id}/locale-check`、`/api/accounts/{id}/warmup/run` 及云端运行器对应接口）统一禁止重复发起检测、语言检测或保活养号，并返回清晰中文提示。
- 新增标准化开源文档：`README.md`、`CHANGELOG.md`、`LICENSE`（MIT），完成私有域名与服务器地址脱敏处理。

## [0.5.11] - 2026-12-13

### Added
- 集成 Inno Setup 6 标准 Windows x64 安装向导（`G-Manager-<version>-win-x64-Setup.exe`），支持自定义安装目录、Windows 本地版 / 服务器版组件选择与自动桌面快捷方式。
- 本地桌面版开启全局单实例互斥锁（`Local\GManagerDesktopSingleInstance`），防止重复打开多个客户端并支持自动置顶已有窗口。

## [0.5.10] - 2026-12-13

### Fixed
- 修复停止养号或关闭浏览器后音频/无头子进程残留问题，并在应用关闭时自动清理本机隔离目录无头进程与活跃养号任务。
- 支持同一时间开启多个互相独立的环境浏览器，优化环境操作锁与运行状态同步。

## [0.5.9] - 2026-12-13

### Added
- 新增「正在养号」实时详情与 3 秒低帧率画面预览，支持一键切换静音与有声保活、手动立即停止养号。
- 自动核验关闭独立浏览器后的 Google 登录状态，无需人工再次确认。

## [0.5.4] - 2026-12-13

### Added
- 双版本交付形态：支持无登录即开的 **Windows 本地版**（内嵌 FastAPI + SQLite + PyWebView）与 24 小时托管的 **服务器版**（FastAPI + PostgreSQL + Docker + Xvfb/noVNC）。
- 支持通知中心与审计日志单条删除及全部清空，完善台账与环境列表数据同步（定位依据原文/中文、出口 IP、服务条款地区）。
