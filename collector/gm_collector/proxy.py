"""仅在用户本机明确批准的代理上做网络健康检测，凭据留在本机私有存储。"""

from __future__ import annotations

from contextlib import suppress  # 标准库。清理临时文件时不掩盖原始写入错误。
from getpass import getpass  # 标准库。秘密输入不回显。
from hashlib import sha256  # 标准库。为固定代理端点生成凭据作用域。
from ipaddress import ip_address  # 标准库。正确区分 IPv4、IPv6 和其他网站返回值。
from pathlib import Path  # 标准库。定位非 Windows 上的私有凭据文件。
import json  # 标准库。在一条凭据里保存用户名和密码。
import os  # 标准库。读取凭据文件路径覆盖并收紧文件权限。
import re  # 标准库。严格解析 Cloudflare 返回的国家地区代码。
import socket  # 标准库。分开验证代理域名解析和 TCP 握手。
import sys  # 标准库。按平台选择凭据后端。
import tempfile  # 标准库。先写临时文件再原子替换凭据文件。

import httpx  # 第三方 httpx。通过所选代理建立正常 TLS 连接，并支持 SOCKS。
from playwright.sync_api import Error as PlaywrightError, Page  # 第三方 Playwright。让真实浏览器请求出口诊断页。
from socksio.exceptions import ProtocolError as SocksProtocolError  # httpx 的 SOCKS 依赖。识别代理握手被截断或格式异常。

from .parsing import utc_now
from .settings import CollectorError, ProxySettings, RUNTIME_DIR, Settings

TRACE_URL = "https://www.cloudflare.com/cdn-cgi/trace"
VAULT_SERVICE = "g-manager.proxy"
CREDENTIAL_FILE_ENV = "GM_CREDENTIAL_FILE"
# Windows 凭据管理器后端在首次使用时导入，非 Windows 上保持 None。
WinVaultKeyring = None


def using_windows_vault() -> bool:
    """Windows 继续使用系统凭据管理器，其他平台使用 0600 私有文件。"""
    return sys.platform == "win32"


def _windows_keyring():
    """惰性导入 Windows 凭据管理器后端；调用方可以在测试里直接替换模块属性。"""
    global WinVaultKeyring
    if WinVaultKeyring is None:
        from keyring.backends.Windows import WinVaultKeyring as backend
        WinVaultKeyring = backend
    return WinVaultKeyring


def credential_file() -> Path:
    """返回非 Windows 上的私有凭据文件位置。"""
    override = os.environ.get(CREDENTIAL_FILE_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return RUNTIME_DIR / "credentials.json"


def _restrict(path: Path, mode: int) -> None:
    """POSIX 上收紧权限；Windows 的访问控制由父目录继承，chmod 不改变 ACL。"""
    if os.name == "posix":
        os.chmod(path, mode)


def _read_file_credentials() -> dict:
    """读取私有凭据文件；文件不存在或内容无效时返回空映射。"""
    path = credential_file()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError:
        raise CollectorError("proxy_credentials_missing", "本机未读取到代理凭据，请使用采集端写入凭据。") from None
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_file_credentials(data: dict) -> None:
    """以 0600 原子写入私有凭据文件，父目录使用 0700。"""
    path = credential_file()
    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True)
    _restrict(directory, 0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".credentials-", suffix=".tmp", dir=str(directory))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        _restrict(Path(temporary), 0o600)
        os.replace(temporary, path)
    except OSError:
        with suppress(OSError):
            os.unlink(temporary)
        raise


def credential_identity(proxy_id: int, configuration: ProxySettings) -> str:
    """代理 ID 和地址、端口、协议共同标识凭据，防止改变地址后重用旧代理密码。"""
    address = f"{configuration.protocol}:{configuration.host}:{configuration.port}"
    return f"{proxy_id}-{sha256(address.encode('utf-8')).hexdigest()[:20]}"


def store_credential(proxy_id: int, configuration: ProxySettings) -> None:
    """通过当前平台的私有存储保存指定代理 ID 的凭据。"""
    username = input("代理用户名：").strip()
    password = getpass("代理密码（不会显示）：")
    save_credential(proxy_id, configuration, username, password)


def save_credential(proxy_id: int, configuration: ProxySettings, username: str, password: str) -> None:
    """将桌面或终端输入的秘密直接交给当前平台的私有凭据存储。"""
    if not username or not password:
        raise CollectorError("configuration_error", "代理用户名和密码均不能为空。")
    identity = credential_identity(proxy_id, configuration)
    if using_windows_vault():
        try:
            _windows_keyring()().set_password(VAULT_SERVICE, identity, json.dumps([username, password]))
        except Exception:
            raise CollectorError("configuration_error", "无法写入当前 Windows 用户的凭据管理器。") from None
        return
    try:
        data = _read_file_credentials()
        data[identity] = [username, password]
        _write_file_credentials(data)
    except (CollectorError, OSError):
        raise CollectorError("configuration_error", "无法写入本机代理凭据文件，请检查数据目录权限。") from None


def proxy_auth(proxy_id: int, configuration: ProxySettings) -> tuple[str, str] | None:
    """在需要时读取本机私有代理凭据，返回 HTTPX 使用的用户名和密码。"""
    if not configuration.credentials:
        return None
    identity = credential_identity(proxy_id, configuration)
    value = _vault_value(identity) if using_windows_vault() else _file_value(identity)
    if (
        isinstance(value, list) and len(value) == 2
        and all(isinstance(item, str) and item for item in value)
    ):
        return value[0], value[1]
    raise CollectorError("proxy_credentials_missing", "本机未读取到代理凭据，请使用采集端写入凭据。")


def _vault_value(identity: str):
    """从 Windows 凭据管理器读取一条 JSON 凭据；读取失败时返回 None。"""
    try:
        return json.loads(_windows_keyring()().get_password(VAULT_SERVICE, identity) or "null")
    except Exception:
        return None


def _file_value(identity: str):
    """从私有凭据文件读取一条凭据；文件缺失或内容无效时返回 None。"""
    return _read_file_credentials().get(identity)


def parse_trace(body: str) -> tuple[str | None, str | None]:
    """返回 Cloudflare HTTPS 诊断页中的公网出口 IP 和国家地区代码。"""
    fields = dict(line.partition("=")[::2] for line in body.splitlines() if "=" in line)
    try:
        address = ip_address(fields.get("ip", ""))
        result_ip = str(address) if address.is_global and not address.is_multicast else None
    except ValueError:
        result_ip = None
    country = fields.get("loc", "").strip().upper()
    valid_country = re.fullmatch(r"[A-Z]{2}", country) and country not in {"XX", "ZZ", "T1"}
    return result_ip, country if result_ip and valid_country else None


def check_browser_network(page: Page) -> dict:
    """用当前浏览器标签访问固定诊断页，保留实际出口和测量时刻。"""
    result = {"http_ok": None, "exit_ip": None, "exit_country": None, "checked_at": utc_now(), "reason": None}
    try:
        reply = page.goto(TRACE_URL, wait_until="domcontentloaded", timeout=15000)
        if reply is None or reply.status != 200 or page.url != TRACE_URL:
            result["reason"] = "浏览器出口诊断没有返回有效的 HTTPS 页面。"
            return result
        # 从浏览器渲染的数据读取 IP 和地区，不上传诊断页上的其他字段。
        body = page.locator("body").inner_text(timeout=2500)
        address, country = parse_trace(body) if len(body) <= 4096 else (None, None)
        result.update(http_ok=True, exit_ip=address, exit_country=country)
        if not address or not country:
            result["reason"] = "诊断页暂未提供完整的浏览器出口 IP 和地区。"
    except PlaywrightError:
        result.update(http_ok=False, reason="当前浏览器无法访问出口诊断服务。")
    return result


def approved_endpoint(settings: Settings, requested: dict | None) -> ProxySettings | None:
    """云端提供的 ID、主机、端口和协议必须匹配本机批准的固定地址。"""
    if not requested or type(requested.get("id")) is not int:
        return None
    configuration = settings.proxy_profiles.get(requested["id"])
    host = requested.get("host")
    if not configuration or not isinstance(host, str):
        return None
    if (host.strip("[]").casefold(), requested.get("port"), requested.get("protocol")) != (
        configuration.host, configuration.port, configuration.protocol,
    ):
        return None
    return configuration


def resolve_browser_proxy(settings: Settings, browser: dict, requested: dict | None) -> tuple[int, ProxySettings] | None:
    """两端必须指向同一条本机批准的代理，任一侧漏配都停止浏览器检测。"""
    binding = settings.browser_proxy_bindings.get(browser.get("profile_id"))
    if requested is None and binding is None:
        return None
    approved = approved_endpoint(settings, requested)
    if (
        not approved or binding is None or requested["id"] != binding
        or browser.get("kind") not in {"chrome", "edge"}
    ):
        raise CollectorError("proxy_binding_mismatch", "台账代理与该 Windows 浏览器配置的本机授权不一致，请同步绑定后重试。")
    return binding, approved


def has_tcp_connection(addresses: list[tuple]) -> bool:
    """在少量已解析地址中尝试 TCP 握手。每个地址有两秒超时。"""
    for family, socket_type, protocol, _, address in addresses[:4]:
        try:
            with socket.socket(family, socket_type, protocol) as client:
                client.settimeout(2)
                client.connect(address)
                return True
        except OSError:
            continue
    return False


def check_proxy(settings: Settings, requested: dict | None) -> dict | None:
    """检测已绑定且在 Windows 清单中批准的代理。没有本地授权时不给网络发请求。"""
    if not requested:
        return None
    proxy_id = requested.get("id")
    configuration = approved_endpoint(settings, requested)
    if not configuration:
        result = _network_result()
        result["reason"] = "后台代理地址未在本机清单中批准或与本机配置不同。"
        return result
    try:
        auth = proxy_auth(proxy_id, configuration)
    except CollectorError as error:
        result = _network_result()
        result["reason"] = error.message
        return result
    return probe_proxy(configuration, auth)


def proxy_block_message(settings: Settings, proxy: dict | None) -> str | None:
    """代理试连不通时返回给用户确认的提示；代理正常或未绑定代理时返回 None。

    打开浏览器本身不会失败，但代理不通时网页一定打不开。先试连一次，
    把原因说清楚，让用户自己决定先去修代理还是照样打开。
    """
    if not isinstance(proxy, dict) or not proxy:
        return None
    try:
        result = check_proxy(settings, proxy)
    except CollectorError as error:
        result = {"http_ok": False, "reason": error.message}
    if not result or result.get("http_ok") is True:
        return None
    name = proxy.get("name") or "绑定的代理"
    endpoint = f'{proxy.get("protocol")} · {proxy.get("host")}:{proxy.get("port")}'
    reason = (result.get("reason") or "连接测试失败").strip()
    return (
        f"环境代理「{name}」（{endpoint}）当前不通：{reason}\n\n"
        "现在打开浏览器，网页大概率打不开，需要先修好代理。\n仍要打开这个浏览器吗？"
    )


def _network_result() -> dict:
    """统一代理试连和直连测量结果。"""
    return dict(dns_ok=None, tcp_ok=None, http_ok=None, exit_ip=None, exit_country=None,
                checked_at=utc_now(), reason=None)


def proxy_transport(configuration: ProxySettings, auth: tuple[str, str] | None) -> httpx.Proxy:
    """把已验证的主机和可选凭据交给 HTTPX，支持 IPv6 和 TLS 代理。"""
    host = f"[{configuration.host}]" if ":" in configuration.host else configuration.host
    return httpx.Proxy(f"{configuration.protocol}://{host}:{configuration.port}", auth=auth)


def probe_proxy(configuration: ProxySettings | None, auth: tuple[str, str] | None = None, *, transport=None) -> dict:
    """在本机测试实际流量。传入空配置时以系统网络直连 HTTPS 诊断页。"""
    result = _network_result()
    if configuration:
        try:
            addresses = socket.getaddrinfo(configuration.host, configuration.port, type=socket.SOCK_STREAM)
            result["dns_ok"] = bool(addresses)
        except OSError:
            result.update(dns_ok=False, reason="代理主机名解析失败。")
            return result
        result["tcp_ok"] = has_tcp_connection(addresses)
        if not result["tcp_ok"]:
            result["reason"] = "未能连接代理的 TCP 端口。"
            return result
        transport = transport or proxy_transport(configuration, auth)

    try:
        with httpx.Client(proxy=transport, follow_redirects=False, trust_env=False, timeout=8) as client:
            with client.stream("GET", TRACE_URL, headers={"Accept": "text/plain"}) as response:
                if response.status_code != 200:
                    result["http_ok"] = False if response.status_code == 407 else None
                    result["reason"] = "代理认证失败。" if response.status_code == 407 else "出口诊断源暂时无法验证。"
                    return result
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=4096):
                    body.extend(chunk)
                    if len(body) > 4096:
                        result["reason"] = "出口诊断源返回的内容格式异常。"
                        return result
        exit_ip, exit_country = parse_trace(body.decode("utf-8", errors="replace"))
        result.update(http_ok=True, exit_ip=exit_ip, exit_country=exit_country)
        if not exit_ip or not exit_country:
            result["reason"] = "代理 HTTP 请求成功，出口 IP 或地区尚未核验。"
    except httpx.ProxyError as error:
        # 只识别认证状态，底层错误可能带地址或凭据，禁止回显原文。
        detail = str(error).lower()
        auth_failed = "407" in detail or "auth" in detail or "username" in detail
        result.update(http_ok=False, reason="代理认证失败，请核对用户名和密码。" if auth_failed else "代理拒绝了传输连接。")
    except httpx.TimeoutException:
        result.update(http_ok=False, reason="连接代理或访问出口诊断服务超时。")
    except SocksProtocolError:
        result.update(http_ok=False, reason="SOCKS5 握手回复异常，请核对代理协议和连通性。")
    except httpx.HTTPError:
        result.update(http_ok=False, reason="HTTPS 出口诊断请求失败，请核对代理类型、TLS 和网络。")
    return result
