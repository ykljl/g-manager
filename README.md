# G Manager

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.13-3776AB.svg)
![Node.js](https://img.shields.io/badge/Node.js-22%2B-339933.svg)
![Platform](https://img.shields.io/badge/Platform-Windows%20x64%20%7C%20Linux%20Docker-0078D6.svg)

**G Manager** 是一个以「独立隔离浏览器环境」为核心的 Google 账号地区核验、出口一致性监测与静默自动保活管理平台。

项目同时提供 **Windows 本地桌面版**（开箱即用、免域名免服务端）与 **云端服务器版**（Docker + PostgreSQL + ARM64/x64 24 小时后台托管与 noVNC 可视化浏览器），帮助多环境、多地区账号使用者准确核对出口 IP、Google 搜索定位依据与服务条款关联地区。

---

## 下载与安装（最新版本 v0.5.14）

> 安装包与便携压缩包均托管在 GitHub Releases：[点击前往 Releases 发布页](https://github.com/ykljl/g-manager/releases/latest)（安装新版前请先关闭桌面正在运行的旧版 G Manager 窗口）。

| 适用系统与架构 | 版本形态 | 直接下载地址 |
|---|---|---|
| **Windows 10 / 11 (x64)** | **简体中文安装向导（推荐）**（可选本地版 / 服务器版，自动创建桌面快捷方式） | [G-Manager-0.5.14-win-x64-Setup.exe](https://github.com/ykljl/g-manager/releases/download/v0.5.14/G-Manager-0.5.14-win-x64-Setup.exe) |
| **Windows 10 / 11 (x64)** | Windows 本地便携压缩包（纯桌面版，解压双击 `G Manager.exe` 即用） | [g-manager-v0.5.14-windows-local-x64.zip](https://github.com/ykljl/g-manager/releases/download/v0.5.14/g-manager-v0.5.14-windows-local-x64.zip) |
| **Windows 10 / 11 (x64)** | 服务器客户端便携压缩包（连接云端服务器，无需本机常驻后台） | [g-manager-v0.5.14-server-x64.zip](https://github.com/ykljl/g-manager/releases/download/v0.5.14/g-manager-v0.5.14-server-x64.zip) |
| **Windows 11 (ARM64)** | 通过系统原生 x64 兼容层运行 `win-x64` 安装包，或参考下方源码构建 | 同上 [G-Manager-0.5.14-win-x64-Setup.exe](https://github.com/ykljl/g-manager/releases/download/v0.5.14/G-Manager-0.5.14-win-x64-Setup.exe) |
| **Linux (`x86_64` / `arm64`)** | 完整源码归档包（配合 `Dockerfile` 与 `docker compose` 一键构建部署） | [g-manager-v0.5.14-source.zip](https://github.com/ykljl/g-manager/releases/download/v0.5.14/g-manager-v0.5.14-source.zip) |
| **全平台校验** | 安装包与归档包 SHA-256 哈希清单 | [SHA256SUMS.txt](https://github.com/ykljl/g-manager/releases/download/v0.5.14/SHA256SUMS.txt) |

---

## 核心功能

- **多环境物理隔离**：为每个 Chrome / Edge 环境维护独立 `--user-data-dir` 与 `.g-manager-profile.lock` 互斥锁，支持同时打开多个不同环境互不串号；也支持 Android / iOS 实体设备扫码提交一次性出口核验。
- **三信号地区一致性核验**：
  - **环境出口地区**：通过代理或直连探测真实出口 IP 与国家/地区；支持 HTTP / HTTPS / SOCKS5 / SSH 及 Mihomo 节点（SS / SSR / VMess / VLESS / Trojan / Hysteria2 / TUIC / WireGuard 等）。
  - **Google 我的位置**：读取 Google 搜索估算地区及定位依据（原文 + 中文说明），识别误判风险。
  - **Google 服务条款地区**：在账号登录核验一致后抓取服务条款关联地区，对照官方支持名单评估 Gemini、Google AI Pro 等产品可用性。
- **自动静默保活养号**：支持在环境对应时区的随机时间段自动启动隔离浏览器播放 YouTube（默认静音、可随时切换有声）、按概率点赞并执行普通 Google 搜索；支持查看实时操作步骤、3 秒缩略图预览与随时停止。
- **并发防冲突保护**：当某环境的独立浏览器处于用户手动打开状态时，前后端统一禁止在该环境发起后台检测或保活养号，防止配置锁冲突；打开独立浏览器时同步等待真实窗口就绪。
- **全中文工作台与审计**：包含环境总览、账号台账（CSV 导入/导出、标签筛选）、代理管理、官方支持名单演进追踪、通知中心与审计日志（支持单条/批量清理）。

---

## 双版本对比

| 维度 | Windows 本地版 | 云端服务器版 |
|---|---|---|
| **适用场景** | 个人桌面独立使用，无需公网域名或云主机 | 7×24 小时无人值守，支持网页与桌面客户端双入口 |
| **启动与鉴权** | 双击 `G Manager.exe` 即开即用，关闭自动回收内置后台 | Docker Compose 部署 + 管理员密码登录 + HTTPS 会话 |
| **数据库与证据** | 本机 SQLite（`.local/`） | PostgreSQL + 持久化卷 |
| **浏览器运行** | 本机 Chrome / Edge 独立目录与进程隔离 | 服务端内置 Chromium + Xvfb / noVNC 可视化交互 |

---

## 快速开始

### 方式一：Windows 桌面版源码运行 / 安装包打包

**环境要求**：Windows 10/11 (x64)、Python `3.13`、Node.js `22+`、Google Chrome 或 Microsoft Edge。

1. 克隆仓库并进入项目根目录：

```powershell
git clone https://github.com/ykljl/g-manager.git
cd g-manager
```

2. 启动本机开发/运行环境（自动创建 `.local` 虚拟环境、安装依赖、执行数据库迁移并启动服务）：

```powershell
.\scripts\start-local.ps1
```

3. 构建标准 Windows 64 位（`win-x64`）发行目录与安装包（需已安装 [Inno Setup 6](https://jrsoftware.org/isinfo.php) 生成 `Setup.exe`）：

```powershell
.\scripts\build-windows.ps1 -Notes "版本更新说明"
```

打包产物位于 `dist/v<版本号>/`，包含：
- `G-Manager-<版本号>-win-x64-Setup.exe`：标准 Windows x64 安装向导（支持自定义目录、选择本地版/服务器版、自动生成桌面快捷方式）
- `Windows本地版/` 与 `g-manager-v<版本号>-windows-local-x64.zip`
- `服务器版/` 与 `g-manager-v<版本号>-server-x64.zip`
- `g-manager-v<版本号>-source.zip` 与 `SHA256SUMS.txt`

### 方式二：Linux 服务器 Docker 部署（服务器版）

**环境要求**：Linux（支持 x86_64 / ARM64）、Docker Engine + Docker Compose 插件。

```bash
cp .env.example .env
# 生成并填写强随机值：GM_COLLECTOR_TOKEN、GM_POSTGRES_PASSWORD，以及实际域名 GM_SITE_DOMAIN
python3 scripts/setup-admin-login.py --env-file .env

# 方式 A：内置 Caddy 自动 HTTPS（独占 80/443 端口）
docker compose --profile caddy up -d --build

# 方式 B：复用宿主已有 Nginx/Caddy 反向代理（仅监听本机回环端口）
docker compose -f compose.yaml -f compose.existing-proxy.yaml up -d --build
```

客户端连接自建云端服务器时，可通过环境变量指定地址：

```powershell
$env:GM_CLOUD_URL = "https://your-domain.example"
.\collector\start.ps1 -Client
```

---

## 自动化测试

本项目使用纯离线 / 隔离临时目录运行前端类型构建与 Python `unittest` 套件，不改动真实用户环境或生产数据：

```powershell
# 1. 前端 TypeScript 校验与 Vite 构建
npm --prefix .\frontend run build

# 2. 后端全量测试
Push-Location .\backend
..\.local\backend-venv\Scripts\python.exe -m unittest discover -s tests
Pop-Location

# 3. 采集端与桌面端全量测试
Push-Location .\collector
..\.local\collector-venv\Scripts\python.exe -m unittest discover -s tests
Pop-Location
```

---

## 目录结构

| 目录 / 文件 | 说明 |
|---|---|
| `backend/server/` | FastAPI 核心服务、数据库模型、环境/账号/通知/审计 API、任务调度、保活养号与远程 noVNC 浏览器控制 |
| `backend/migrations/` | Alembic 数据库迁移脚本 |
| `backend/tests/` | 后端 API、鉴权、环境及保活自动化测试 |
| `collector/gm_collector/` | Windows 桌面窗口（PyWebView）、独立浏览器隔离、代理探测、Mihomo 桥接、Google/YouTube 自动化模块 |
| `collector/tests/` | 采集端、浏览器启动参数、匿名隐身与单实例/弹窗等待自动化测试 |
| `frontend/src/` | React + TypeScript 工作台前端页面与组件 |
| `scripts/` | 本机启动（`start-local.ps1`）、Windows 发布打包（`build-windows.ps1` / `release_windows.py` / `g-manager-setup.iss`）及运维脚本 |
| `docs/` | 部署手册、备份恢复、验收说明与系统设计文档 |
| `compose.yaml` / `Dockerfile` | 云端服务容器化构建与编排配置 |

---

## 安全与隐私说明

- 所有运行态凭据、`.env`、`.local/` 数据库、浏览器配置目录（`.local/profiles/`）、截屏证据与 SSH 密钥均已在 `.gitignore` 中排除，不会进入 Git 仓库。
- 自动养号与地区检测仅在隔离浏览器的已登录会话中执行，不上传密码明文，也不对日常个人浏览器产生影响。
- 使用代理测试或本地代理内核时，凭据优先存入 Windows 凭据管理器（或 POSIX `0600` 私有文件），不写入日志或前端存储。

---

## 更多文档

- [安装部署说明](docs/deployment.md)
- [备份与恢复指南](docs/backup.md)
- [Windows 采集端说明](collector/README.md)
- [变更记录 (CHANGELOG)](CHANGELOG.md)

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
