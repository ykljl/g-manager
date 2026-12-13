# Windows 采集端

## Windows 应用版

双击项目根目录 `G Manager.lnk` 或 `dist/v版本号/G Manager.exe`，在内嵌工作台登录。新增环境后，可以检测出口、打开那个环境的独立浏览器或启动采集。打包程序和 `_internal` 放在原目录，浏览器会话和采集配置位于项目 `.local`。

开发者运行 `scripts/build-windows.ps1 -Notes '更新说明'` 生成新版本目录，新增功能加 `-Bump minor`。不覆盖已有目录。
采集端使用 Python 3.13.17，主动连接管理 API。浏览器和登录会话保留在 Windows。上传的证据使用 Google 页面中的局部截图，条款地区只在页面身份核验通过后保存。

## 安装和启动

从项目根目录执行，脚本会创建 D 盘项目内的 `.local/collector.json`、虚拟环境和缓存。

```powershell
powershell -ExecutionPolicy Bypass -File .\collector\start.ps1 -InstallOnly
powershell -ExecutionPolicy Bypass -File .\collector\start.ps1 -Test
```

本机后台地址默认为 `http://127.0.0.1:8010`。远端后台地址填写为 HTTPS 根地址。运行前将后台独立的采集令牌设置为 `GM_COLLECTOR_TOKEN`，也可用 `-EnvFile` 读取可信的本机 `.env` 文件。其他可选环境变量为 `GM_CLOUD_URL`、`GM_ADSPOWER_API_KEY` 和 `GM_COLLECTOR_CA_FILE`。

```powershell
powershell -ExecutionPolicy Bypass -File .\collector\start.ps1 -EnvFile .\.env
```

加上 `-Once` 可领取至多一个任务。持续运行时按 `poll_seconds` 轮询。用户登出 Windows 后停止该交互采集进程。

## Tkinter 本地配置工具

本地配置工具使用 Python 自带的 Tkinter，可管理 Windows 凭据及 Chrome、Edge 专用配置。用于本地源代码运行或从内嵌工作台打开本机代理凭据。

```powershell
.\collector\start.ps1 -Client
```

1. 在后台创建 Windows Chrome 或 Edge 环境，把环境分配给账号。需要隔离出口时填写代理协议、主机及端口，并在环境中绑定代理。
2. 本机后台默认使用项目 `.local/server.env`。连接远端时在项目 `.local` 中准备独立的采集令牌文件，再用界面选择该文件。启动脚本将 `.local` 限定给当前 Windows 用户和 SYSTEM。
3. 点击「导入云端环境」，选择环境并核对配置 ID、浏览器类型及代理 ID、主机、端口和协议，再批准保存。代理需要认证时在桌面窗口填写代理用户名和密码。
4. 选中该环境，点击「打开选中配置登录」。客户端核对后台当前绑定并确认专用代理可用。浏览器打开后，在其中手动登录，再关闭该配置的所有窗口。
5. 点击「启动采集」，从后台发起核验。退出客户端或点击「停止采集」后，进程完成已领取的任务，再结束采集。

浏览器配置保存在 `.local/profiles/<类型>/<ID>`。台账与浏览器配置各自保存，添加本机配置后仍需在后台绑定账号。

## 浏览器配置命令行操作

Chrome 或 Edge 的每个已批准 ID 写入 `.local/collector.json` 的 `browser_profiles`。例如 `"personal-01": "chrome"`，同一个 ID 和类型填写到后台。先用以下命令创建并打开专用浏览器目录，通过浏览器手动登录，然后关闭该窗口，释放配置供采集端使用。

```powershell
powershell -ExecutionPolicy Bypass -File .\collector\start.ps1 -OpenProfile personal-01 -Browser chrome -EnvFile .\.local\server.env
```

Chrome 从 136 版起要求使用非默认数据目录进行调试。采集端使用 `.local/profiles/<类型>/<ID>`，并在 Google 页面上验证当前账号与台账一致。[Chrome 开发者说明](https://developer.chrome.com/blog/remote-debugging-port)

旧的未绑定代理 AdsPower 配置继续通过官方本地 API 接入。需要由 G Manager 固定代理的 Windows 环境使用原生 Chrome 或 Edge 适配器。[AdsPower 本地 API](https://localapi-doc-en.adspower.com/docs/Open-Browser-V2)

## 代理检测和凭据

桌面端可以通过「导入云端环境」批准并添加对应代理，也可选中已有配置后点击「批准并绑定代理」。命令行配置在 `.local/collector.json` 的 `proxy_profiles` 中批准端点，再在 `browser_proxy_bindings` 中绑定配置 ID。假设后台的代理 ID 为 `12`，下面是本机配置相关字段的示例。

```json
{
  "proxy_profiles": {
    "12": {
      "host": "proxy.example.invalid",
      "port": 8080,
      "protocol": "http",
      "credentials": true
    }
  },
  "browser_proxy_bindings": { "personal-01": 12 }
}
```

`credentials` 为 `true` 时，执行以下命令交互输入用户名及密码。采集进程从当前用户的 Windows 凭据管理器读取。

```powershell
powershell -ExecutionPolicy Bypass -File .\collector\start.ps1 -SetProxyCredential 12
```

HTTP、HTTPS 和 SOCKS5 上游均通过当前 Chromium 配置的专用回环通道接入。HTTP 和 HTTPS 代理使用 CONNECT，支持 Basic 认证，SOCKS5 支持用户名密码。改动代理地址、端口或协议后，需要为新端点重新输入凭据。旧版仅按代理 ID 存储的凭据也需要重新保存。

绑定代理的原生配置支持项目指定的 Google HTTPS 服务及 Cloudflare 出口诊断。通道关闭或代理出口无法确认时，当次任务暂停打开 Google。每个配置的通道在浏览器关闭后回收。该范围仅针对通过客户端启动的浏览器，Windows 全局代理与其他应用的网络保持各自设置。[Chromium 代理设置文档](https://chromium.googlesource.com/chromium/src/+/HEAD/net/docs/proxy.md)

代理主机 DNS、TCP、代理出口和实际浏览器出口分别测量。两次出口测量分别访问 Cloudflare HTTPS 诊断页。浏览器检测还会检查请求经过本次专用通道。[Cloudflare 诊断端点文档](https://developers.cloudflare.com/fundamentals/reference/cdn-cgi-endpoint/)

## 文件与作用

| 文件 | 作用 |
| --- | --- |
| `start.ps1` | 准备 D 盘运行目录、安装 Python 依赖并启动采集端。 |
| `settings.example.json` | 提供本机端口、浏览器权限及代理配置示例。 |
| `gm_collector/browser.py` | 打开专用 Chrome、Edge 配置或接入已批准的 AdsPower 配置。 |
| `gm_collector/bridge.py` | 管理每个浏览器的独立回环代理及浏览器请求经过的通道。 |
| `gm_collector/client_window.py` | 桌面管理独立配置，选择本机文件并控制采集进程。 |
| `gm_collector/google.py` | 验证页面账号，读取 Google 字段并裁剪证据。 |
| `gm_collector/parsing.py` | 解析地区标签、日期和来源，处理不可确定的值。 |
| `gm_collector/proxy.py` | 校验代理授权与连通性，通过 Windows 凭据管理器读取凭据。 |
| `gm_collector/worker.py` | 领取任务，续订租约，上传结果并显示本地系统通知。 |
| `tests/` | 保存脱敏页面和模拟网络的采集端测试。 |
