"""为一个 Chrome / Edge 配置建立回环代理，只转发 Google 和出口证据的 TLS 通道。"""

from __future__ import annotations

import asyncio  # 标准库。以流方式双向传输 TLS 字节，不解密浏览器内容。
from base64 import b64encode  # 标准库。将代理供应商的 Basic 认证编码为标准请求头。
from concurrent.futures import Future, TimeoutError as FutureTimeout  # 标准库。等待回环服务启动完成。
from contextlib import contextmanager, suppress  # 标准库。关闭证据通道和线程。
from dataclasses import dataclass, field  # 标准库。保存端口和本次浏览器实际使用通道的计数。
import re  # 标准库。限定 CONNECT 的主机和端口，拒绝任意目标。
import ssl  # 标准库。连接 HTTPS 上游代理时正常验证证书和主机名。
from threading import Lock, Thread  # 标准库。后台监听，并同步向采集线程提供通道计数。

from .settings import CollectorError, ProxySettings

TRACE_HOST = "www.cloudflare.com"
GOOGLE_HOST_SUFFIXES = (
    "google.com", "gstatic.com", "googleapis.com", "googleusercontent.com",
    "youtube.com", "googlevideo.com", "ytimg.com", "recaptcha.net",
)
# Google Workspace 官方网络文档列出了日本账号登录所需的区域主机。
# 这里只批准已确认的账号主机名，浏览器自行完成跳转，通道继续原样转发 TLS。
GOOGLE_REGIONAL_ACCOUNT_HOSTS = frozenset({"accounts.google.co.jp"})
CONNECTION_LIMIT = 32
HEADER_LIMIT = 16 * 1024


@dataclass
class BrowserBridge:
    """本地浏览器只能使用此回环端点；采集时另核对真实诊断请求经过了通道。"""

    port: int
    _tunnels: dict[str, int] = field(default_factory=dict, repr=False)
    _lock: Lock = field(default_factory=Lock, repr=False)

    def count(self, host: str) -> int:
        """返回已经握手成功的该主机通道数。"""
        with self._lock:
            return self._tunnels.get(host, 0)

    def note(self, host: str) -> None:
        """记录握手成功的主机，不记录网页、Cookie 或代理凭据。"""
        with self._lock:
            self._tunnels[host] = self._tunnels.get(host, 0) + 1

    def proxy_args(self) -> list[str]:
        """使用浏览器内置的固定代理，网页 HTTPS 请求经回环通道按域名转发。"""
        return [
            f"--proxy-server=http://127.0.0.1:{self.port}",
            "--proxy-bypass-list=<-loopback>",
        ]

    def browser_args(self) -> list[str]:
        """为自动核验额外限制本机 DNS 和直连 UDP。"""
        return [
            *self.proxy_args(),
            "--disable-quic",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ]


def tunnel_target(raw_header: bytes) -> str | None:
    """从 CONNECT 请求行识别官方 HTTPS 主机。与范围无关的请求不会联系上游。"""
    line = raw_header.partition(b"\r\n")[0]
    match = re.fullmatch(rb"CONNECT ([A-Za-z0-9.-]{1,253}):443 HTTP/1\.[01]", line)
    if not match:
        return None
    host = match.group(1).decode("ascii").lower()
    if (
        host == TRACE_HOST or host in GOOGLE_REGIONAL_ACCOUNT_HOSTS
        or any(host == suffix or host.endswith(f".{suffix}") for suffix in GOOGLE_HOST_SUFFIXES)
    ):
        if all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")):
            return host
    return None


async def upstream_connect(reader, writer, host: str, auth: tuple[bytes, bytes] | None) -> None:
    """通过 HTTP 或 HTTPS 代理建立标准 CONNECT 隧道。认证只发送到本机批准的上游。"""
    request = f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n".encode("ascii")
    if auth:
        request += b"Proxy-Authorization: Basic " + b64encode(auth[0] + b":" + auth[1]) + b"\r\n"
    writer.write(request + b"\r\n")
    await writer.drain()
    response = await reader.readuntil(b"\r\n\r\n")
    if not re.match(rb"HTTP/1\.[01] 200(?:[ \r])", response):
        raise OSError("upstream CONNECT failed")


async def upstream_socks(reader, writer, host: str, auth: tuple[bytes, bytes] | None) -> None:
    """支持 SOCKS5 无认证或用户名密码方式，把客户端域名交给代理解析。"""
    method = b"\x02" if auth else b"\x00"
    writer.write(b"\x05\x01" + method)
    await writer.drain()
    if await reader.readexactly(2) != b"\x05" + method:
        raise OSError("upstream SOCKS5 authentication method unsupported")
    if auth:
        name, secret = auth
        writer.write(b"\x01" + bytes([len(name)]) + name + bytes([len(secret)]) + secret)
        await writer.drain()
        if await reader.readexactly(2) != b"\x01\x00":
            raise OSError("upstream SOCKS5 authentication failed")

    # ATYP=3 使用域名而非本机 DNS 地址。0x01BB 表示 HTTPS 标准端口 443。
    target = host.encode("ascii")
    writer.write(b"\x05\x01\x00\x03" + bytes([len(target)]) + target + b"\x01\xbb")
    await writer.drain()
    reply = await reader.readexactly(4)
    if reply[:3] != b"\x05\x00\x00":
        raise OSError("upstream SOCKS5 CONNECT failed")
    if reply[3] == 3:
        address_size = (await reader.readexactly(1))[0]
    elif reply[3] in (1, 4):
        address_size = 4 if reply[3] == 1 else 16
    else:
        raise OSError("upstream SOCKS5 reply address invalid")
    await reader.readexactly(address_size + 2)


async def pipe(reader, writer) -> None:
    """在单个方向透明传输数据。已无数据的连接不会在本机无限占用线程。"""
    while chunk := await asyncio.wait_for(reader.read(32 * 1024), timeout=180):
        writer.write(chunk)
        await writer.drain()


async def close_stream(writer) -> None:
    """主动关闭本机和上游套接字，避免使用者退出后后台通道遗留。"""
    writer.close()
    with suppress(OSError, TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), timeout=1)


async def response_to(writer, value: bytes) -> None:
    """回复固定的 CONNECT 状态，不回传上游响应内容和认证信息。"""
    writer.write(b"HTTP/1.1 " + value + b"\r\nContent-Length: 0\r\n\r\n")
    await writer.drain()


async def relay(
    reader, writer, route: BrowserBridge, proxy: ProxySettings, auth: tuple[bytes, bytes] | None,
    tls_context: ssl.SSLContext | None, budget: asyncio.Semaphore,
) -> None:
    """单条本机浏览器连接，只有通过入口和上游校验后才传输加密字节。"""
    upstream = None
    established = False
    if budget.locked():
        try:
            await response_to(writer, b"503 Service Unavailable")
        finally:
            await close_stream(writer)
        return
    async with budget:
        try:
            async with asyncio.timeout(12):
                header = await reader.readuntil(b"\r\n\r\n")
                target = tunnel_target(header)
                if target is None:
                    await response_to(writer, b"403 Forbidden")
                    return
                upstream_reader, upstream = await asyncio.open_connection(
                    proxy.host, proxy.port, ssl=tls_context, limit=HEADER_LIMIT,
                )
                if proxy.protocol in {"http", "https"}:
                    await upstream_connect(upstream_reader, upstream, target, auth)
                else:
                    await upstream_socks(upstream_reader, upstream, target, auth)
                route.note(target)
                await response_to(writer, b"200 Connection Established")
                established = True
            # 任一方向关闭后结束本条隧道，取消另一侧的等待。
            sending = asyncio.create_task(pipe(reader, upstream))
            receiving = asyncio.create_task(pipe(upstream_reader, writer))
            try:
                await asyncio.wait((sending, receiving), return_when=asyncio.FIRST_COMPLETED)
            finally:
                for child in (sending, receiving):
                    child.cancel()
                await asyncio.gather(sending, receiving, return_exceptions=True)
        except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            if not established:
                with suppress(OSError):
                    await response_to(writer, b"502 Bad Gateway")
        finally:
            if upstream is not None:
                await close_stream(upstream)
            await close_stream(writer)


@contextmanager
def browser_bridge(proxy: ProxySettings, credentials: tuple[str, str] | None):
    """为一次浏览器打开创建回环监听，退出浏览器或读完结果后销毁。"""
    if proxy.protocol not in {"http", "https", "socks5", "socks5h"}:
        raise CollectorError("proxy_binding_mismatch", "本机原生浏览器暂不支持台账中的代理协议。")
    auth = tuple(value.encode("utf-8") for value in credentials) if credentials else None
    if auth and (not all(1 <= len(value) <= 255 for value in auth) or (proxy.protocol in {"http", "https"} and b":" in auth[0])):
        raise CollectorError("proxy_credentials_missing", "代理凭据格式与 HTTP Basic 或 SOCKS5 认证要求不符。")
    tls_context = ssl.create_default_context() if proxy.protocol == "https" else None
    ready = Future()

    async def serve():
        """在独立事件循环开一个只可本机访问的监听端口。"""
        stop = asyncio.Event()
        budget = asyncio.Semaphore(CONNECTION_LIMIT)
        route = BrowserBridge(0)

        async def connect(reader, writer):
            await relay(reader, writer, route, proxy, auth, tls_context, budget)

        server = await asyncio.start_server(connect, "127.0.0.1", 0, limit=HEADER_LIMIT)
        async with server:
            route.port = server.sockets[0].getsockname()[1]
            ready.set_result((route, asyncio.get_running_loop(), stop))
            await stop.wait()

    def run():
        try:
            asyncio.run(serve())
        except OSError:
            if not ready.done():
                ready.set_exception(OSError("local proxy failed"))

    thread = Thread(target=run, name="g-manager-browser-proxy", daemon=True)
    thread.start()
    try:
        route, loop, stop = ready.result(timeout=5)
    except (OSError, FutureTimeout):
        raise CollectorError("browser_network_unverified", "无法启动本机浏览器隔离代理。") from None
    try:
        yield route
    finally:
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(stop.set)
        thread.join(timeout=5)
