"""验证代理 API 转换与本机运行锁的新增回归场景。"""

from pathlib import Path  # 标准库。定位只用于测试的浏览器目录。
from tempfile import TemporaryDirectory  # 标准库。建立并清理隔离目录。
from unittest import TestCase  # 标准库。兼容现有测试入口。
from unittest.mock import patch  # 标准库。将测试锁定位到隔离目录。

from gm_collector.browser import exclusive_profile, profile_runtime
from gm_collector.proxy_sources import parse_api_response


class ProxySourcesTests(TestCase):
    """代理源返回的内容应严格转换成已校验的本机节点。"""

    def test_extract_text_and_https_json(self):
        """普通 IP 端点可直连代理，带凭据的 HTTPS 保留 TLS 和本机密钥。"""
        rows = parse_api_response(b"192.0.2.9:8888\n", "socks5", "测试平台")
        self.assertEqual((rows[0]["server"], rows[0]["port"], rows[0]["_protocol"]), ("192.0.2.9", 8888, "socks5"))
        rows = parse_api_response(b'{"data":[{"host":"proxy.example.test","port":"8443","user":"test","pass":"fixture"}]}',
                                  "https", "测试平台")
        self.assertTrue(rows[0]["tls"])
        self.assertEqual(rows[0]["password"], "fixture")
        self.assertNotIn("fixture", rows[0]["name"])

    def test_invalid_and_empty_sources(self):
        """跳转页面、无效端口和不支持的协议都不能作为代理记录。"""
        for response in (b"<html>...", b"bad.example.test:65536", b'{"error":"invalid token"}', b"ssh://proxy.example.test:22"):
            with self.subTest(response=response), self.assertRaises(ValueError):
                parse_api_response(response, "http", "测试平台")

    def test_runtime_reads_actual_lock(self):
        """只依据指定浏览器专用目录判断本机关闭或运行状态。"""
        with TemporaryDirectory() as temporary, patch("gm_collector.browser.PROJECT_ROOT", Path(temporary)):
            directory = Path(temporary) / ".local" / "profiles" / "chrome" / "fixture"
            self.assertEqual(profile_runtime("chrome", "fixture"), "closed")
            directory.mkdir(parents=True)
            with exclusive_profile(directory):
                self.assertEqual(profile_runtime("chrome", "fixture"), "running")
                self.assertEqual(profile_runtime("edge", "fixture"), "closed")
            self.assertEqual(profile_runtime("chrome", "fixture"), "closed")
            self.assertEqual(profile_runtime("chrome", "../fixture"), "unknown")
