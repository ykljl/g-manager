# 安装部署与运行

## Windows 两种运行方式

### 本机独立运行

1. 保持项目路径 `D:\Project_AI\g-manager`。用 `py -3.13 -V` 验证为 3.13.17。用 `node --version`、`npm.cmd --version` 验证前端工具。
2. 执行 `.\scripts\start-local.ps1`。脚本会在 `.local` 生成虚拟环境、缓存、令牌、证据目录和 SQLite 数据库，用 Alembic 迁移后把后台绑定到 `127.0.0.1:8010`。
3. 浏览器访问 `http://127.0.0.1:8010/`。打开 `.local\admin-login.txt`，使用里面的账号和密码登录后台。
4. 运行 `.\collector\start.ps1 -Client`。使用本机采集配置和 `.local\server.env`。通过客户端打开 Chrome / Edge 专用配置，手动登录后才能检测。
5. 构建产物已有时可以用 `-SkipBuild` 跳过前端构建。只安装和迁移可追加 `-InstallOnly`。

### 连接 OCI 后台

网页使用云端管理员账号密码。当前部署的初始登录资料位于本机 `.local\oci-admin-login.txt`。本机采集端只需包含采集令牌和 HTTPS URL 的文件。标准位置为 `.local\oci-collector.env`。格式如下，令牌用云端设置的独立采集值替换。

```dotenv
GM_CLOUD_URL=https://your-domain.example
GM_COLLECTOR_TOKEN=填入云端独立采集令牌
```

客户端选择这个文件后可启动采集。也可在 PowerShell 前台运行，按 Ctrl+C 停止。

```powershell
.\collector\start.ps1 -EnvFile .\.local\oci-collector.env
```

配置文件位于 `.local\collector.json`。每个 Chrome / Edge 环境的浏览器会话保存在 `.local\profiles`，每个账号使用独立 ID。工作电脑关机时网页后台及官方目录照常运行，等 Windows 客户端重新上线后才会继续读取浏览器页面。AdsPower 使用官方本地 API，具体配置参见 [Windows 采集端说明](../collector/README.md)。

代理台账记录与浏览器设置分别管理。把后台代理 ID 与本机的协议、主机和端口对应起来。需要认证时用 Windows 凭据管理器保存，命令格式为 `.\collector\start.ps1 -SetProxyCredential 1`。采集验证 DNS、TCP、HTTP 和出口信息。

## 独立环境与网络

环境保存名称、类型、唯一标识、区域设置和代理关联。Windows 桌面应用审批本机 Chrome 或 Edge 所使用的代理端点，手动录入的直接代理凭据保存在 Windows 凭据管理器中。专用浏览器经本机回环转发访问已批准的代理。代理故障、配置变更或端点尚未获本机授权时检查会停止并显示原因。

环境列表可直接编辑。保存时，当前代理或直连的成功测试会写入对应的 Chrome 或 Edge 环境。列表标注「代理测试」或「直连测试」。账号综合核验取得的出口标为「浏览器实测」，页面显示较新的当前配置结果。专用浏览器运行状态由 Windows 读取数据目录持有的锁。

Windows 环境与代理台账表单都可以在保存前测试代理。HTTP、HTTPS、SOCKS5 及 SOCKS5 代理解析 DNS 使用表单中的可选用户名和密码。SSH 需要用户名、密码和主机公钥，由本机 Mihomo 建立测试隧道。保存普通代理时仅上传端点元数据，Windows 凭据管理器把凭据与端点及代理 ID 关联。只填写账号或密码之一会先得到输入提示。

重新打开代理编辑窗口时，桌面桥接返回用户名和密码保存状态，测试连接由本机读取加密密码。切换环境平台前应关闭独立浏览器并结束待处理任务。切换完成后浏览器使用新的独立配置，绑定账号需要在新环境重新核验。历史记录保留原来的账号与平台证据。

三个区域字段可独立跟随出口 IP，或选择固定值。Windows 独立浏览器启动时重新测量同一路径。“测试连接”展示的是本次测量预览。时区定位没成功时使用系统时区，语言根据已识别的国家或地区选择。

Android 和 iPhone 环境使用实体设备打开手机核验页。专用链接有效期 20 分钟，提交成功后失效。设备连接代理或 VPN 后，可从手机直接读取出口诊断并提交。手机提交的观察属于手工记录。每台设备的浏览器和操作系统设置在设备上应用。

Windows Chrome 或 Edge 环境启动绑定时先建立临时待核验申请。用安装在本机的独立浏览器完成 Google 登录和安全验证，关闭浏览器后再到工作台核验。手动窗口使用 Windows 系统时区，自动采集会话应用该环境的时区。采集端比对当前登录账号的摘要，后台在身份核验通过后登记账号。失败、取消和到期会清除临时申请。工作台管理员密码的自动回填使用当前 Windows 用户的系统凭据库。

后台核验使用相同的独立浏览器配置和代理，以无窗口模式运行。日本 Google 登录回跳使用受允许的 `accounts.google.co.jp` HTTPS 主机。「Google 我的位置」从 Google 搜索卡片或页脚读取地点；缺少截图或定位依据时仍保存地点。页面只返回定位依据时，把缺失项显示为 Google 搜索地点。

## Oracle Ubuntu 24.04 ARM64

从拥有服务器权限的终端操作。Ubuntu 需要 Docker Engine 和 Compose 插件。上传源代码归档时仅包含构建和运行所需文件。用 SSH 将代码安全传到实例后进入项目目录。

```bash
uname -m
docker compose version
umask 077
cp .env.example .env
openssl rand -hex 32
```

为 `GM_COLLECTOR_TOKEN`、`GM_POSTGRES_PASSWORD` 分别生成不同的 32 字节十六进制随机值。运行 `python3 scripts/setup-admin-login.py --env-file .env` 交互设置管理员密码。该命令只在 .env 保存带盐的 scrypt 摘要。重设后重建 API 容器，使旧会话失效。为 `GM_SITE_DOMAIN` 写实际域名。PostgreSQL 密码建议用十六进制，避免数据库 URL 转义。令牌文件权限为 `0600`。Telegram 可选，只有令牌与聊天 ID 都填写时才会发送通知。

### 独占 HTTP/HTTPS 端口的服务器

1. 指定 A 或 AAAA 记录到服务器，检查 OCI 入站规则与系统防火墙允许 80/TCP、443/TCP。
2. 运行 `docker compose --profile caddy up -d --build`。Caddy 完成 ACME 签发后使用真实域名访问，Docker 内网中的数据库和 API 无主机监听端口。
3. 运行 `docker compose --profile caddy ps`，检查数据库及后台健康状态。

### 已有反向代理的服务器

```bash
docker compose -f compose.yaml -f compose.existing-proxy.yaml up -d --build
docker compose -f compose.yaml -f compose.existing-proxy.yaml ps
```

Compose 默认将 API 和网页一起绑定到主机回环 `8010`，可以使用 `GM_LOOPBACK_PORT` 改成未占用的端口。已有 HTTPS 网关转发到该回环地址并设置正确的 `X-Forwarded-Proto`。应用由网关后端提供静态网页。不要将该回环监听改成公网监听，因为应用只信任来自已配置网关的转发头。

部署在已有反向代理主机上时，项目默认选择回环端口（如 `8010` 或 `8101`），可复用既有 Nginx SNI 网关和 Caddy HTTPS 服务，配合独立的生产子域名（如 `your-domain.example`）避免与已有站点共用路由。

```bash
curl -fsS https://your-domain.example/api/health
curl -sS -o /dev/null -w '%{http_code}\n' https://your-domain.example/api/accounts
```

期望健康接口返回 `{"status":"ok"}`，匿名账号访问返回 `401`。网页账号密码登录后由浏览器持有 HttpOnly 会话 Cookie。采集端通过独立的 Bearer 凭据访问采集 API。

## Google 官方产品目录

- [Gemini 网页版支持地区](https://support.google.com/gemini/answer/13575153)
- [Gemini Android 支持地区](https://support.google.com/gemini/answer/14579026?hl=en&co=GENIE.Platform%3DAndroid)
- [Gemini iOS 支持地区](https://support.google.com/gemini/answer/14579026?hl=en&co=GENIE.Platform%3DiOS)
- [Google AI Pro 支持地区](https://support.google.com/googleone/answer/16476811)
- [Google 服务条款 FAQ](https://policies.google.com/faq)

可通过“官方支持名单”刷新和查看版本历史。解析会核对具体章节、地区数量、国家代码和名单完整性。来源不可用时显示待核验，并保留上次解析成功的快照用于追溯。手机端按 Android 和 iOS 的名单差异标记条件支持。Google 服务条款 FAQ 用于解释账号关联地区。

## 常见排查

| 症状 | 检查 |
|---|---|
| 网页长期显示已排队 | 检查 Windows 客户端是否运行、采集令牌和 URL 是否指向当前后台 |
| 浏览器配置不可用 | 核对后台 ID、客户端 ID 与 Chrome / Edge 类型，关闭专用配置的其他窗口后重试 |
| 账号无法验证 | 重新打开同一专用配置，在 Google 页面核对当前账号，以及是否需要人工处理验证 |
| 代理未核验 | 核对 Windows 授权的代理 ID、主机、端口、协议和凭据 |
| 产品状态待核验 | 核对服务条款是否由目标账号读取，以及相应的官方名单是否刷新成功 |
| 请求返回 401 或 403 | 检查 HTTPS URL、管理员/采集角色与正确令牌、网关转发协议头 |
