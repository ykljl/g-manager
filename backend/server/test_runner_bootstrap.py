"""运行器配置生成安全测试。"""
import os
import tempfile
import unittest
from pathlib import Path

from server.runner_bootstrap import build, write


class RunnerBootstrapTests(unittest.TestCase):
    def test_defaults_to_empty_browser_registry(self):
        settings = build({}, {})
        self.assertEqual(settings["browser_profiles"], {})
        self.assertEqual(settings["proxy_profiles"], {})
        self.assertFalse(settings["windows_notifications"])

    def test_merges_only_configured_worker_entries(self):
        config = {"browser_profiles": {"abc123": "chrome"},
                  "proxy_profiles": {"7": {"host": "proxy.example", "port": 443, "protocol": "socks5", "credentials": True}},
                  "browser_proxy_bindings": {"abc123": 7}}
        settings = build(config, {"GM_CLOUD_URL": "http://127.0.0.1:8000", "GM_WORKER_ID": "runner-1"})
        self.assertEqual(settings["browser_profiles"], config["browser_profiles"])
        self.assertEqual(settings["proxy_profiles"], config["proxy_profiles"])
        self.assertEqual(settings["browser_proxy_bindings"], config["browser_proxy_bindings"])

    def test_rejects_invalid_worker_mapping(self):
        with self.assertRaises(ValueError):
            build({"browser_profiles": {"../x": "chrome"}}, {})

    def test_rejects_non_object_config(self):
        with self.assertRaises(ValueError):
            build([], {})

    def test_atomic_private_settings_write(self):
        if os.name != "posix":
            self.skipTest("POSIX permission bits only")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "settings.json"
            write({"browser_profiles": {}}, target)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertFalse(list(Path(tmp).glob(".collector-*.json")))


if __name__ == "__main__":
    unittest.main()
