"""环境独立浏览器交互打开：服务器模式通过 Xvfb + x11vnc + noVNC 提供可视化浏览器，本地模式拉起本机 Chrome/Edge。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
from threading import RLock
import time
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .auth import COOKIE
from .ledger import get_environment
from .models import BrowserProfile, ProxyProfile
from .runner_registry import PROFILE_ROOT, PROXY_CREDENTIALS, _proxy_credential_identity

router = APIRouter(prefix="/api")

DEFAULT_OPEN_URL = "https://www.google.com/"
GOOGLE_SIGN_IN_URL = "https://accounts.google.com/AccountChooser?" + urlencode({
    "continue": "https://policies.google.com/terms?hl=zh-CN",
})


def _validate_target_url(value: str | None, *, google_sign_in: bool) -> str:
    """只允许 https:// 网址进入环境浏览器，拒绝本地文件或脚本协议。"""
    if not value:
        return GOOGLE_SIGN_IN_URL if google_sign_in else DEFAULT_OPEN_URL
    parsed = urlsplit(value.strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise HTTPException(422, "仅允许在环境浏览器中打开 HTTPS 网页")
    return value.strip()


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_tcp(port: int, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            try:
                sock.connect(("127.0.0.1", port))
                return True
            except OSError:
                time.sleep(0.15)
    return False


def _find_chromium_executable() -> str:
    """定位容器内 Playwright 安装的 Chromium 可执行文件。"""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        path = pw.chromium.executable_path
    if not path or not Path(path).is_file():
        raise HTTPException(503, "服务器内置 Chromium 不可用")
    return path


def _load_proxy_auth(proxy: ProxyProfile | None) -> tuple[str, str] | None:
    if not proxy:
        return None
    identity = _proxy_credential_identity(proxy.id, proxy.host, proxy.port, proxy.protocol)
    try:
        stored = json.loads(PROXY_CREDENTIALS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = stored.get(identity) if isinstance(stored, dict) else None
    if isinstance(value, list) and len(value) == 2 and all(isinstance(item, str) and item for item in value):
        return value[0], value[1]
    return None


@dataclass
class RemoteBrowserSession:
    environment_id: int
    display: int
    vnc_port: int
    url: str
    xvfb: subprocess.Popen
    window_manager: subprocess.Popen | None
    x11vnc: subprocess.Popen
    browser: subprocess.Popen
    bridge_cm: object | None = None
    lock_cm: object | None = None
    extra_processes: list[subprocess.Popen] = field(default_factory=list)

    def alive(self) -> bool:
        return self.browser.poll() is None and self.xvfb.poll() is None and self.x11vnc.poll() is None

    def close(self) -> None:
        for proc in (self.browser, self.x11vnc, self.window_manager, self.xvfb, *self.extra_processes):
            if proc is None:
                continue
            with suppress(OSError):
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
        if self.bridge_cm is not None:
            with suppress(Exception):
                self.bridge_cm.__exit__(None, None, None)
            self.bridge_cm = None
        if self.lock_cm is not None:
            with suppress(Exception):
                self.lock_cm.__exit__(None, None, None)
            self.lock_cm = None


def kill_local_profile_browsers(kind: str, profile_id: str, *, headless_only: bool = True) -> None:
    """在 Windows 本地模式下按隔离目录精准终止残留浏览器进程（不碰日常浏览器）。"""
    if sys.platform != "win32" or kind not in {"chrome", "edge"}:
        return
    directory = Path(__file__).resolve().parents[2] / ".local" / "profiles" / kind / profile_id
    if not directory.is_dir():
        return
    escaped = str(directory.resolve()).replace("'", "''")
    extra = " -and $_.CommandLine -like '*--headless*'" if headless_only else ""
    script = (
        f"$t = '{escaped}'; "
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" | "
        f"Where-Object {{ $_.CommandLine -and $_.CommandLine.Contains($t){extra} }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", script],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


class RemoteBrowserManager:
    """管理每个环境在服务器端的有头可视化浏览器或本地拉起进程。"""

    def __init__(self) -> None:
        self._lock = RLock()
        self._remote: dict[int, RemoteBrowserSession] = {}
        self._local: dict[int, subprocess.Popen] = {}
        self._local_profiles: dict[int, tuple[str, str]] = {}

    def active_statuses(self) -> dict[int, str]:
        with self._lock:
            result: dict[int, str] = {}
            for env_id, sess in list(self._remote.items()):
                if sess.alive():
                    result[env_id] = "running"
                else:
                    sess.close()
                    del self._remote[env_id]
            for env_id, proc in list(self._local.items()):
                if proc.poll() is None:
                    result[env_id] = "running"
                else:
                    del self._local[env_id]
            return result

    def get_remote(self, environment_id: int) -> RemoteBrowserSession | None:
        with self._lock:
            sess = self._remote.get(environment_id)
            if sess and not sess.alive():
                sess.close()
                del self._remote[environment_id]
                return None
            return sess

    def close_environment(self, environment_id: int) -> bool:
        with self._lock:
            closed = False
            sess = self._remote.pop(environment_id, None)
            if sess is not None:
                sess.close()
                closed = True
            proc = self._local.pop(environment_id, None)
            local_profile = self._local_profiles.pop(environment_id, None)
            if proc is not None:
                with suppress(OSError):
                    if proc.poll() is None:
                        if sys.platform == "win32":
                            subprocess.run(
                                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            )
                        else:
                            proc.terminate()
                closed = True
            if local_profile is not None:
                kill_local_profile_browsers(*local_profile, headless_only=False)
                closed = True
            return closed

    def close_all(self) -> None:
        with self._lock:
            for env_id in list(self._remote.keys()):
                self.close_environment(env_id)
            for env_id in list(self._local.keys()):
                self.close_environment(env_id)

    def _pick_display(self) -> int:
        used = {sess.display for sess in self._remote.values()}
        for candidate in range(20, 90):
            if candidate not in used and not Path(f"/tmp/.X{candidate}-lock").exists():
                return candidate
        raise HTTPException(503, "服务器可视化浏览器会话已达上限，请先关闭其他浏览器窗口")

    def open_remote(
        self,
        environment: BrowserProfile,
        proxy: ProxyProfile | None,
        target_url: str,
        *,
        restart_for_url: bool = True,
    ) -> dict:
        with self._lock:
            existing = self.get_remote(environment.id)
            if existing is not None:
                if not restart_for_url or existing.url == target_url:
                    return {
                        "mode": "remote",
                        "environment_id": environment.id,
                        "vnc_url": f"/api/novnc/vnc.html?autoconnect=1&resize=scale&path=api/environments/{environment.id}/browser/ws",
                    }
                self.close_environment(environment.id)

            if not (shutil.which("Xvfb") and shutil.which("x11vnc")):
                raise HTTPException(503, "服务器尚未安装 Xvfb / x11vnc 可视化组件")

            from gm_collector import platform_lock
            from gm_collector.bridge import browser_bridge
            from gm_collector.exit_locale import apply_exit_locale
            from gm_collector.profile_options import apply_preferences
            from gm_collector.settings import ProxySettings

            directory = PROFILE_ROOT / environment.kind / environment.external_id
            directory.mkdir(parents=True, exist_ok=True)
            lock_path = directory / ".g-manager-profile.lock"
            lock_cm = platform_lock.exclusive_lock(lock_path)
            try:
                lock_cm.__enter__()
            except Exception:
                raise HTTPException(409, "该环境正在执行后台检测或养号任务，请稍后再打开") from None
            if os.name == "posix":
                for stale in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
                    with suppress(OSError):
                        (directory / stale).unlink()

            bridge_cm = None
            xvfb = wm = x11vnc = browser = None
            try:
                proxy_cfg = ProxySettings(proxy.host, proxy.port, proxy.protocol, True) if proxy else None
                auth = _load_proxy_auth(proxy)
                if proxy_cfg is not None:
                    proxy_cfg = ProxySettings(proxy.host, proxy.port, proxy.protocol, auth is not None)
                    bridge_cm = browser_bridge(proxy_cfg, auth, allow_all_hosts=True)
                    bridge = bridge_cm.__enter__()
                    proxy_args = bridge.proxy_args()
                else:
                    proxy_args = []

                options = dict(environment.options or {})
                options.pop("timezone", None)
                preferences = apply_exit_locale(options, proxy_cfg, auth)
                apply_preferences(directory, preferences)

                display = self._pick_display()
                vnc_port = _free_loopback_port()
                browser_home = Path(tempfile.gettempdir()) / "gm-browser-home"
                (browser_home / ".config").mkdir(parents=True, exist_ok=True)
                (browser_home / ".cache").mkdir(parents=True, exist_ok=True)
                env = {key: value for key, value in os.environ.items() if not key.startswith("GM_")}
                env["DISPLAY"] = f":{display}"
                env["HOME"] = str(browser_home)
                env["XDG_CONFIG_HOME"] = str(browser_home / ".config")
                env["XDG_CACHE_HOME"] = str(browser_home / ".cache")

                xvfb = subprocess.Popen(
                    ["Xvfb", f":{display}", "-screen", "0", "1280x800x24", "-nolisten", "tcp"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                )
                time.sleep(0.4)
                if shutil.which("openbox"):
                    wm = subprocess.Popen(
                        ["openbox"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                    )

                chromium = _find_chromium_executable()
                args = [
                    chromium,
                    f"--user-data-dir={directory}",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-background-mode",
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--window-position=0,0",
                    "--window-size=1280,800",
                    *proxy_args,
                ]
                if language := preferences.get("interface_language"):
                    args.append(f"--lang={language}")
                args.append(target_url)

                browser = subprocess.Popen(
                    args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                )
                x11vnc = subprocess.Popen(
                    [
                        "x11vnc", "-display", f":{display}", "-localhost",
                        "-rfbport", str(vnc_port), "-nopw", "-forever", "-shared", "-quiet",
                    ],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                )
                if not _wait_tcp(vnc_port, timeout=8.0):
                    raise HTTPException(503, "云端环境浏览器 VNC 服务启动失败，请检查容器日志")
                time.sleep(0.5)
                if browser.poll() is not None:
                    raise HTTPException(503, "云端环境浏览器启动后异常退出，请检查容器日志")

                session = RemoteBrowserSession(
                    environment_id=environment.id,
                    display=display,
                    vnc_port=vnc_port,
                    url=target_url,
                    xvfb=xvfb,
                    window_manager=wm,
                    x11vnc=x11vnc,
                    browser=browser,
                    bridge_cm=bridge_cm,
                    lock_cm=lock_cm,
                )
                self._remote[environment.id] = session
                return {
                    "mode": "remote",
                    "environment_id": environment.id,
                    "vnc_url": f"/api/novnc/vnc.html?autoconnect=1&resize=scale&path=api/environments/{environment.id}/browser/ws",
                }
            except BaseException:
                for proc in (browser, x11vnc, wm, xvfb):
                    if proc is not None:
                        with suppress(OSError):
                            proc.terminate()
                if bridge_cm is not None:
                    with suppress(Exception):
                        bridge_cm.__exit__(None, None, None)
                with suppress(Exception):
                    lock_cm.__exit__(None, None, None)
                raise

    def open_local(
        self,
        environment: BrowserProfile,
        target_url: str,
        *,
        google_sign_in: bool = False,
        allow_unverified: bool = False,
    ) -> dict:
        """在 Windows 本地模式直接通过 gm_collector.cli 拉起本机独立 Chrome/Edge 环境。"""
        with self._lock:
            existing = self._local.get(environment.id)
            if existing is not None and existing.poll() is None:
                return {"mode": "local", "environment_id": environment.id, "already_running": True}

            collector_dir = Path(__file__).resolve().parents[2] / "collector"
            command = [
                sys.executable, "-m", "gm_collector.cli",
                "--open-profile", environment.external_id,
                "--browser", environment.kind,
                "--url", target_url,
            ]
            if google_sign_in:
                command.append("--google-sign-in")
            if allow_unverified:
                command.append("--allow-unverified-route")
            env = dict(os.environ)
            if collector_dir.is_dir():
                existing_pp = env.get("PYTHONPATH", "")
                env["PYTHONPATH"] = f"{collector_dir}{os.pathsep}{existing_pp}" if existing_pp else str(collector_dir)
            proc = subprocess.Popen(command, env=env)
            self._local[environment.id] = proc
            self._local_profiles[environment.id] = (environment.kind, environment.external_id)
            return {"mode": "local", "environment_id": environment.id, "already_running": False}


def is_environment_browser_open(
    manager: RemoteBrowserManager | None,
    environment: BrowserProfile | None,
    *,
    local_mode: bool,
) -> bool:
    """判断指定环境对应的云端可视化或本机独立浏览器是否处于打开状态。"""
    if environment is None or environment.deleted_at is not None:
        return False
    if manager is not None and manager.active_statuses().get(environment.id) == "running":
        return True
    if local_mode and sys.platform == "win32" and environment.kind in {"chrome", "edge"}:
        with suppress(Exception):
            from gm_collector.browser import profile_runtime

            if profile_runtime(environment.kind, environment.external_id) == "running":
                return True
        # 采集模块不在 sys.path 时，直接做一次非阻塞独占锁探测。
        import msvcrt

        lock_file = (
            Path(__file__).resolve().parents[2]
            / ".local"
            / "profiles"
            / environment.kind
            / environment.external_id
            / ".g-manager-profile.lock"
        )
        if lock_file.is_file():
            with suppress(OSError), lock_file.open("r+b") as handle:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    return True
                with suppress(OSError):
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    return False


class BrowserOpenInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str | None = Field(default=None, max_length=2048)
    google_sign_in: bool = False
    allow_unverified: bool = False


@router.get("/environments/browsers")
def list_browser_runtimes(request: Request):
    """列出当前正在服务器或本机运行交互窗口的环境状态。"""
    manager: RemoteBrowserManager = request.app.state.remote_browsers
    return {"runtimes": manager.active_statuses()}


@router.post("/environments/{environment_id}/browser/open")
def open_environment_browser(environment_id: int, request: Request, data: BrowserOpenInput | None = None):
    """按当前运行模式打开指定环境的独立浏览器（服务器可视化 noVNC 或 Windows 本机 Chrome/Edge）。"""
    payload = data or BrowserOpenInput()
    target_url = _validate_target_url(payload.url, google_sign_in=payload.google_sign_in)
    with request.app.state.database.read() as session:
        env = get_environment(session, environment_id)
        if env.kind not in {"chrome", "edge"}:
            raise HTTPException(409, "只有 Chrome 或 Edge 桌面环境可以打开浏览器")
        proxy = session.get(ProxyProfile, env.proxy_id) if env.proxy_id else None
        if proxy and proxy.deleted_at:
            proxy = None
    manager: RemoteBrowserManager = request.app.state.remote_browsers
    mode = getattr(request.app.state.settings, "deploy_mode", "local")
    if mode == "server":
        return manager.open_remote(env, proxy, target_url, restart_for_url=bool(payload.url or payload.google_sign_in))
    return manager.open_local(
        env, target_url,
        google_sign_in=payload.google_sign_in,
        allow_unverified=payload.allow_unverified,
    )


@router.post("/environments/{environment_id}/browser/close")
def close_environment_browser(environment_id: int, request: Request):
    """关闭指定环境的交互浏览器并释放配置锁。"""
    with request.app.state.database.read() as session:
        get_environment(session, environment_id)
    manager: RemoteBrowserManager = request.app.state.remote_browsers
    closed = manager.close_environment(environment_id)
    return {"closed": closed}


@router.websocket("/environments/{environment_id}/browser/ws")
async def remote_browser_websocket(websocket: WebSocket, environment_id: int):
    """鉴权管理员 Cookie 后将 noVNC WebSocket 字节流转发到本地 x11vnc。"""
    session_cookie = websocket.cookies.get(COOKIE, "")
    if not websocket.app.state.admin_sessions.valid(session_cookie):
        await websocket.close(code=4401)
        return
    manager: RemoteBrowserManager = websocket.app.state.remote_browsers
    remote = manager.get_remote(environment_id)
    if remote is None:
        await websocket.close(code=4404)
        return

    subprotocols = websocket.headers.get("sec-websocket-protocol", "")
    chosen = "binary" if "binary" in [item.strip() for item in subprotocols.split(",")] else None
    await websocket.accept(subprotocol=chosen)
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", remote.vnc_port)
    except OSError:
        await websocket.close(code=1011)
        return

    async def tcp_to_ws() -> None:
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                await websocket.send_bytes(chunk)
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass

    async def ws_to_tcp() -> None:
        try:
            while True:
                data = await websocket.receive_bytes()
                writer.write(data)
                await writer.drain()
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass

    tasks = [asyncio.create_task(tcp_to_ws()), asyncio.create_task(ws_to_tcp())]
    try:
        _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
    finally:
        writer.close()
        with suppress(Exception):
            await writer.wait_closed()
        with suppress(Exception):
            await websocket.close()
