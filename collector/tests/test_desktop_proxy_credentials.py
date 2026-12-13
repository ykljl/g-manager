"""验证桌面代理编辑可以读取保存状态，并且测试只在本机复用密码。"""

import json  # 标准库。模拟 Windows 凭据库中序列化的代理凭据。
from threading import RLock  # 标准库。使用和真实桌面相同的动作锁。
from unittest import SkipTest, TestCase  # 标准库。基础采集环境没有 WebView 时跳过桌面测试。
from unittest.mock import Mock, patch  # 标准库。测试不读取用户真实代理、凭据或网络。

try:
    from gm_collector.desktop import Desktop, ORIGIN  # 项目模块。调用可信 WebView 的代理编辑桥接接口。
except ModuleNotFoundError as error:
    if error.name not in {"webview", "yaml"}:
        raise
    raise SkipTest("该测试需要 Windows 桌面构建依赖。") from None
from gm_collector.proxy import VAULT_SERVICE, credential_identity  # 项目模块。核对每次凭据读取的确切作用域。
from gm_collector.settings import ProxySettings, Settings  # 项目模块。构造本机批准的代理配置。

PROXY_ID = 7
ENDPOINT = {"protocol": "socks5", "host": "proxy.example.test", "port": 1080}
CONFIGURATION = ProxySettings("proxy.example.test", 1080, "socks5", True)


class DesktopProxyCredentialTests(TestCase):
    """合成凭据仓库用于验证读取范围、编辑回显以及网络测试参数。"""

    def setUp(self):
        """创建源地址可控的桌面桥，并阻止使用真实配置或 Windows 账户凭据。"""
        self.desktop = Desktop.__new__(Desktop)
        self.desktop._lock = RLock()
        self.desktop._window = Mock()
        self.desktop._window.get_current_url.return_value = f"{ORIGIN}/"
        self.desktop._cores = Mock()
        settings = Settings(ORIGIN, "fixture", 15, False, {}, "http://127.0.0.1:50325",
                            frozenset(), {PROXY_ID: CONFIGURATION})
        load = patch("gm_collector.desktop.load_settings", return_value=settings)
        self.addCleanup(load.stop)
        load.start()
        vault = patch("gm_collector.proxy.WinVaultKeyring")
        self.addCleanup(vault.stop)
        self.vault = vault.start().return_value
        self.vault.get_password.return_value = json.dumps(["fixture-user", "synthetic-proxy-secret"])

    def test_proxy_editor_receives_username_and_saved_flag_only(self):
        """重开编辑页时只返回允许的显示字段，不回传密码或占位文字。"""
        response = self.desktop.read_proxy_auth(PROXY_ID, ENDPOINT)
        self.assertEqual(response, {
            "ok": True, "data": {"username": "fixture-user", "password_saved": True},
        })
        self.vault.get_password.assert_called_once_with(VAULT_SERVICE, credential_identity(PROXY_ID, CONFIGURATION))

    def test_only_approved_proxy_id_and_endpoint_can_read_the_vault(self):
        """ID、协议、域名和端口任一发生变化，都无法读取原有凭据。"""
        cases = ((8, ENDPOINT), (PROXY_ID, {**ENDPOINT, "protocol": "http"}),
                 (PROXY_ID, {**ENDPOINT, "host": "other.example.test"}),
                 (PROXY_ID, {**ENDPOINT, "port": 1081}))
        for proxy_id, endpoint in cases:
            with self.subTest(proxy_id=proxy_id, endpoint=endpoint):
                self.assertEqual(self.desktop.read_proxy_auth(proxy_id, endpoint), {
                    "ok": True, "data": {"username": None, "password_saved": False},
                })
        self.vault.get_password.assert_not_called()

    def test_untrusted_origin_never_reads_saved_proxy_auth(self):
        """其他主机或同站其他路径不能使用编辑接口。"""
        for url in ("https://other.example.test/", f"{ORIGIN}/external"):
            self.desktop._window.get_current_url.return_value = url
            self.assertFalse(self.desktop.read_proxy_auth(PROXY_ID, ENDPOINT)["ok"])
        self.vault.get_password.assert_not_called()

    def test_navigation_before_return_cannot_expose_username(self):
        """页面在本机读操作过程中离开可信地址时，不返回任何用户名。"""
        self.desktop._window.get_current_url.side_effect = [f"{ORIGIN}/", f"{ORIGIN}/", "https://other.example.test/"]
        self.assertEqual(self.desktop.read_proxy_auth(PROXY_ID, ENDPOINT), {
            "ok": False, "message": "请回到 G Manager 工作台",
        })

    def test_missing_vault_entry_has_no_saved_state(self):
        """端点已经批准但本机凭据丢失时，编辑页提示重新录入。"""
        self.vault.get_password.return_value = None
        self.assertEqual(self.desktop.read_proxy_auth(PROXY_ID, ENDPOINT),
                         {"ok": True, "data": {"username": None, "password_saved": False}})

    @patch("gm_collector.desktop.regional_probe", return_value={"http_ok": True})
    def test_test_connection_reuses_saved_password_without_web_password(self, probe):
        """省略凭据或只带正确的已保存用户名，测试都能使用本机凭据。"""
        for draft in (ENDPOINT, {**ENDPOINT, "username": "fixture-user", "password": ""}):
            with self.subTest(draft=draft):
                self.assertEqual(self.desktop.test_proxy(draft, PROXY_ID), {"ok": True, "data": {"http_ok": True}})
                config, auth = probe.call_args.args
                self.assertEqual((config.protocol, config.host, config.port), ("socks5", "proxy.example.test", 1080))
                self.assertEqual(auth, ("fixture-user", "synthetic-proxy-secret"))

    @patch("gm_collector.desktop.regional_probe")
    def test_changed_username_or_route_requires_a_fresh_password(self, probe):
        """修改用户名或端点后，不能使用从旧配置带来的密码执行测试。"""
        for draft in ({**ENDPOINT, "username": "fixture-another"},
                      {**ENDPOINT, "port": 1081, "username": "fixture-user"}):
            with self.subTest(draft=draft):
                self.assertFalse(self.desktop.test_proxy(draft, PROXY_ID)["ok"])
        probe.assert_not_called()
