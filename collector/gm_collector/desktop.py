"""原生 Windows 窗口承载环境工作台，Python 提供本机操作。"""

from pathlib import Path  # 标准库。打开用户显式选择的节点文件。
from base64 import b64decode  # 标准库。校验 SSH 主机公钥文本。
from contextlib import nullcontext, suppress  # 标准库。只读状态无需等待检测动作结束。
import ctypes  # 标准库。Windows 单实例互斥锁与已有窗口置顶。
from ctypes import wintypes  # 标准库。Win32 API 参数类型定义。
import os  # 标准库。读取可选服务端来源环境变量。
from shutil import copyfile  # 标准库。把批准的代理内核复制到本项目。
from dataclasses import replace  # 标准库。为采集连接指定可信来源。
import ssl  # 标准库。为私有部署读取用户提供的 CA。
import subprocess  # 标准库。保持浏览器和采集任务可独立运行。
import sys  # 标准库。启动本软件已有的本机凭据对话窗口。
from threading import RLock, Thread  # 标准库。将窗口操作与进程生命周期串行化。
import time  # 标准库。轮询自启本机服务就绪状态。
from tempfile import TemporaryDirectory  # 标准库。清理未保存的 SSH 连接测试配置。
from urllib.parse import urlsplit  # 标准库。核对订阅地址和桌面应用的网页来源。
from tkinter import TclError, Tk, simpledialog  # Windows 标准库。SSH 密码只进入原生输入框。

import httpx  # 第三方 HTTPX。统一处理下载和通信异常。
import webview  # pywebview。Windows 使用 Edge WebView2 托管 React 界面。

from .bridge import TRACE_HOST
from .admin_credentials import read_login, update_login  # 项目模块。仅信任工作台调用本机管理员凭据。
from .browser import open_check_page, profile_runtime
from .browser_locale import measure_locale
from .client_window import local_file, read_environment, save_environment, save_proxy_approval, worker_process
from .exit_locale import regional_probe  # 项目模块。代理出口与实际区域建议共用同一测量。
from .mihomo import ENGINE, HOME, MAX_FILE, LocalCores, parse_nodes
from .proxy import (  # 项目模块。代理批准、出口测量与试连提示。
    approved_endpoint, check_browser_network, proxy_auth, proxy_block_message, resolve_browser_proxy, save_credential,
)
from .proxy_sources import MAX_RESPONSE, parse_api_response, read_https
from .settings import DEFAULT_SETTINGS, PACKAGED, PROJECT_ROOT, RUNTIME_DIR, CollectorError, ProxySettings, load_settings, proxy_settings, validate_endpoint
from .worker import CloudClient, WorkerError

def _load_server_origin() -> str:
    """读取云端服务地址（环境变量或本地 server-origin.txt），不在源码中硬编码私有域名。"""
    env_url = os.environ.get("GM_CLOUD_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")
    candidates = [RUNTIME_DIR / "server-origin.txt"]
    if PACKAGED:
        candidates.insert(0, Path(sys.executable).resolve().parent / "server-origin.txt")
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8").strip().rstrip("/")
            if text:
                return text
        except OSError:
            pass
    return "https://your-server.example"


SERVER_ORIGIN = _load_server_origin()
LOCAL_ORIGIN = "http://127.0.0.1:8010"
SINGLE_INSTANCE_MUTEX = "Local\\GManagerDesktopSingleInstance"


def _acquire_single_instance(name: str = SINGLE_INSTANCE_MUTEX) -> int | None:
    """使用 Windows 命名互斥锁保证桌面客户端单实例运行；已运行则返回 None。"""
    if sys.platform != "win32":
        return 0
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None
    return int(handle)


def _release_single_instance(handle: int | None) -> None:
    """进程退出时释放单实例互斥锁句柄。"""
    if sys.platform != "win32" or not handle:
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle(wintypes.HANDLE(handle))


def _focus_existing_window() -> None:
    """重复打开客户端时，恢复并置顶已经在运行的 G Manager 窗口。"""
    if sys.platform != "win32":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found: list[int] = []
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        if buffer.value.startswith("G Manager"):
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(enum_proc(callback), 0)
    if found:
        hwnd = found[0]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)


def _visible_browser_hwnds() -> set[int]:
    """枚举当前系统可见的 Chromium 系浏览器顶层窗口句柄。"""
    if sys.platform != "win32":
        return set()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hwnds: set[int] = set()
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "Chrome_WidgetWin_1":
            hwnds.add(int(hwnd))
        return True

    user32.EnumWindows(enum_proc(callback), 0)
    return hwnds


def _wait_for_browser_window(proc: subprocess.Popen, before: set[int], timeout: float = 15.0) -> None:
    """轮询等待新拉起的独立浏览器真实窗口弹出，避免前端加载弹窗过早关闭。"""
    if sys.platform != "win32":
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise CollectorError("browser_unavailable", "未能打开独立浏览器，请先检查代理连通或关闭占用窗口后重试")
        if _visible_browser_hwnds() - before:
            time.sleep(0.15)
            return
        time.sleep(0.2)


class Desktop:
    """向可信工作台页面提供有限的桌面桥接功能。"""

    def __init__(self, origin: str = SERVER_ORIGIN):
        self._origin = origin
        self._window = None
        self._lock = RLock()
        self._cores = LocalCores()
        self._process = None
        self._local_server = None
        self._manual = {}
        self._nodes = []
        env_file = RUNTIME_DIR / ("server.env" if origin == LOCAL_ORIGIN else "oci-collector.env")
        self._environment = read_environment(env_file)
        if not self._environment.get("GM_COLLECTOR_TOKEN") and origin != LOCAL_ORIGIN:
            self._environment = read_environment(RUNTIME_DIR / "oci-collector.env")
        self._environment["GM_CLOUD_URL"] = origin

    def _trusted(self):
        """仅允许当前连接的工作台页面调用本机方法。"""
        # WebView2 的地址事件也可能带 .NET Uri，先转成字符串再校验整个来源。
        location = urlsplit(str(self._window.get_current_url() or ""))
        if f"{location.scheme}://{location.netloc}" != self._origin or location.path != "/":
            raise ValueError("请回到 G Manager 工作台")

    def _result(self, callback, *, serialized=True):
        """统一返回动作状态。错误信息不回显订阅地址、代理参数或令牌。"""
        try:
            self._trusted()
            with self._lock if serialized else nullcontext():
                return {"ok": True, "data": callback()}
        except CollectorError as error:
            return {"ok": False, "message": error.message}
        except ValueError as error:
            return {"ok": False, "message": str(error) if type(error) is ValueError else "本机参数无效"}
        except (KeyError, OSError, RuntimeError, TclError, WorkerError, httpx.HTTPError, httpx.InvalidURL):
            return {"ok": False, "message": "本机操作失败，请核对文件、节点或服务器连接"}

    def read_admin_login(self, username=None):
        """按调用阶段读取已记住的账号或匹配密码。"""
        return self._result(lambda: read_login(self._origin, username), serialized=False)

    def update_admin_login(self, username, password):
        """保存已验证的管理员登录，或按用户选择清除本机凭据。"""
        return self._result(lambda: update_login(self._origin, username, password), serialized=False)

    def choose_engine(self):
        """由用户挑选一个本机 Mihomo EXE；不会接收网页提供的文件路径。"""
        def install():
            paths = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=("Mihomo (*.exe)",))
            if not paths:
                return None
            source = Path(paths[0])
            if source.suffix.lower() != ".exe" or not source.is_file():
                raise ValueError("请选择 Mihomo Windows 可执行文件")
            HOME.mkdir(exist_ok=True)
            if source.resolve() != ENGINE.resolve():
                copyfile(source, ENGINE)
            return True
        return self._result(install)

    def _download(self, url, limit):
        """预览 HTTPS 主机并确认访问，地址与响应由本机直接处理。"""
        if not isinstance(url, str) or len(url) > 4096:
            raise ValueError("HTTPS 地址过长")
        address = urlsplit(url)
        if address.scheme != "https" or not address.hostname or address.username or address.password or address.fragment:
            raise ValueError("请输入代理服务商的 HTTPS 链接")
        if not self._window.create_confirmation_dialog("访问代理服务", f"允许从 {address.hostname} 获取代理？"):
            return None
        return read_https(url, limit)

    def import_nodes(self, subscription=""):
        """导入本地 YAML 或直接访问 HTTPS 节点订阅；仅返回节点名称和协议。"""
        def load():
            if subscription:
                payload = self._download(subscription, MAX_FILE)
                if payload is None:
                    return []
            else:
                paths = self._window.create_file_dialog(webview.FileDialog.OPEN,
                                                       file_types=("Mihomo YAML (*.yaml;*.yml)",))
                if not paths:
                    return []
                with Path(paths[0]).open("rb") as source:
                    payload = source.read(MAX_FILE + 1)
            self._nodes = parse_nodes(payload)
            return [{"index": index, "name": node["name"], "type": node["type"]}
                    for index, node in enumerate(self._nodes)]
        return self._result(load)

    def extract_proxy(self, url, protocol, provider):
        """读取通用代理 API，页面只获得可选端点的名称和协议。"""
        def load():
            if not isinstance(provider, str) or not 1 <= len(provider) <= 45 or any(ord(c) < 32 for c in provider):
                raise ValueError("请指定有效的代理平台名称")
            payload = self._download(url, MAX_RESPONSE)
            if payload is None:
                return []
            self._nodes = parse_api_response(payload, protocol, provider)
            return [{"index": index, "name": node["name"], "type": node["_protocol"]}
                    for index, node in enumerate(self._nodes)]
        return self._result(load)

    def activate_node(self, index):
        """仅启动选中的节点，返回可用于云端代理记录的回环地址。"""
        def start():
            if type(index) is not int or not 0 <= index < len(self._nodes):
                raise ValueError("请选择已导入的节点")
            node = self._nodes[index]
            # API 返回无凭据的网关可直接连接，无需启动代理内核。
            if "_protocol" in node and "username" not in node:
                return {"name": node["name"], "host": node["server"], "port": node["port"],
                        "protocol": node["_protocol"], "provider": node["_provider"]}
            return self._cores.prepare(node)
        return self._result(start)

    def _auth(self, configuration, user, password, *, required=False):
        """验证网页传入的临时认证字段，返回 HTTPX 或 SSH 可用的本机认证对。"""
        if not isinstance(user, str) or not isinstance(password, str):
            raise ValueError("请填写有效的代理用户名和密码")
        if not user and not password and not required:
            return None
        if not user or not password or any(ord(char) < 32 or ord(char) == 127 for char in user + password):
            raise ValueError("请同时填写代理用户名和密码，且不能包含控制字符")
        size = 255
        if configuration.protocol in {"http", "https"} and ":" in user:
            raise ValueError("HTTP 代理用户名不能含冒号")
        if len(user.encode("utf-8")) > size or len(password.encode("utf-8")) > size:
            raise ValueError(f"代理用户名或密码超过 {size} 字节")
        return user, password

    def _saved_proxy_auth(self, proxy_id: int, endpoint: ProxySettings) -> tuple[str, str] | None:
        """只为已批准并精确匹配端点的台账读取 Windows 凭据，返回值仅在 Python 内使用。"""
        if type(proxy_id) is not int or not 0 < proxy_id < 2**63:
            return None
        approved = approved_endpoint(load_settings(DEFAULT_SETTINGS), {
            "id": proxy_id, "host": endpoint.host, "port": endpoint.port, "protocol": endpoint.protocol,
        })
        if approved is None or not approved.credentials:
            return None
        return proxy_auth(proxy_id, approved)

    def read_proxy_auth(self, proxy_id, endpoint):
        """编辑页仅获得该端点的用户名和已保存状态；密码继续只在本机使用。"""
        def read():
            self._trusted()
            if type(proxy_id) is not int or not 0 < proxy_id < 2**63 or not isinstance(endpoint, dict):
                raise ValueError("请选择已保存的代理台账")
            configuration = proxy_settings(endpoint)
            try:
                auth = self._saved_proxy_auth(proxy_id, configuration)
            except CollectorError as error:
                if error.code != "proxy_credentials_missing":
                    raise
                auth = None
            # 凭据动作如果等待过其他本机操作，返回之前再次确认窗口还停留在可信页面。
            self._trusted()
            return {"username": auth[0] if auth else None, "password_saved": auth is not None}
        return self._result(read)

    def _ssh_node(self, name, host, port, user, host_key, password):
        """构建带主机公钥校验的 SSH 节点。"""
        endpoint = proxy_settings({"host": host, "port": port, "protocol": "socks5"})
        if not isinstance(name, str) or not 0 < len(name) <= 80 or not isinstance(host_key, str) or len(host_key) > 2048:
            raise ValueError("请填写 SSH 连接名称及主机公钥")
        auth = self._auth(endpoint, user, password, required=True)
        fields = host_key.split()
        if len(fields) < 2 or not fields[0].startswith(("ssh-", "ecdsa-")):
            raise ValueError("SSH 主机公钥需以 ssh-ed25519、ssh-rsa 或 ecdsa 开头")
        try:
            payload = b64decode(fields[1], validate=True)
            length = int.from_bytes(payload[:4], "big")
            if length == 0 or payload[4:4 + length] != fields[0].encode("ascii"):
                raise ValueError
        except (ValueError, UnicodeError):
            raise ValueError("SSH 主机公钥无效，请复制完整的一行公钥") from None
        return {"name": name, "type": "ssh", "server": endpoint.host, "port": port,
                "username": auth[0], "password": auth[1], "host-key": [" ".join(fields[:2])]}

    def prepare_ssh(self, name, host, port, user, host_key, password=None):
        """为独立 SSH 出站开启回环 SOCKS，校验固定的 SSH 公钥。"""
        def start():
            secret = password
            if secret is None:
                root = Tk()
                root.withdraw()
                root.attributes("-topmost", True)
                try:
                    secret = simpledialog.askstring("G Manager · SSH", "输入 SSH 密码", show="*", parent=root)
                finally:
                    root.destroy()
                if secret is None:
                    return None
            return self._cores.prepare(self._ssh_node(name, host, port, user, host_key, secret))
        return self._result(start)

    def test_proxy(self, draft, proxy_id=None):
        """在本机通道测 DNS、TCP 和实际 HTTPS 出口。测试凭据只供本次连接使用。"""
        def check():
            if draft is None:
                return regional_probe()
            if not isinstance(draft, dict):
                raise ValueError("代理地址格式无效")
            if draft.get("protocol") == "ssh":
                node = self._ssh_node("SSH 连接测试", draft.get("host"), draft.get("port"), draft.get("username"),
                                      draft.get("host_key"), draft.get("password"))
                HOME.mkdir(exist_ok=True)
                with TemporaryDirectory(prefix="ssh-probe-", dir=HOME) as directory:
                    cores = LocalCores(Path(directory))
                    try:
                        endpoint = proxy_settings(cores.prepare(node))
                        report = regional_probe(endpoint, cores.credentials(endpoint.port))
                        if not report["http_ok"]:
                            report["reason"] = "SSH 隧道未能完成 HTTPS 请求，请核对主机公钥、SSH 密码及转发权限。"
                        return report
                    finally:
                        cores.close()
            endpoint = proxy_settings(draft)
            user, password = draft.get("username", ""), draft.get("password", "")
            if isinstance(user, str) and user and password == "":
                # 编辑页可以回显已保存用户名，但不会把旧密码或占位字符送回本机。
                auth = self._saved_proxy_auth(proxy_id, endpoint)
                if auth is None or auth[0] != user:
                    raise ValueError("请输入当前代理端点和用户名对应的密码")
            else:
                auth = self._auth(endpoint, user, password)
            if not auth and endpoint.host == "127.0.0.1" and endpoint.protocol == "socks5h":
                auth = self._cores.credentials(endpoint.port)
                if auth:
                    self._cores.ensure(endpoint.port)
            if not auth:
                auth = self._saved_proxy_auth(proxy_id, endpoint)
            return regional_probe(endpoint, auth)
        return self._result(check, serialized=True)

    def configure_proxy_auth(self, proxy_id, draft):
        """将表单凭据保存到当前 Windows 用户，对应确定的台账 ID 和端点。"""
        def store():
            if type(proxy_id) is not int or not 0 < proxy_id < 2**63 or not isinstance(draft, dict):
                raise ValueError("请选择已保存的代理台账")
            configuration = proxy_settings({**draft, "credentials": True})
            auth = self._auth(configuration, draft.get("username"), draft.get("password"), required=True)
            save_credential(proxy_id, configuration, *auth)
            save_proxy_approval(DEFAULT_SETTINGS, proxy_id, configuration)
            return True
        return self._result(store)

    def environment_runtime(self, profiles):
        """只返回给定 Chrome 或 Edge 专用目录的本机运行状态。"""
        def check():
            if not isinstance(profiles, list) or len(profiles) > 250:
                raise ValueError("本机状态每批最多查询 250 个配置")
            return {row["id"]: profile_runtime(row["kind"], row["profile"])
                    for row in profiles if isinstance(row, dict) and type(row.get("id")) is int
                    and isinstance(row.get("kind"), str) and isinstance(row.get("profile"), str)}
        return self._result(check, serialized=False)

    def open_environment(self, identifier, google_sign_in=False, force=False):
        """按服务器已绑定的环境打开专用浏览器。代理信息以服务端记录为准。"""
        def start():
            settings, _client, row = self._registered_environment(identifier)
            if not self._authorize_environment(settings, row):
                return False
            # 代理不通时先让用户确认，确认过就照样打开，不擅自拦住手动操作。
            if force is not True:
                blocked = proxy_block_message(settings, row.get("proxy"))
                if blocked:
                    return {"proxy_unreachable": True, "message": blocked}
            profile = row["external_id"]
            options = ["--open-profile", profile, "--browser", row["kind"]]
            if google_sign_in is True:
                options.append("--google-sign-in")
            if force is True:
                # 用户确认过代理不通也要打开：跳过代理预检，浏览器照样启动。
                options.append("--allow-unverified-route")
            before = _visible_browser_hwnds()
            proc = self._launch(options, False)
            with self._lock:
                self._manual[profile] = proc
            _wait_for_browser_window(proc, before)
            return True
        return self._result(start, serialized=False)

    def check_environment_locale(self, identifier):
        """只测界面和网页语言，不查时区，不访问 Google。"""
        def check():
            settings, client, row = self._registered_environment(identifier)
            if not self._authorize_environment(settings, row):
                return False
            # 避免启动时因“跟随出口”额外查询时区，不修改台账原始设置。
            options = dict(row["options"] or {})
            options.pop("timezone", None)
            browser = {"profile_id": row["external_id"], "kind": row["kind"], "options": options}
            settings = load_settings(DEFAULT_SETTINGS)
            binding = resolve_browser_proxy(settings, browser, row["proxy"])
            with open_check_page(settings, browser, binding, create=True, headless=True) as session:
                session.page.goto("about:blank")
                sample = measure_locale(session.page, row["kind"], language_only=True)
            if not sample:
                raise ValueError("未读到浏览器语言，请关闭该环境后重试")
            client.post(f"/api/collector/environments/{identifier}/locale", {
                "configuration_at": row["configuration_at"], "browser_locale": sample, "language_only": True,
            })
            return True
        return self._result(check)

    def check_environment_exit(self, identifier):
        """只在专用浏览器打开出口诊断页并提交证据，无需绑定 Google 账号。"""
        def check():
            settings, client, row = self._registered_environment(identifier)
            if not self._authorize_environment(settings, row):
                return None
            browser = {"profile_id": row["external_id"], "kind": row["kind"], "options": row["options"]}
            settings = load_settings(DEFAULT_SETTINGS)
            binding = resolve_browser_proxy(settings, browser, row["proxy"])
            with open_check_page(settings, browser, binding, create=True, headless=True) as session:
                bridge = session.bridge
                before = bridge.count(TRACE_HOST) if bridge else 0
                network = check_browser_network(session.page)
                if not network["exit_ip"] or not network["exit_country"]:
                    raise ValueError(network["reason"] or "本次未取得出口国家或地区")
                if binding and (not bridge or bridge.count(TRACE_HOST) <= before):
                    raise ValueError("无法验证出口诊断请求是否走了该环境的代理")
            client.post(f"/api/collector/environments/{identifier}/network", {
                "configuration_at": row["configuration_at"], "exit_ip": network["exit_ip"], "exit_country": network["exit_country"],
            })
            return network["exit_country"]
        return self._result(check)

    def _registered_environment(self, identifier):
        """读取可信服务的原始绑定，避免页面用任意参数打开本机浏览器。"""
        if type(identifier) is not int or identifier <= 0:
            raise ValueError("请选择已保存的环境")
        settings = load_settings(DEFAULT_SETTINGS)
        ca = self._environment.get("GM_COLLECTOR_CA_FILE")
        verify = ssl.create_default_context(cafile=ca) if ca else True
        client = CloudClient(replace(settings, cloud_url=self._origin), self._environment["GM_COLLECTOR_TOKEN"], verify=verify)
        records = client.request("GET", "/api/collector/environments")["environments"]
        row = next((item for item in records if item["id"] == identifier), None)
        if not row:
            raise ValueError("该环境需要使用 Chrome 或 Edge")
        profile, kind = row["external_id"], row["kind"]
        manual = self._manual.get(profile)
        if (manual and manual.poll() is None) or profile_runtime(kind, profile) == "running":
            raise ValueError("请先关闭该环境的专用浏览器或等待本次核验结束")
        return settings, client, row

    def _authorize_environment(self, settings, row):
        """核对并保存本机代理批准，与手动打开和综合核验共用绑定。"""
        proxy = row.get("proxy")
        endpoint = None
        proxy_id = None
        if proxy:
            proxy_id = proxy["id"]
            details = f'{proxy["protocol"]} · {proxy["host"]}:{proxy["port"]}'
            approved = settings.proxy_profiles.get(proxy_id)
            already = approved and (approved.host, approved.port, approved.protocol) == (
                proxy["host"], proxy["port"], proxy["protocol"]
            )
            if not already and not self._window.create_confirmation_dialog("授权环境代理", details):
                return False
            engine_auth = self._cores.credentials(proxy["port"]) if proxy["host"] == "127.0.0.1" and proxy["protocol"] == "socks5h" else None
            if engine_auth:
                self._cores.ensure(proxy["port"])
            endpoint = {key: proxy[key] for key in ("host", "port", "protocol")}
            endpoint["credentials"] = bool(engine_auth or (already and approved.credentials))
            if engine_auth:
                save_credential(proxy_id, proxy_settings(endpoint), *engine_auth)
        save_environment(DEFAULT_SETTINGS, row["external_id"], row["kind"], proxy_id, endpoint)
        return True

    def _launch(self, options, managed):
        """复用已打包的采集进程，并持续消费输出。"""
        process = worker_process(options, self._environment.copy(), subprocess.PIPE if managed else subprocess.DEVNULL)
        def drain():
            if process.stdout:
                with process.stdout:
                    for _ in process.stdout:
                        pass
        Thread(target=drain, daemon=True).start()
        return process

    def open_direct_proxy_settings(self):
        """打开本软件的原生凭据管理窗口，代理口令从不经过网页。"""
        def start():
            command = [sys.executable, "--classic"] if PACKAGED else [sys.executable, "-m", "gm_collector.client_window"]
            subprocess.Popen(command, cwd=PROJECT_ROOT if PACKAGED else PROJECT_ROOT / "collector",
                             creationflags=subprocess.CREATE_NO_WINDOW)
            return True
        return self._result(start)

    def start_collection(self):
        """为已批准的节点恢复回环监听，再启动采集。"""
        def start():
            if self._process and self._process.poll() is None:
                return True
            settings = load_settings(DEFAULT_SETTINGS)
            for proxy_id in set(settings.browser_proxy_bindings.values()):
                proxy = settings.proxy_profiles.get(proxy_id)
                if proxy and proxy.host == "127.0.0.1" and self._cores.credentials(proxy.port):
                    self._cores.ensure(proxy.port)
            self._process = self._launch(["--managed"], True)
            return True
        return self._result(start)

    def stop_collection(self):
        """停止采集并让工作人员完成当前任务。"""
        return self._result(self._stop)

    def _stop(self):
        """发送关闭信号，让已领取的任务正常收尾。"""
        if self._process and self._process.poll() is None and self._process.stdin and not self._process.stdin.closed:
            self._process.stdin.close()
        return True

    def _close(self):
        """应用退出时先停止进行中的养号任务，再回收本机代理、采集进程及本机后台服务树。"""
        if self._origin == LOCAL_ORIGIN:
            with suppress(httpx.HTTPError):
                httpx.post(
                    f"{self._origin}/api/warmup/cancel-active",
                    headers={"X-GM-Request": "1"}, timeout=1.5, trust_env=False,
                )
        self._stop()
        self._cores.close()
        _stop_process_tree(getattr(self, "_local_server", None))
        self._local_server = None


def _local_service_ready(origin: str) -> bool:
    """检测本机内置服务是否已在回环端口就绪。"""
    try:
        response = httpx.get(f"{origin}/api/health", timeout=0.6, trust_env=False)
        return response.status_code == 200
    except httpx.HTTPError:
        return False


def _stop_process_tree(proc: subprocess.Popen | None) -> None:
    """强制回收拉起的本机后台进程及其子进程。"""
    if proc is not None and proc.poll() is None:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )


def _start_local_service(origin: str) -> subprocess.Popen | None:
    """Windows 本地版双击软件时自动静默拉起本机服务，无需手动开网页或脚本。"""
    if _local_service_ready(origin):
        return None
    script = PROJECT_ROOT / "scripts" / "start-local.ps1"
    if not script.is_file():
        raise FileNotFoundError(f"未找到本机启动脚本：{script}")
    proc = subprocess.Popen(
        [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-WindowStyle", "Hidden", "-File", str(script), "-SkipBuild",
        ],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    deadline = time.monotonic() + 35.0
    while time.monotonic() < deadline:
        if _local_service_ready(origin):
            return proc
        if proc.poll() is not None:
            raise RuntimeError("本机内置服务启动后提前退出，请检查本机环境配置")
        time.sleep(0.25)
    _stop_process_tree(proc)
    raise RuntimeError("本机内置服务启动超时，请检查本机环境配置")


def _default_origin() -> str:
    """打包版按同级 edition.txt 自动区分服务器版与 Windows 本地版；默认连服务器。"""
    if PACKAGED:
        marker = Path(sys.executable).resolve().parent / "edition.txt"
        try:
            if marker.read_text(encoding="utf-8").strip().lower() == "local":
                return LOCAL_ORIGIN
        except OSError:
            pass
    return SERVER_ORIGIN


def main():
    """打开内嵌工作台。支持 --local 自动启停本机服务，或 --url 连指定服务器地址。"""
    import argparse
    instance_handle = _acquire_single_instance()
    if instance_handle is None:
        _focus_existing_window()
        return 0
    try:
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--local", action="store_true")
        parser.add_argument("--url", default="")
        args, _ = parser.parse_known_args()
        origin = LOCAL_ORIGIN if args.local else _default_origin()
        if args.url:
            origin = validate_endpoint(args.url)
        local_file(DEFAULT_SETTINGS)
        local_server = _start_local_service(origin) if origin == LOCAL_ORIGIN else None
        bridge = Desktop(origin)
        bridge._local_server = local_server
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        title = "G Manager · Windows 本地版" if origin == LOCAL_ORIGIN else "G Manager · 服务器版"
        try:
            window = webview.create_window(title, origin, js_api=bridge, width=1320, height=880,
                                          min_size=(780, 590), text_select=True)
            bridge._window = window
            webview.start(gui="edgechromium", private_mode=True, storage_path=str(RUNTIME_DIR / "webview"))
        finally:
            bridge._close()
        return 0
    finally:
        _release_single_instance(instance_handle)
