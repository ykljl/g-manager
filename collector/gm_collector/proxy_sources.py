"""把代理平台 API 响应转换为已校验的出站节点，仅在桌面端调用。"""

import json  # 标准库。解析代理平台返回的 JSON 数据。
from time import monotonic  # 标准库。限制流式读取的总等待时间。
from urllib.parse import unquote, urlsplit  # 标准库。拆开代理端点和 URL 编码的凭据。

import httpx  # 第三方。使用 Windows 客户端发起 HTTPS 请求。

from .settings import proxy_settings

PROXY_PROTOCOLS = {"http", "https", "socks5", "socks5h"}
MAX_RESPONSE = 128 * 1024


def read_https(url: str, limit: int) -> bytes:
    """从已获用户确认的 HTTPS 地址下载有限字节，不跟随跳转。"""
    deadline = monotonic() + 18
    with httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as client:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > limit or monotonic() > deadline:
                    raise ValueError("远程响应超出大小或时间限制")
    return bytes(data)


def _rows(value, depth=0):
    """识别常见 JSON 包装及文本行，限制嵌套深度及条目数。"""
    if depth >= 5:
        return
    if isinstance(value, str):
        yield from value.splitlines()[:100]
    elif isinstance(value, list):
        for row in value[:100]:
            yield from _rows(row, depth + 1)
    elif isinstance(value, dict):
        if ("host" in value or "ip" in value or "server" in value) and "port" in value:
            yield value
        else:
            for key in ("data", "list", "proxies", "result", "rows", "proxy_list", "proxy"):
                if key in value:
                    yield from _rows(value[key], depth + 1)


def _node(row, protocol, label):
    """验证端点并返回统一节点。用户名和密码始终留在本机。"""
    if isinstance(row, str):
        row = row.strip()
        parts = urlsplit(row if "://" in row else f"{protocol}://{row}")
        if parts.path or parts.query or parts.fragment:
            raise ValueError("代理端点不能带路径")
        host, port = parts.hostname, parts.port
        scheme = parts.scheme
        user, password = unquote(parts.username or ""), unquote(parts.password or "")
    else:
        host = row.get("host") or row.get("ip") or row.get("server")
        port = row["port"]
        if isinstance(port, str) and port.isascii() and port.isdecimal() and len(port) <= 5:
            port = int(port)
        scheme = str(row.get("protocol") or protocol).lower()
        user, password = row.get("username") or row.get("user") or "", row.get("password") or row.get("pass") or ""
    endpoint = proxy_settings({"host": host, "port": port, "protocol": scheme})
    if any(not isinstance(part, str) or len(part) > 512 or any(ord(char) < 32 for char in part)
           for part in (user, password)) or (password and not user):
        raise ValueError("代理凭据格式无效")
    node = {"name": f"{label} · {endpoint.host}:{endpoint.port}"[:80],
            "server": endpoint.host, "port": endpoint.port,
            "type": "http" if scheme in {"http", "https"} else "socks5",
            "_provider": f"{label} · {scheme.upper()}", "_protocol": scheme}
    if scheme == "https":
        node["tls"] = True
    if user:
        node.update(username=user, password=password)
    return node


def parse_api_response(payload: bytes, protocol: str, label: str) -> list[dict]:
    """接受纯文本 IP:端口、代理 URL 或包含主机端口的 JSON。错误行不会上传。"""
    if protocol not in PROXY_PROTOCOLS or len(payload) > MAX_RESPONSE:
        raise ValueError("所选代理协议或响应大小无效")
    try:
        data = payload.decode("utf-8-sig")
        value = json.loads(data) if data.lstrip().startswith(("{", "[", '"')) else data
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("无法读取代理提取响应") from None
    nodes = []
    for row in _rows(value):
        try:
            nodes.append(_node(row, protocol, label))
        except (ValueError, TypeError):
            continue
        if len(nodes) >= 100:
            break
    if not nodes:
        raise ValueError("未找到可用端点。请选择返回 IP:端口、代理 URL 或主机与端口 JSON 的链接")
    return nodes
