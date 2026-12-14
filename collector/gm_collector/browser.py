"""连接专用 Chrome、Edge 或 AdsPower 桌面配置。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager, suppress  # 标准库。按逆序释放浏览器、通道和配置锁。
from dataclasses import dataclass  # 标准库。把页面和当前连接证据一起交给采集器。
from pathlib import Path  # 标准库。定位 Windows 安装的真实浏览器程序。
from typing import Iterator  # 标准库。标注 with 语句交出的 Playwright 页面。
from urllib.parse import urlencode, urlsplit  # 标准库。编码固定登录回跳，检查 AdsPower 调试端点。
import errno  # 标准库。区分共享锁冲突与其他文件系统异常。
import os  # 标准库。读取本地连接密钥及官方安装路径。
import subprocess  # 标准库。以参数列表运行浏览器的正常交互登录流程。
import sys  # 标准库。只在 Windows 上使用系统安装的 Chrome 或 Edge。

import httpx  # 第三方 httpx。访问 AdsPower 官方本地 HTTP API，不使用系统代理。
from playwright.sync_api import Error as PlaywrightError, Page, sync_playwright  # 第三方 Playwright。控制专用页面。

from . import platform_lock  # 项目模块。Windows 与 POSIX 共用同一套进程级独占锁。
from .bridge import BrowserBridge, browser_bridge
from .exit_locale import apply_exit_locale  # 项目模块。解析跟随出口的时区及语言。
from .google import TERMS_URL  # 项目模块。和后台核验共用 Google 条款页。
from .profile_options import apply_preferences  # 项目模块。应用专用配置的语言、时区和权限。
from .proxy import TRACE_URL, parse_trace, proxy_auth
from .stealth import headless_user_agent, stealth_script  # 项目模块。收敛自动化指纹。
from .settings import (
    CollectorError, PROFILE_ID, PROJECT_ROOT, ProxySettings, Settings, is_loopback_host, profile_directory, profile_root,
)

GOOGLE_SIGN_IN_URL = "https://accounts.google.com/AccountChooser?" + urlencode({"continue": TERMS_URL})


@dataclass(frozen=True)
class BrowserSession:
    """一次自动检测使用的独立页面和当前专用通道。"""

    page: Page
    bridge: BrowserBridge | None


@contextmanager
def exclusive_profile(directory: Path):
    """持有已打开的专用配置锁，使两次启动不会误用现有浏览器窗口。"""
    path = directory / ".g-manager-profile.lock"
    if path.resolve() != path:
        raise CollectorError("browser_unavailable", "浏览器配置锁定文件包含路径重定向。")
    with platform_lock.exclusive_lock(path):
        if os.name == "posix":
            for stale in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
                with suppress(OSError):
                    (directory / stale).unlink()
        yield


def browser_channel(kind: str) -> str | None:
    """Windows 用系统安装的 Chrome 或 Edge；其他平台交给 Playwright 自带 Chromium。"""
    if sys.platform != "win32":
        return None
    return "chrome" if kind == "chrome" else "msedge"


def launch_profile(playwright, directory: Path, kind: str, arguments: list[str], preferences: dict,
                   headless: bool, *, keep_extensions: bool, mute_audio: bool = True):
    """启动专用配置：无头也不带 HeadlessChrome 与 --enable-automation 标记。"""
    user_agent = headless_user_agent(kind, headless)
    # 容器里没有可用的用户命名空间，Chromium 沙箱会直接启动失败，只能用 no-sandbox 运行。
    sandbox = os.environ.get("GM_BROWSER_NO_SANDBOX") != "1"
    if not sandbox:
        arguments = [*arguments, "--no-sandbox", "--disable-dev-shm-usage"]
    settings = {
        "user_data_dir": directory,
        "chromium_sandbox": sandbox,
        "accept_downloads": False,
        # 有专用代理时保留扩展开关；始终去掉 Playwright 的自动化开关。
        "ignore_default_args": ["--enable-automation"] if keep_extensions else ["--disable-extensions", "--enable-automation"],
        "viewport": None,
        "env": isolated_browser_env(),
        "timeout": 25000,
        **preferences,
    }
    channel = browser_channel(kind)
    if channel:
        # 没有 Linux 版 Chrome/Edge，非 Windows 上不指定 channel，使用自带 Chromium。
        settings["channel"] = channel
    if user_agent:
        settings["user_agent"] = user_agent
    if not headless:
        return playwright.chromium.launch_persistent_context(headless=False, args=list(arguments), **settings)
    # 默认静默运行，用户选择开启声音时保留浏览器音频输出。
    background = [*arguments, "--mute-audio"] if mute_audio else list(arguments)
    try:
        # 新版无头模式不弹窗口，但 User-Agent 与真实 Chrome 一致。
        return playwright.chromium.launch_persistent_context(
            headless=False, args=[*background, "--headless=new"], **settings,
        )
    except PlaywrightError:
        # 旧版 Chrome 不认新的无头模式，退回 Playwright 自带的无头启动。
        return playwright.chromium.launch_persistent_context(headless=True, args=list(background), **settings)


def profile_runtime(kind: str, profile_id: str) -> str:
    """读取同一专用目录的运行锁。没有锁的本机配置处于关闭状态。"""
    if kind not in {"chrome", "edge"} or not PROFILE_ID.fullmatch(profile_id):
        return "unknown"
    directory = profile_root(PROJECT_ROOT) / kind / profile_id
    marker = directory / ".g-manager-profile.lock"
    try:
        if marker.resolve() != marker:
            return "unknown"
        with marker.open("r+b") as handle:
            try:
                platform_lock.lock(handle.fileno())
            except OSError as error:
                return "running" if error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK} else "unknown"
            platform_lock.unlock(handle.fileno())
    except FileNotFoundError:
        return "closed"
    except OSError:
        return "unknown"
    return "closed"


def isolated_browser_env() -> dict[str, str]:
    """浏览器进程不继承管理令牌、代理服务端配置和其他项目环境字段。"""
    return {key: value for key, value in os.environ.items() if not key.startswith("GM_")}


def local_cdp_url(data: dict) -> str:
    """返回 AdsPower 官方返回的回环 WebSocket，拒绝远端调试服务。"""
    try:
        value = data["ws"]["puppeteer"]
        parts = urlsplit(value)
        valid = (
            parts.scheme in {"ws", "wss"} and is_loopback_host(parts.hostname)
            and parts.port is not None and parts.username is None and parts.password is None
            and not parts.query and not parts.fragment and parts.path.startswith("/devtools/browser/")
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        valid = False
    if not valid:
        raise CollectorError("browser_unavailable", "AdsPower 没有返回有效的回环浏览器调试端点。")
    return value


def ads_request(client: httpx.Client, method: str, path: str, **kwargs) -> dict:
    """发送一项明确的 AdsPower 本地 API 请求。错误详情从本机日志和云端结果中省略。"""
    try:
        response = client.request(method, path, **kwargs)
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("code") == 0 and isinstance(payload.get("data"), dict):
            return payload["data"]
    except (httpx.HTTPError, ValueError):
        pass
    raise CollectorError("browser_unavailable", "AdsPower 本地 API 返回错误，请确认已登录客户端并启用 API。")


@contextmanager
def ads_page(playwright, settings: Settings, profile_id: str, *, headless: bool) -> Iterator[Page]:
    """连接本机已批准的 AdsPower 桌面配置，只关闭本进程打开的页面和配置。"""
    if profile_id not in settings.adspower_profiles:
        raise CollectorError("browser_unavailable", "AdsPower 配置 ID 尚未在采集端授权。")
    key = os.environ.get("GM_ADSPOWER_API_KEY")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    body = {"profile_id": profile_id}
    with httpx.Client(base_url=settings.adspower_url, headers=headers, trust_env=False, timeout=25) as client:
        info = ads_request(client, "GET", "/api/v2/browser-profile/active", params=body)
        owns_session = info.get("status") == "Inactive"
        if info.get("status") not in {"Active", "Inactive"}:
            raise CollectorError("browser_unavailable", "无法确认 AdsPower 配置是否正在使用。")
        if headless and not owns_session:
            raise CollectorError("browser_unavailable", "AdsPower 配置正在运行，请关闭该配置后再发起后台核验。")
        if owns_session:
            info = ads_request(client, "POST", "/api/v2/browser-profile/start", json={
                **body,
                # AdsPower V2 API 用字符串 1 请求后台模式。启动失败直接返回错误。
                "headless": "1" if headless else "0",
                "last_opened_tabs": "0",
                "proxy_detection": "0",
                "password_filling": "0",
                "password_saving": "0",
                "cdp_mask": "0",
                "delete_cache": "0",
            })
        page = None
        try:
            browser = playwright.chromium.connect_over_cdp(local_cdp_url(info), timeout=15000)
            if len(browser.contexts) != 1:
                raise CollectorError("browser_unavailable", "AdsPower 没有提供唯一的已登录浏览器上下文。")
            page = browser.contexts[0].new_page()
            yield page
        finally:
            if page is not None:
                with suppress(PlaywrightError):
                    page.close()
            # sync_playwright 的退出负责断开 CDP。外部已经打开的窗口继续工作。
            if owns_session:
                with suppress(CollectorError):
                    ads_request(client, "POST", "/api/v2/browser-profile/stop", json=body)


@contextmanager
def open_check_page(
    settings: Settings, browser: dict, binding: tuple[int, ProxySettings] | None = None, *,
    create: bool = False, headless: bool = False, mute_audio: bool = True,
) -> Iterator[BrowserSession]:
    """按台账打开独立页面；已绑定的环境必须使用相同、唯一的本机代理通道。"""
    kind, profile_id = browser.get("kind"), browser.get("profile_id")
    if not isinstance(profile_id, str) or not PROFILE_ID.fullmatch(profile_id):
        raise CollectorError("browser_unavailable", "台账浏览器配置 ID 无效。")
    with ExitStack() as resources:
        playwright = resources.enter_context(sync_playwright())
        try:
            if kind == "adspower":
                with ads_page(playwright, settings, profile_id, headless=headless) as page:
                    yield BrowserSession(page, None)
                return
            if settings.browser_profiles.get(profile_id) != kind or kind not in {"chrome", "edge"}:
                raise CollectorError("browser_unavailable", "浏览器配置 ID 和类型尚未在采集端授权。")
            directory = profile_directory(kind, profile_id, create=create)
            resources.enter_context(exclusive_profile(directory))
            bridge = None
            arguments = ["--disable-background-mode", "--disable-blink-features=AutomationControlled"]
            options = browser.get("options") or {}
            proxy = None
            auth = None
            if binding:
                proxy_id, proxy = binding
                auth = proxy_auth(proxy_id, proxy)
                bridge = resources.enter_context(browser_bridge(proxy, auth))
                arguments.extend(bridge.browser_args())
            options = apply_exit_locale(options, proxy, auth)
            preferences = apply_preferences(directory, options)
            language = options.get("interface_language")
            if language:
                arguments.append(f"--lang={language}")
            context = launch_profile(
                playwright, directory, kind, arguments, preferences, headless,
                keep_extensions=bridge is not None, mute_audio=mute_audio,
            )
            try:
                context.add_init_script(stealth_script(headless_user_agent(kind, headless)))
                page = context.pages[0] if create and context.pages else context.new_page()
                yield BrowserSession(page, bridge)
            finally:
                with suppress(PlaywrightError):
                    context.close()
                terminate_profile_browsers(directory)
        except PlaywrightError:
            raise CollectorError(
                "browser_unavailable", "无法连接浏览器，请确认已安装受支持版本并关闭专用配置的手动窗口。"
            ) from None


def installed_browser(kind: str) -> Path:
    """从 Windows App Paths 注册表或官方安装目录寻找浏览器，不依赖命令行 PATH。"""
    if sys.platform != "win32":
        # 服务器上没有系统安装的 Chrome 或 Edge，交互登录仍留在 Windows 上完成。
        raise CollectorError("browser_unavailable", "当前平台没有系统安装的 Chrome 或 Edge，请只运行后台采集。")
    # winreg 是 Windows 专用标准库，只在启动本地交互窗口时加载。
    import winreg

    executable = "chrome.exe" if kind == "chrome" else "msedge.exe"
    registration = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + f"\\{executable}"
    for registry in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for registry_view in (0, winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            with suppress(OSError):
                with winreg.OpenKey(registry, registration, 0, winreg.KEY_READ | registry_view) as key:
                    registered = Path(winreg.QueryValue(key, None))
                if registered.is_absolute() and registered.name.casefold() == executable and registered.is_file():
                    return registered
    vendor = Path("Google/Chrome" if kind == "chrome" else "Microsoft/Edge")
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        prefix = os.environ.get(variable)
        if prefix:
            candidate = Path(prefix) / vendor / "Application" / executable
            if candidate.is_file():
                return candidate
    raise CollectorError("browser_unavailable", "Windows 上未找到指定浏览器，请先安装 Chrome 或 Edge。")


def open_manual_profile(
    settings: Settings, kind: str, profile_id: str, options: dict | None = None, *, google_sign_in: bool = False,
    allow_unverified: bool = False, target_url: str | None = None,
) -> None:
    """用系统安装的 Chrome 或 Edge 打开 D 盘专用配置，由用户操作页面和登录。"""
    if settings.browser_profiles.get(profile_id) != kind:
        raise CollectorError("browser_unavailable", "请先在本地配置文件中添加对应的浏览器类型和 ID。")
    directory = profile_directory(kind, profile_id, create=True)
    executable = installed_browser(kind)
    with ExitStack() as resources:
        resources.enter_context(exclusive_profile(directory))
        arguments = [str(executable), f"--user-data-dir={directory}", "--disable-background-mode", "--no-first-run"]
        proxy = None
        auth = None
        proxy_id = settings.browser_proxy_bindings.get(profile_id)
        if proxy_id is not None:
            proxy = settings.proxy_profiles[proxy_id]
            auth = proxy_auth(proxy_id, proxy)
            bridge = resources.enter_context(browser_bridge(proxy, auth, allow_all_hosts=True))
            # 用户确认过「代理不通也要打开」时跳过预检，照样打开配置，网页自己会报错。
            if not allow_unverified:
                verify_manual_route(bridge)
            # 使用浏览器内置代理参数，避免扩展改写当前环境的代理。
            arguments.extend([*bridge.proxy_args(), "--disable-extensions"])
        if options:
            # 登录全程由用户控制。写入普通浏览器支持的偏好，自动核验再应用会话时区。
            preferences = apply_exit_locale({key: value for key, value in options.items() if key != "timezone"}, proxy, auth)
            apply_preferences(directory, preferences)
            if language := preferences.get("interface_language"):
                arguments.append(f"--lang={language}")
        url = target_url or (GOOGLE_SIGN_IN_URL if google_sign_in else "https://www.google.com/")
        # 当前子进程要持有浏览器的专用通道和配置锁，直到该浏览器自行关闭。
        browser = subprocess.Popen(
            [*arguments, url], shell=False, env=isolated_browser_env(),
        )
        print("浏览器已启动。登录完成后请关闭该配置的全部窗口。", flush=True)
        try:
            if browser.wait() != 0:
                raise CollectorError("browser_unavailable", "专用浏览器异常退出，请检查安装情况及配置状态。")
        finally:
            terminate_profile_browsers(directory)


def terminate_profile_browsers(directory: Path, *, headless_only: bool = False) -> int:
    """按精确隔离目录结束残留 Chrome/Edge 进程，确保关闭后不残留出声或占锁。"""
    if not directory.is_dir():
        return 0
    target = str(directory.resolve())
    if not target:
        return 0
    if sys.platform == "win32":
        escaped = target.replace("'", "''")
        extra = " -and $_.CommandLine -like '*--headless*'" if headless_only else ""
        script = (
            f"$t = '{escaped}'; "
            "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" | "
            f"Where-Object {{ $_.CommandLine -and $_.CommandLine.Contains($t){extra} }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        with suppress(OSError, subprocess.SubprocessError, ValueError, TypeError):
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", script],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        return 0
    killed = 0
    proc_root = Path("/proc")
    if proc_root.is_dir():
        import signal
        marker = f"--user-data-dir={target}".encode("utf-8", errors="ignore")
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            with suppress(OSError, ValueError):
                cmdline = (entry / "cmdline").read_bytes()
                if marker in cmdline and (not headless_only or b"--headless" in cmdline):
                    os.kill(int(entry.name), signal.SIGKILL)
                    killed += 1
    return killed


def verify_manual_route(bridge: BrowserBridge) -> None:
    """从本机通道做一次预检，先确认代理可用，再在正常浏览器中打开登录页。"""
    try:
        with httpx.Client(
            proxy=f"http://127.0.0.1:{bridge.port}", follow_redirects=False, trust_env=False, timeout=12,
        ) as client:
            with client.stream("GET", TRACE_URL) as response:
                data = bytearray()
                if response.status_code == 200:
                    for block in response.iter_bytes(chunk_size=4096):
                        data.extend(block)
                        if len(data) > 4096:
                            break
                if 0 < len(data) <= 4096 and all(parse_trace(data.decode("utf-8", errors="replace"))):
                    return
    except httpx.HTTPError:
        pass
    raise CollectorError("browser_network_unverified", "专用代理无法取得出口证据。请核对代理连通性和凭据。")
