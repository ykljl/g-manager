"""本地配置、浏览器目录及只显示安全诊断的异常。"""

from __future__ import annotations

# dataclass 根据字段自动生成初始化方法，frozen=True 固定一次采集所见的配置。
from dataclasses import dataclass, field
from ipaddress import ip_address  # 标准库。判断端点是否属于本机回环地址。
from pathlib import Path  # 标准库。Windows 下直接处理真实文件路径。
from urllib.parse import urlsplit  # 标准库。逐项验证 URL，避免账号凭据随重定向外发。
import json  # 标准库。读取 UTF-8 JSON 配置。
import os  # 标准库。读取配置和进程环境变量。
import sys  # Python 标准库。已打包时通过 EXE 定位项目数据盘。
import re  # 标准库。限制浏览器配置标识符。

def _packaged_project_root(executable: Path) -> Path:
    """兼容安装包独立目录（同级 project-root.txt）与 dist/<tag>/...，定位项目根目录。"""
    resolved = executable.resolve()
    marker = resolved.parent / "project-root.txt"
    try:
        candidate = Path(marker.read_text(encoding="utf-8").strip())
        if candidate.is_dir():
            return candidate.resolve()
    except OSError:
        pass
    for parent in resolved.parents:
        if parent.name.lower() == "dist":
            return parent.parent
    return resolved.parent


# dist/<tag> 或 dist/<tag>/<版本目录> 下的应用与源代码模式共用项目根目录及 .local 数据。
PACKAGED = getattr(sys, "frozen", False)
PROJECT_ROOT = _packaged_project_root(Path(sys.executable)) if PACKAGED else Path(__file__).resolve().parents[2]
RUNTIME_DIR = PROJECT_ROOT / ".local"


def _environment_path(name: str) -> Path | None:
    """读取可选的路径覆盖环境变量；未设置或为空时返回 None。"""
    value = os.environ.get(name, "").strip()
    return Path(value).expanduser() if value else None


# 服务器或容器可以用 GM_COLLECTOR_SETTINGS 把采集配置放到项目数据目录之外。
DEFAULT_SETTINGS = _environment_path("GM_COLLECTOR_SETTINGS") or RUNTIME_DIR / "collector.json"
# 排除 Windows 保留设备名，避免专用浏览器目录创建失败。
PROFILE_ID = re.compile(r"(?!(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])\Z)[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z", re.IGNORECASE)
BROWSER_KINDS = {"chrome", "edge"}
PROXY_PROTOCOLS = {"http", "https", "socks5", "socks5h"}


class CollectorError(Exception):
    """保存状态码与预定义提示，调用方可以安全地向管理端提交这些字段。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def is_loopback_host(host: str | None) -> bool:
    """判断 URL 的 host 是否是字面回环地址。传入 None 时返回 False。"""
    try:
        return host is not None and ip_address(host).is_loopback
    except ValueError:
        return False


def validate_endpoint(value: str, *, adspower: bool = False) -> str:
    """校验基础 URL。云端默认要求 HTTPS，本机开发和 AdsPower 使用字面回环地址。"""
    if not isinstance(value, str) or any(character.isspace() for character in value):
        raise ValueError("服务地址格式无效。")
    parts = urlsplit(value)
    local = is_loopback_host(parts.hostname)
    if (
        not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.port == 0
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or parts.scheme not in ("http", "https")
        or (parts.scheme == "http" and not local)
        or (adspower and not local)
    ):
        raise ValueError("云端地址须使用 HTTPS，AdsPower 和开发用 HTTP 地址须是回环 IP。")
    return value.rstrip("/")


@dataclass(frozen=True)
class ProxySettings:
    """Windows 管理员预先允许的代理条目，凭据留在当前用户的凭据管理器。"""

    host: str
    port: int
    protocol: str
    credentials: bool


def proxy_settings(row: dict) -> ProxySettings:
    """验证批准的代理地址，规范裸 IPv4、IPv6 和域名表示。"""
    host, port, protocol = row.get("host"), row.get("port"), row.get("protocol")
    credentials = row.get("credentials", False)
    if (
        not isinstance(host, str) or not 1 <= len(host) <= 253
        or type(port) is not int or not (1 <= port <= 65535)
        or not isinstance(protocol, str) or protocol not in PROXY_PROTOCOLS
        or type(credentials) is not bool
    ):
        raise ValueError("本地代理地址、端口、协议或凭据选项无效。")
    try:
        host = str(ip_address(host.strip("[]")))
    except ValueError:
        host = host.rstrip(".").lower()
        label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        if not all(re.fullmatch(label, part) for part in host.split(".")):
            raise ValueError("代理主机请填写规范裸 IP 或域名。") from None
    if "%" in host:
        raise ValueError("代理地址不能包含 IPv6 范围标记。")
    return ProxySettings(host, port, protocol, credentials)


@dataclass(frozen=True)
class Settings:
    """一个采集进程使用的本地配置。浏览器列表只传入已明确授权的标识。"""

    cloud_url: str
    worker_id: str
    poll_seconds: int
    windows_notifications: bool
    browser_profiles: dict[str, str]
    adspower_url: str
    adspower_profiles: frozenset[str]
    proxy_profiles: dict[int, ProxySettings]
    browser_proxy_bindings: dict[str, int] = field(default_factory=dict)


def load_settings(path: Path) -> Settings:
    """读取指定 JSON，解析采集端地址、本机授权清单和周期。返回只读设置对象。"""
    with path.open(encoding="utf-8-sig") as source:
        obj = json.load(source)
    if not isinstance(obj, dict):
        raise ValueError("采集端配置必须是一个 JSON 对象。")
    worker_id = obj.get("worker_id", "windows-workstation")
    profiles = obj.get("browser_profiles", {})
    ads = obj.get("adspower_profiles", [])
    proxies = obj.get("proxy_profiles", {})
    bindings = obj.get("browser_proxy_bindings", {})
    seconds = obj.get("poll_seconds", 15)
    notifications = obj.get("windows_notifications", True)
    if (
        not isinstance(worker_id, str) or not PROFILE_ID.fullmatch(worker_id)
        or type(seconds) is not int or not 5 <= seconds <= 300
        or type(notifications) is not bool
        or not isinstance(profiles, dict)
        or not isinstance(ads, list)
        or not isinstance(proxies, dict)
        or not isinstance(bindings, dict)
    ):
        raise ValueError("采集端的标识、周期或配置清单格式无效。")
    for profile_id, kind in profiles.items():
        if not PROFILE_ID.fullmatch(profile_id) or not isinstance(kind, str) or kind not in BROWSER_KINDS:
            raise ValueError("Chrome 或 Edge 配置 ID 或浏览器类型无效。")
    if len({key.casefold() for key in profiles}) != len(profiles):
        raise ValueError("Windows 浏览器配置 ID 必须唯一，比较时忽略大小写。")
    if any(not isinstance(value, str) or not PROFILE_ID.fullmatch(value) for value in ads):
        raise ValueError("AdsPower 配置 ID 无效。")

    proxy_profiles = {}
    for key, row in proxies.items():
        if not key.isascii() or not key.isdecimal() or not 0 < int(key) < 2**63 or not isinstance(row, dict):
            raise ValueError("代理配置键必须是后台代理数字 ID。")
        if int(key) in proxy_profiles:
            raise ValueError("本机代理 ID 重复。")
        proxy_profiles[int(key)] = proxy_settings(row)

    if any(
        profile_id not in profiles or type(proxy_id) is not int or proxy_id not in proxy_profiles
        for profile_id, proxy_id in bindings.items()
    ):
        raise ValueError("本机浏览器代理绑定必须指向已批准的浏览器 ID 和代理 ID。")

    return Settings(
        cloud_url=validate_endpoint(os.environ.get("GM_CLOUD_URL") or obj.get("cloud_url", "")),
        worker_id=worker_id,
        poll_seconds=seconds,
        windows_notifications=notifications,
        browser_profiles=profiles,
        adspower_url=validate_endpoint(obj.get("adspower_url", "http://127.0.0.1:50325"), adspower=True),
        adspower_profiles=frozenset(ads),
        proxy_profiles=proxy_profiles,
        browser_proxy_bindings=bindings,
    )


def profile_root(root: Path | None = None) -> Path:
    """返回专用浏览器目录根；GM_PROFILE_ROOT 可以把它指到项目数据目录之外。

    传入 root 时以它为项目根，方便调用方保持自己模块里的可替换引用。
    """
    override = _environment_path("GM_PROFILE_ROOT")
    if override is not None:
        return override
    return (PROJECT_ROOT if root is None else root) / ".local" / "profiles"


def profile_directory(kind: str, profile_id: str, *, create: bool = False) -> Path:
    """解析固定项目数据目录下的专用配置，拒绝符号链接和目录联接的路径重定向。"""
    if kind not in BROWSER_KINDS or not PROFILE_ID.fullmatch(profile_id):
        raise CollectorError("browser_unavailable", "浏览器类型或配置 ID 无效。")
    # 使用工作区直属路径，避免误接入默认浏览器配置或跟随恶意目录联接。
    # 根目录允许由部署环境指定，先规范化根再逐段校验配置目录本身。
    base = profile_root().resolve() / kind
    path = base / profile_id
    if path.resolve() != path:
        raise CollectorError("browser_unavailable", "专用浏览器目录包含路径重定向。")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    elif not path.is_dir() or not (path / "Local State").is_file():
        raise CollectorError("browser_unavailable", "请先打开已绑定的专用浏览器配置并手动登录。")
    return path
