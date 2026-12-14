"""采集端入口。通过 Windows 启动脚本安装依赖和传递本机配置。"""

from __future__ import annotations

import argparse  # 标准库。解析打开配置、保存凭据和单次采集的命令参数。
import logging  # 标准库。在终端提供步骤状态和预定义排查信息。
import os  # 标准库。令牌仅从进程环境读取。
from pathlib import Path  # 标准库。解析本地配置和可选 CA 文件。
import ssl  # 标准库。为内部 HTTPS 添加受信任 CA。
import sys  # 标准库。将环境或参数错误以非零退出状态返回脚本。
from threading import Event, Thread  # 标准库。监听桌面客户端的停止信号。
from urllib.parse import quote  # 标准库。编码单个浏览器标识路径段。

from .browser import open_manual_profile
from .proxy import resolve_browser_proxy, store_credential
from .settings import CollectorError, DEFAULT_SETTINGS, load_settings
from .worker import CloudClient, WorkerError, run_worker


def receive_stop(stopped: Event) -> None:
    """桌面客户端发送一行停止信号，或关闭管道时，结束后续任务领取。"""
    try:
        # 读取管道原始字节，采集端提前退出时不会有线程持有 Python 标准输入缓冲区的锁。
        os.read(sys.stdin.fileno(), 1)
    except OSError:
        pass
    finally:
        stopped.set()


def check_manual_binding(cloud: CloudClient, settings, kind: str, profile_id: str, *, allow_unverified: bool = False) -> dict:
    """打开交互浏览器前，核对该环境的云端代理和本机绑定。"""
    response = cloud.request("GET", f"/api/collector/environments/{kind}/{quote(profile_id, safe='')}")
    environment = response.get("environment")
    if "environment" not in response or (environment is not None and not isinstance(environment, dict)):
        raise WorkerError(None, "后台没有返回有效的环境绑定。")
    if environment is not None and (
        (environment.get("kind"), environment.get("external_id")) != (kind, profile_id)
        or "proxy" not in environment
        or (environment["proxy"] is not None and not isinstance(environment["proxy"], dict))
    ):
        raise WorkerError(None, "后台返回了其他环境的绑定。")
    proxy = environment.get("proxy") if environment else None
    try:
        resolve_browser_proxy(settings, {"kind": kind, "profile_id": profile_id}, proxy)
    except CollectorError:
        # 用户已确认照常打开时，本机绑定不一致也不拦住手动打开浏览器。
        if not allow_unverified:
            raise
    return (environment.get("options") or {}) if environment else {}


def make_settings_loader(settings_path: Path):
    """返回基于文件变更检测的热重载函数，用于桌面和运行器常驻采集端。"""
    last_signature = [None]
    try:
        stat_info = settings_path.stat()
        last_signature[0] = (stat_info.st_mtime_ns, stat_info.st_size)
    except OSError:
        pass

    def reload_settings(current):
        try:
            info = settings_path.stat()
            signature = (info.st_mtime_ns, info.st_size)
            if signature != last_signature[0]:
                updated = load_settings(settings_path)
                last_signature[0] = signature
                logging.getLogger("g-manager.collector").info(
                    "检测到采集配置更新，已热重载（%d 个环境，%d 条代理）。",
                    len(updated.browser_profiles),
                    len(updated.proxy_profiles),
                )
                return updated
        except (OSError, ValueError, CollectorError):
            logging.getLogger("g-manager.collector").warning("热重载采集配置失败，继续使用当前配置。")
        return current

    return reload_settings


def main() -> int:
    """解析命令行，运行一种采集端操作。成功返回 0，配置错误返回 1。"""
    parser = argparse.ArgumentParser(description="Google 账号地区核验 Windows 采集端")
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS, help="本机采集端 JSON 配置文件")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--open-profile", help="以交互模式打开本机独立 Chrome 或 Edge 配置")
    modes.add_argument("--set-proxy-credential", type=int, help="将指定代理的凭据保存到当前 Windows 用户的凭据库")
    modes.add_argument("--once", action="store_true", help="领取至多一个任务后退出")
    parser.add_argument("--browser", default="chrome", choices=("chrome", "edge"), help="交互登录时使用的浏览器")
    parser.add_argument(
        "--allow-unverified-route", action="store_true",
        help="用户已确认代理不通也要打开时，跳过代理预检直接打开专用配置",
    )
    parser.add_argument("--google-sign-in", action="store_true", help="在指定专用配置中打开 Google 官方登录")
    parser.add_argument("--url", help="在指定专用配置中打开的 HTTPS 目标网址")
    parser.add_argument("--runner", action="store_true", help="以云端服务器运行器模式启动，支持自动热重载配置")
    parser.add_argument("--managed", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    runner_mode = bool(args.runner or os.environ.get("GM_RUNNER_MODE") == "1")
    if args.google_sign_in and not args.open_profile:
        parser.error("--google-sign-in 需要同时指定 --open-profile")
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
    if os.environ.get("GM_ENFORCE_PINNED_PYTHON") == "1" and sys.version_info[:3] != (3, 13, 17):
        print("请使用 Python 3.13.17。", file=sys.stderr)
        return 1
    try:
        settings = load_settings(args.settings)
        if args.set_proxy_credential is not None:
            item = settings.proxy_profiles.get(args.set_proxy_credential)
            if not item or not item.credentials:
                raise CollectorError("configuration_error", "请先在本机配置该代理并启用 credentials。")
            store_credential(args.set_proxy_credential, item)
            print("代理凭据已加密保存。")
            return 0
        token = os.environ.get("GM_COLLECTOR_TOKEN", "").strip()
        if not token:
            raise CollectorError("configuration_error", "请为进程设置独立的 GM_COLLECTOR_TOKEN。")
        ca_file = os.environ.get("GM_COLLECTOR_CA_FILE")
        verify = ssl.create_default_context(cafile=ca_file) if ca_file else True
        cloud = CloudClient(settings, token, verify=verify)
        if args.open_profile:
            if args.url and not args.url.startswith("https://"):
                raise CollectorError("configuration_error", "仅支持在环境浏览器中打开 HTTPS 网址。")
            options = check_manual_binding(
                cloud, settings, args.browser, args.open_profile, allow_unverified=args.allow_unverified_route,
            )
            open_manual_profile(
                settings, args.browser, args.open_profile, options,
                google_sign_in=args.google_sign_in, allow_unverified=args.allow_unverified_route,
                target_url=args.url,
            )
            return 0
        stopped = Event()
        if args.managed:
            Thread(target=receive_stop, args=(stopped,), daemon=True).start()
        settings_loader = None if args.once else make_settings_loader(args.settings)
        run_worker(
            cloud, settings, once=args.once, stopped=stopped,
            runner_mode=runner_mode, settings_loader=settings_loader,
        )
        return 0
    except CollectorError as error:
        print(error.message, file=sys.stderr)
    except WorkerError as error:
        status = f"（HTTP {error.status}）" if error.status else ""
        print(f"{error}{status}", file=sys.stderr)
    except (OSError, ValueError):
        print("采集端配置或本机证书不可读取，请检查本机 JSON 配置和证书路径。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
