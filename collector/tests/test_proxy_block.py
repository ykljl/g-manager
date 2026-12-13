"""打开浏览器前的代理试连提示：不通要拦住并让用户确认。"""

from __future__ import annotations

from unittest import TestCase  # 标准库。独立测试入口。
from unittest.mock import patch  # 标准库。隔离真实网络。

from gm_collector.proxy import proxy_block_message  # 项目模块。被测的提示生成。
from gm_collector.settings import CollectorError, ProxySettings, Settings  # 项目模块。采集端配置。

DEAD = {"id": 1, "name": "静态土耳其", "host": "193.38.46.43", "port": 49155, "protocol": "socks5"}


def settings() -> Settings:
    """构造带一个已批准代理的本机配置。"""
    return Settings(
        cloud_url="https://example.test", worker_id="warmup-pc", poll_seconds=15, windows_notifications=False,
        browser_profiles={}, adspower_url="http://127.0.0.1:50325", adspower_profiles=frozenset(),
        proxy_profiles={1: ProxySettings(host="193.38.46.43", port=49155, protocol="socks5", credentials=False)},
    )


class ProxyBlockMessageTests(TestCase):
    """代理不通时给出可确认的提示，通的时候不打扰用户。"""

    def test_unreachable_proxy_returns_confirm_message(self):
        """试连失败要带上代理名称、地址和原因。"""
        failed = {"http_ok": False, "reason": "SOCKS5 握手回复异常，请核对代理协议和连通性。"}
        with patch("gm_collector.proxy.check_proxy", return_value=failed):
            message = proxy_block_message(settings(), DEAD)
        self.assertIn("静态土耳其", message)
        self.assertIn("193.38.46.43:49155", message)
        self.assertIn("SOCKS5 握手回复异常", message)
        self.assertIn("仍要打开这个浏览器吗", message)

    def test_working_proxy_returns_none(self):
        """代理可用时不弹任何确认。"""
        with patch("gm_collector.proxy.check_proxy", return_value={"http_ok": True, "reason": None}):
            self.assertIsNone(proxy_block_message(settings(), DEAD))

    def test_no_proxy_bound_returns_none(self):
        """环境没绑代理时不做试连。"""
        with patch("gm_collector.proxy.check_proxy") as probe:
            self.assertIsNone(proxy_block_message(settings(), None))
        probe.assert_not_called()

    def test_credential_error_is_reported(self):
        """读取代理凭据失败也要给出原因，而不是静默放行。"""
        with patch("gm_collector.proxy.check_proxy", side_effect=CollectorError("proxy_credentials_missing", "Windows 凭据库未提供该代理的认证资料。")):
            message = proxy_block_message(settings(), DEAD)
        self.assertIn("Windows 凭据库未提供该代理的认证资料", message)
