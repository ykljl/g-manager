# 开发与验收报告

验收日期为 2026-12-10（北京时间）。Windows 使用 Python 3.13.17，OCI 使用 Ubuntu 24.04 ARM64、Docker Compose 和 PostgreSQL。真实公网页面测试限于 Google 官方公开资料，账号与会话测试使用独立环境中的脱敏样本。

## 验收结果

| 核验项 | 结果 |
|---|---|
| 后端单元与集成测试 | 21 项通过，包含地区规则、目录解析、账号隔离、任务租约、通知和证据接口 |
| Windows 采集测试 | 13 项通过，包含定位依据与原文、条款日期、安全挑战、代理失败以及隐私裁剪 |
| Windows EXE | 从项目外工作目录启动后，30 个配置自检通过。打包采集程序通过 OCI HTTPS 认证并领取空队列。可见窗口及项目根目录快捷方式均已验证。 |
| Windows 独立浏览器 | Chrome、Edge 真实启动测试通过，客户端保存并展示 30 个独立配置，实际启动采集进程、完成队列认证并正常停止 |
| 30 个账号的端到端核验 | 本机真实 HTTP 服务导入 30 个样本账号，接收 31 次 Playwright 采集提交。28 次通过，1 次代理异常返回部分结果，2 次身份异常正确停止 |
| 证据与历史 | 端到端写入并读取 58 个鉴权 PNG。Playwright 验证网页对红色大陆搜索、黄色地区差异、原始定位依据、条款地区和授权截图的显示 |
| Google 公开资料 | Windows 刷新真实官方目录得到 Gemini 网页版 242、手机端合并 238、Google AI Pro 161 个地区条目，条款 FAQ 保存说明版本 |
| Google 服务条款匿名页面 | 真实 Chrome 成功提取公开页面地区和日期，身份状态正确标为无法核验 |
| SQLite 与 PostgreSQL | SQLite 实际运行。隔离 PostgreSQL 18.6 实际迁移、创建账号、认领任务、提交结果、读取历史均通过 |
| 生产 OCI | ARM64 镜像构建和迁移，现有网关转发生产域名，有效 TLS 和健康接口通过，管理员会话与采集凭据角色隔离通过。生产环境拥有四份官方名单，没有导入验收样本。既有站点 HTTPS 回归通过 |
| 依赖 | Python 运行时 `pip check` 通过。前端锁文件的 npm audit 未报告漏洞 |
| GitHub | 已创建并关联私有空仓库。测试截图、令牌、台账、会话目录和项目数据均在本地忽略目录 |

端到端样本包含中国大陆、香港、澳门和台湾，涵盖不同地区判定、数据变更、Google 登录不匹配和关闭的测试代理。样本任务与截图保留在独立的本地验收目录，生产台账由用户导入自己的账号。

## 复现主要测试

```powershell
Set-Location 'D:\Project_AI\g-manager'
.\scripts\start-local.ps1 -InstallOnly
$env:PIP_CACHE_DIR = "$PWD\.local\pip-cache"
$env:PYTHONDONTWRITEBYTECODE = '1'
$testPython = "$PWD\.local\server-venv\Scripts\python.exe"
& $testPython -m pip install -r .\backend\requirements-dev.txt
Push-Location .\backend
& $testPython -m unittest discover -s tests -v
Pop-Location
.\collector\start.ps1 -Test
```

网页截图记录在 `output/playwright/`，只含脱敏样本。Google 官方源的条目数会随 Google 更新而变化。地区状态及账号限制需以每次成功抓取的官方名单版本为准。

## 待账号所有者确认的项目

真实账号验收需要在自研 Windows 客户端打开专用配置并登录。登录成功后关闭浏览器，网页台账为该账号绑定相同配置 ID，启动客户端采集并发起一次核验。登录验证、当前地区和页面截图以真实结果为准。

可选的 AdsPower 真实账号、第三方付费代理和 Telegram 机器人需要相应本机配置或凭据。当前测试覆盖代理失败提示，Telegram 实际投递需配置自己的机器人后验证。

## 环境工作台验收

- 32 项后端测试通过，覆盖原有 API、新增环境、账号绑定与解绑、隔离历史、浏览器出口信号，以及手机链接的过期、换绑和重复提交。SQLite 与原生 PostgreSQL 均用旧表和样本记录验证了升级。
- 21 项 Windows 采集测试通过。Chrome 经 HTTP、Edge 经 HTTPS 连接到各自指定的本地测试代理，真实浏览器到网络探测页的流量在同一路径内得到验证。带认证的 SOCKS5 和远端名称解析使用隔离测试上游验证。
- Playwright 从网页打开新版环境列表和新增面板，验证样本中东京环境的浏览器出口为日本、Google 搜索估算为中国大陆、Google 条款地区为日本，三项分别显示。手机页面用移动视口打开专用链接后提交成功。
- Windows 打包 EXE 自检创建并显示 30 个独立配置。真实 Google 账号、用户付费代理和手机设备需要实际授权登录后才可产出用户自己的核验结果。
- 新协议的端到端集成复测导入 30 个样本账号，提交 31 次核验，保存 56 张受保护截图。已绑定代理但浏览器出口无法证实时，采集未打开 Google 页面。
