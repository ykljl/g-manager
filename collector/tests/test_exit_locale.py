"""验证出口解析只影响自动字段，并验证 Windows 本机认证动作的分工。"""

from unittest import TestCase  # 标准库。沿用采集端测试入口。
from unittest.mock import patch  # 标准库。用可重复的出口结果覆盖外部网络。

from gm_collector.exit_locale import _resolve_timezone, apply_exit_locale, locale_from_exit
from gm_collector.settings import proxy_settings


class ExitLocaleTests(TestCase):
    """不同国家和不同配置模式的出口设置保持独立。"""

    @patch("gm_collector.exit_locale.regional_probe")
    def test_explicit_values_and_automatic_defaults(self, probe):
        """只有明确跟随出口的字段会覆盖，公网出口暂时失败时使用系统设置。"""
        proxy = proxy_settings({"host": "proxy.example.test", "port": 1080, "protocol": "socks5"})
        auth = ("fixture", "fixture")
        options = {"timezone": "exit-ip", "interface_language": "en-US", "page_languages": "exit-ip", "camera": "block"}
        probe.return_value = {"timezone": "Europe/Istanbul", "interface_language": "tr-TR", "page_languages": "tr-TR,tr"}
        self.assertEqual(apply_exit_locale(options, proxy, auth), {
            "timezone": "Europe/Istanbul", "interface_language": "en-US", "page_languages": "tr-TR,tr", "camera": "block",
        })
        probe.assert_called_once_with(proxy, auth, lookup_timezone=True)
        probe.return_value = {}
        self.assertEqual(apply_exit_locale(options)["timezone"], "")
        probe.reset_mock()
        self.assertEqual(apply_exit_locale({"page_languages": "en-US,ja"}), {"page_languages": "en-US,ja"})
        probe.assert_not_called()

    def test_common_exit_locale_and_single_zone(self):
        """东京和土耳其使用 CLDR 数据；未知地区保留系统设置。"""
        self.assertEqual(_resolve_timezone("8.8.4.4", "JP", None), "Asia/Tokyo")
        self.assertEqual(locale_from_exit("TR"), {"interface_language": "tr-TR", "page_languages": "tr-TR,tr"})
        self.assertEqual(locale_from_exit("ZZ"), {})
        self.assertEqual(locale_from_exit("HK")["page_languages"].split(",")[0], "zh-HK")

    @patch("gm_collector.exit_locale.httpx.Client")
    def test_multizone_response_requires_same_exit(self, client):
        """多时区的定位服务需要证明两次请求出口相同。"""
        response = client.return_value.__enter__.return_value.stream.return_value.__enter__.return_value
        response.iter_bytes.return_value = [b'{"success":true,"ip":"8.8.8.8","country_code":"US","timezone":{"id":"America/Los_Angeles"}}']
        self.assertEqual(_resolve_timezone("8.8.8.8", "US", None), "America/Los_Angeles")
        self.assertEqual(_resolve_timezone("1.1.1.1", "US", None), "")
