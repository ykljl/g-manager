"""验证代理隔离、凭据作用域和检测中断。所有测试代理均位于本机。"""

from contextlib import contextmanager
from dataclasses import replace  # 标准库。为旧版浏览器测试追加独立的授权配置。
from pathlib import Path  # 标准库。构造专用配置目录与浏览器安装路径的测试替身。
from queue import Queue
import socket
from socketserver import StreamRequestHandler, ThreadingTCPServer
from threading import Thread
import unittest
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit  # 标准库。检查登录目的地和回跳地址。

from gm_collector.bridge import BrowserBridge, TRACE_HOST, browser_bridge, tunnel_target
from gm_collector.browser import BrowserSession, open_check_page, open_manual_profile
from gm_collector.cli import check_manual_binding
from gm_collector.google import TERMS_URL
from gm_collector.proxy import credential_identity, resolve_browser_proxy
from gm_collector.settings import CollectorError, ProxySettings, Settings
from gm_collector.worker import perform


def fixture_settings(proxy=None):
    """返回一个已明确允许台账代理 ID 的专用 Chrome 配置。"""
    entries = {7: proxy} if proxy else {}
    return Settings("http://127.0.0.1:8010", "fixture", 15, False, {"browser1": "chrome"},
                    "http://127.0.0.1:50325", frozenset(), entries, {"browser1": 7} if proxy else {})


@contextmanager
def fake_upstream(protocol):
    """启动简单的测试桩。它读取 CONNECT 或 SOCKS5 握手，不向外部连接。"""
    seen = Queue()

    class Handler(StreamRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def handle(self):
            if protocol == "http":
                header = bytearray()
                while not header.endswith(b"\r\n\r\n"):
                    line = self.rfile.readline()
                    if not line:
                        return
                    header.extend(line)
                seen.put(bytes(header))
                self.wfile.write(b"HTTP/1.1 200 Established\r\n\r\n")
            else:
                seen.put(self.rfile.read(3))
                self.wfile.write(b"\x05\x02")
                size = self.rfile.read(2)[1]
                name = self.rfile.read(size)
                password = self.rfile.read(self.rfile.read(1)[0])
                seen.put((name, password))
                self.wfile.write(b"\x01\x00")
                target_size = self.rfile.read(5)[4]
                seen.put(self.rfile.read(target_size + 2))
                self.wfile.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            self.wfile.write(self.rfile.read(4))

    with ThreadingTCPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield ProxySettings("127.0.0.1", server.server_address[1], protocol, True), seen
        finally:
            server.shutdown()
            thread.join(timeout=2)


def tunnel(bridge, request, *, transfer=False):
    """通过真实回环 socket 发送测试握手，仿浏览器读取回复。"""
    with socket.create_connection(("127.0.0.1", bridge.port), timeout=3) as client:
        client.sendall(request)
        with client.makefile("rb") as stream:
            header = b""
            while not header.endswith(b"\r\n\r\n"):
                incoming = stream.readline()
                if not incoming:
                    break
                header += incoming
            if transfer:
                client.sendall(b"test")
                if stream.read(4) != b"test":
                    raise AssertionError("通道数据没有双向转发")
            return header


class TunnelTests(unittest.TestCase):
    """验证入口仅接受明确的公开 HTTPS 主机，上游协议没有直连降级。"""

    def test_http_connect_and_host_restrictions(self):
        """只将允许的 HTTPS 主机发给已批准的 HTTP 代理，Basic 认证在上游添加。"""
        with fake_upstream("http") as (proxy, seen):
            with browser_bridge(proxy, ("hello", "secret")) as bridge:
                self.assertIn("http://127.0.0.1", bridge.browser_args()[0])
                self.assertIn(b"403", tunnel(bridge, b"CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n"))
                self.assertTrue(seen.empty())
                response = tunnel(bridge, b"CONNECT www.cloudflare.com:443 HTTP/1.1\r\n\r\n", transfer=True)
                self.assertIn(b"200", response)
                self.assertIn(b"Proxy-Authorization: Basic aGVsbG86c2VjcmV0", seen.get(timeout=2))
                self.assertEqual(bridge.count(TRACE_HOST), 1)

    def test_socks5_authentication_and_remote_dns(self):
        """SOCKS5 交给上游解析域名，凭据进入本机代理握手。"""
        with fake_upstream("socks5") as (proxy, seen):
            with browser_bridge(proxy, ("hello", "secret")) as bridge:
                response = tunnel(bridge, b"CONNECT policies.google.com:443 HTTP/1.1\r\n\r\n", transfer=True)
                self.assertIn(b"200", response)
                self.assertEqual(seen.get(timeout=2), b"\x05\x01\x02")
                self.assertEqual(seen.get(timeout=2), (b"hello", b"secret"))
                self.assertEqual(seen.get(timeout=2), b"policies.google.com\x01\xbb")

    def test_regional_google_sign_in_uses_existing_proxy(self):
        """日本 Google 登录跳转仅通过已绑定代理的 HTTPS 通道，通道不接触登录网址参数。"""
        with fake_upstream("http") as (proxy, seen):
            with browser_bridge(proxy, None) as bridge:
                response = tunnel(bridge, b"CONNECT accounts.google.co.jp:443 HTTP/1.1\r\n\r\n", transfer=True)
                self.assertIn(b"200", response)
                self.assertEqual(seen.get(timeout=2), b"CONNECT accounts.google.co.jp:443 HTTP/1.1\r\n"
                                                      b"Host: accounts.google.co.jp:443\r\n\r\n")
                self.assertEqual(bridge.count("accounts.google.co.jp"), 1)

    def test_authority_parser_denies_bypass(self):
        """禁止写入其他电商、私有地址、端口、上游路径或误导的相似域名。"""
        for authority in (
            b"www.google.com.evil.test:443", b"www.google.com:8080", b"127.0.0.1:443", b"www.google.com:443/foo",
            b"accounts.google.co.jp.evil.test:443", b"sub.accounts.google.co.jp:443", b"other.google.co.jp:443",
            b"accounts-google.co.jp:443", b"accounts.google.co.jp:80", b"accounts.google.co.jp/accounts/SetSID:443",
        ):
            with self.subTest(authority=authority):
                self.assertIsNone(tunnel_target(b"CONNECT " + authority + b" HTTP/1.1\r\n\r\n"))

    def test_manual_bridge_allows_general_https_and_blocks_private_hosts(self):
        """手动打开环境时允许访问任意公网网站与明文 HTTP，仍屏蔽回环和内网地址。"""
        with fake_upstream("http") as (proxy, seen):
            with browser_bridge(proxy, None) as restricted:
                self.assertIn(b"403", tunnel(restricted, b"CONNECT workbuddy.ai:443 HTTP/1.1\r\n\r\n"))
                self.assertTrue(seen.empty())
            with browser_bridge(proxy, ("hello", "secret"), allow_all_hosts=True) as bridge:
                for blocked in (b"127.0.0.1:443", b"localhost:443", b"192.168.1.1:443", b"service.local:443"):
                    self.assertIn(b"403", tunnel(bridge, b"CONNECT " + blocked + b" HTTP/1.1\r\n\r\n"))
                self.assertTrue(seen.empty())
                response = tunnel(bridge, b"CONNECT workbuddy.ai:443 HTTP/1.1\r\n\r\n", transfer=True)
                self.assertIn(b"200", response)
                sent = seen.get(timeout=2)
                self.assertIn(b"CONNECT workbuddy.ai:443 HTTP/1.1", sent)
                self.assertIn(b"Proxy-Authorization: Basic aGVsbG86c2VjcmV0", sent)
                self.assertEqual(bridge.count("workbuddy.ai"), 1)

        with fake_upstream("socks5") as (proxy, seen):
            with browser_bridge(proxy, ("hello", "secret"), allow_all_hosts=True) as bridge:
                response = tunnel(bridge, b"CONNECT example.com:8443 HTTP/1.1\r\n\r\n", transfer=True)
                self.assertIn(b"200", response)
                self.assertEqual(seen.get(timeout=2), b"\x05\x01\x02")
                self.assertEqual(seen.get(timeout=2), (b"hello", b"secret"))
                self.assertEqual(seen.get(timeout=2), b"example.com\x20\xfb")

        # 验证明文 HTTP 经 SOCKS5 重写为源站路径并带上 Connection: close。
        http_seen = Queue()

        class HttpEchoHandler(StreamRequestHandler):
            def handle(self):
                self.rfile.read(3)
                self.wfile.write(b"\x05\x00")
                size = self.rfile.read(5)[4]
                http_seen.put(self.rfile.read(size + 2))
                self.wfile.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
                req = bytearray()
                while not req.endswith(b"\r\n\r\n"):
                    req.extend(self.rfile.readline())
                http_seen.put(bytes(req))
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

        with ThreadingTCPServer(("127.0.0.1", 0), HttpEchoHandler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                proxy = ProxySettings("127.0.0.1", server.server_address[1], "socks5", True)
                with browser_bridge(proxy, None, allow_all_hosts=True) as bridge:
                    with socket.create_connection(("127.0.0.1", bridge.port), timeout=3) as client:
                        client.sendall(
                            b"GET http://workbuddy.ai/invite?code=PJ89GN6M HTTP/1.1\r\n"
                            b"Host: workbuddy.ai\r\nProxy-Connection: keep-alive\r\n\r\n"
                        )
                        reply = client.recv(1024)
                self.assertIn(b"200 OK", reply)
                self.assertEqual(http_seen.get(timeout=2), b"workbuddy.ai\x00\x50")
                origin_req = http_seen.get(timeout=2)
                self.assertTrue(origin_req.startswith(b"GET /invite?code=PJ89GN6M HTTP/1.1\r\n"))
                self.assertIn(b"Connection: close\r\n", origin_req)
                self.assertNotIn(b"Proxy-Connection", origin_req)
            finally:
                server.shutdown()
                thread.join(timeout=2)


class BindingTests(unittest.TestCase):
    """本机批准必须与云端绑定一致，浏览器必须提供经过专用通道的真实出口。"""

    def setUp(self):
        self.proxy = ProxySettings("127.0.0.1", 8080, "http", False)
        self.settings = fixture_settings(self.proxy)
        self.browser = {"kind": "chrome", "profile_id": "browser1"}
        self.request = {"id": 7, "host": "127.0.0.1", "port": 8080, "protocol": "http"}

    def test_approval_checks_profile_proxy_and_endpoint(self):
        self.assertEqual(resolve_browser_proxy(self.settings, self.browser, self.request), (7, self.proxy))
        for requested in (None, {**self.request, "host": "example.test"}, {**self.request, "id": 8}):
            with self.assertRaises(CollectorError):
                resolve_browser_proxy(self.settings, self.browser, requested)

    def test_manual_cloud_binding_preflight(self):
        """打开登录浏览器前必须核对云端环境代理。旧的或缺失的绑定不会启动浏览器。"""
        cloud = Mock()
        cloud.request.return_value = {"environment": {
            "kind": "chrome", "external_id": "browser1", "proxy": self.request,
        }}
        check_manual_binding(cloud, self.settings, "chrome", "browser1")
        cloud.request.assert_called_once_with("GET", "/api/collector/environments/chrome/browser1")
        cloud.request.return_value = {"environment": None}
        with self.assertRaises(CollectorError):
            check_manual_binding(cloud, self.settings, "chrome", "browser1")

    def test_manual_entry_points_use_native_browser_with_bound_route(self):
        """列表和登录按钮都打开原生浏览器，使用同一个专用配置锁和代理通道。"""
        directory = Path("D:/fixture/browser1")
        executable = Path("D:/fixture/chrome.exe")
        options = {"timezone": "Asia/Tokyo", "interface_language": "ja-JP", "geolocation": "block"}
        with (
            patch("gm_collector.browser.profile_directory", return_value=directory),
            patch("gm_collector.browser.installed_browser", return_value=executable),
            patch("gm_collector.browser.exclusive_profile") as lock,
            patch("gm_collector.browser.open_check_page") as automate,
            patch("gm_collector.browser.apply_preferences") as save_preferences,
            patch("gm_collector.browser.browser_bridge") as open_bridge,
            patch("gm_collector.browser.verify_manual_route") as verify_route,
            patch("gm_collector.browser.subprocess.Popen") as open_process,
        ):
            route = open_bridge.return_value.__enter__.return_value = BrowserBridge(3128)
            open_process.return_value.wait.return_value = 0
            for sign_in in (False, True):
                with self.subTest(sign_in=sign_in):
                    open_manual_profile(self.settings, "chrome", "browser1", options, google_sign_in=sign_in)
                    lock.assert_called_with(directory)
                    verify_route.assert_called_with(route)
                    save_preferences.assert_called_with(directory, {"interface_language": "ja-JP", "geolocation": "block"})
                    arguments = open_process.call_args.args[0]
                    # 用允许的命令行参数做完整比较，防止自动核验参数出现在人工窗口。
                    self.assertEqual(arguments[:-1], [
                        str(executable), f"--user-data-dir={directory}", "--disable-background-mode", "--no-first-run",
                        "--proxy-server=http://127.0.0.1:3128", "--proxy-bypass-list=<-loopback>", "--disable-extensions",
                        "--lang=ja-JP",
                    ])
                    target = urlsplit(arguments[-1])
                    self.assertEqual(target.scheme, "https")
                    if sign_in:
                        self.assertEqual((target.hostname, target.path), ("accounts.google.com", "/AccountChooser"))
                        self.assertEqual(parse_qs(target.query), {"continue": [TERMS_URL]})
                    else:
                        self.assertEqual((target.hostname, target.path), ("www.google.com", "/"))
                    self.assertFalse(open_process.call_args.kwargs["shell"])
            automate.assert_not_called()
            self.assertIn("--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", route.browser_args())

    def test_google_sign_in_uses_no_browser_when_route_is_invalid(self):
        """代理无法验证时，专用登录流程不会改用本机直连。"""
        with (
            patch("gm_collector.browser.profile_directory"),
            patch("gm_collector.browser.installed_browser"),
            patch("gm_collector.browser.exclusive_profile"),
            patch("gm_collector.browser.browser_bridge"),
            patch("gm_collector.browser.verify_manual_route", side_effect=CollectorError("browser_network_unverified", "模拟故障")),
            patch("gm_collector.browser.subprocess.Popen") as open_process,
        ):
            for sign_in in (False, True):
                with self.subTest(sign_in=sign_in), self.assertRaisesRegex(CollectorError, "模拟故障"):
                    open_manual_profile(self.settings, "chrome", "browser1", {"interface_language": "en-US"},
                                        google_sign_in=sign_in)
            open_process.assert_not_called()

    def test_missing_actual_tunnel_blocks_access_to_google(self):
        """即使诊断页有 IP，缺少本次实际通道命中也不能访问 Google 探测页面。"""
        bridge = BrowserBridge(3128)
        trace = {"http_ok": True, "exit_ip": "1.1.1.1", "exit_country": "JP", "reason": None}
        with (
            patch("gm_collector.worker.check_proxy"),
            patch("gm_collector.worker.check_browser_network", return_value=trace),
            patch("gm_collector.worker.open_check_page") as opening,
            patch("gm_collector.worker.visit") as visit,
        ):
            opening.return_value.__enter__.return_value = BrowserSession(Mock(), bridge)
            result = perform(self.settings, {"browser": self.browser, "lease_token": "fixture", "proxy": self.request})
            opening.assert_called_once_with(self.settings, self.browser, (7, self.proxy), headless=True)
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["reason_code"], "browser_network_unverified")
            visit.assert_not_called()

    def test_headless_launch_failure_does_not_retry_with_visible_browser(self):
        """后台启动失败时不启动人工窗口，也不打开 Google 页面。"""
        with (
            patch("gm_collector.worker.check_proxy"),
            patch("gm_collector.worker.open_check_page", side_effect=CollectorError("browser_unavailable", "模拟启动故障")) as opening,
            patch("gm_collector.worker.visit") as visit,
        ):
            result = perform(self.settings, {"browser": self.browser, "lease_token": "fixture", "proxy": self.request})
            opening.assert_called_once_with(self.settings, self.browser, (7, self.proxy), headless=True)
            self.assertEqual((result["status"], result["reason_code"]), ("blocked", "browser_unavailable"))
            visit.assert_not_called()

    def test_credentials_are_scoped_to_endpoint(self):
        """更换代理地址、端口或协议时不能复用以前端点的 Windows 凭据。"""
        self.assertNotEqual(credential_identity(7, self.proxy),
                            credential_identity(7, ProxySettings("127.0.0.1", 8081, "http", False)))

    def test_profile_stay_blocked_if_cloud_proxy_is_missing_locally(self):
        """云端声明绑定代理却没有本机批准时，连浏览器也不会打开。"""
        with patch("gm_collector.worker.open_check_page") as opening:
            result = perform(fixture_settings(), {"browser": self.browser, "lease_token": "fixture", "proxy": self.request})
        self.assertEqual(result["reason_code"], "proxy_binding_mismatch")
        self.assertEqual(result["status"], "blocked")
        opening.assert_not_called()


class AdsPowerBackgroundTests(unittest.TestCase):
    """用模拟的 AdsPower V2 API 验证旧配置的后台流程及窗口归属。"""

    def setUp(self):
        self.settings = replace(fixture_settings(), adspower_profiles=frozenset({"ads-fixture"}))
        self.browser = {"kind": "adspower", "profile_id": "ads-fixture"}
        self.body = {"profile_id": "ads-fixture"}

    def test_inactive_profile_starts_headless_and_stops_its_own_session(self):
        """只启动当前核验专用的后台窗口，读取结束后关闭本次会话。"""
        endpoint = "ws://127.0.0.1:9222/devtools/browser/fixture"
        with (
            patch("gm_collector.browser.sync_playwright") as playwright,
            patch("gm_collector.browser.ads_request", side_effect=[
                {"status": "Inactive"}, {"ws": {"puppeteer": endpoint}}, {},
            ]) as api,
        ):
            connect = playwright.return_value.__enter__.return_value.chromium.connect_over_cdp
            context = Mock()
            connect.return_value.contexts = [context]
            with open_check_page(self.settings, self.browser, headless=True) as session:
                self.assertIs(session.page, context.new_page.return_value)
            connect.assert_called_once_with(endpoint, timeout=15000)
            self.assertEqual([item.args[1:] for item in api.call_args_list], [
                ("GET", "/api/v2/browser-profile/active"),
                ("POST", "/api/v2/browser-profile/start"),
                ("POST", "/api/v2/browser-profile/stop"),
            ])
            self.assertEqual(api.call_args_list[1].kwargs["json"]["headless"], "1")
            self.assertEqual(api.call_args_list[2].kwargs["json"], self.body)
            session.page.close.assert_called_once_with()

    def test_active_profile_is_left_alone(self):
        """后台核验不会连接、打开标签或关闭用户正在使用的已有会话。"""
        with (
            patch("gm_collector.browser.sync_playwright") as playwright,
            patch("gm_collector.browser.ads_request", return_value={"status": "Active"}) as api,
        ):
            with self.assertRaisesRegex(CollectorError, "AdsPower 配置正在运行"):
                with open_check_page(self.settings, self.browser, headless=True):
                    self.fail("后台核验不应占用已有窗口。")
            client = api.call_args.args[0]
            self.assertEqual(api.call_args_list, [call(client, "GET", "/api/v2/browser-profile/active", params=self.body)])
            playwright.return_value.__enter__.return_value.chromium.connect_over_cdp.assert_not_called()
