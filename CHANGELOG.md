# Changelog

All notable changes to **G Manager** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
