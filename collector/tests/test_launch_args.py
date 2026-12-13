"""后台启动必须静音；人工窗口仍按原参数启动。"""

from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from playwright.sync_api import Error

from gm_collector.browser import launch_profile

ARGS = ["--disable-background-mode", "--lang=ja"]


class LaunchArgsTests(TestCase):
    def test_headless_launch_is_muted(self):
        playwright = Mock()
        launch_profile(playwright, Path("profile"), "chrome", list(ARGS), {}, True, keep_extensions=False)
        called = playwright.chromium.launch_persistent_context.call_args.kwargs
        self.assertIn("--mute-audio", called["args"])
        self.assertIn("--headless=new", called["args"])
        self.assertIn("--lang=ja", called["args"])

    def test_old_headless_fallback_is_muted(self):
        playwright = Mock()
        playwright.chromium.launch_persistent_context.side_effect = [Error("模拟旧版浏览器"), Mock()]
        launch_profile(playwright, Path("profile"), "edge", list(ARGS), {}, True, keep_extensions=False)
        fallback = playwright.chromium.launch_persistent_context.call_args.kwargs
        self.assertIn("--mute-audio", fallback["args"])
        self.assertTrue(playwright.chromium.launch_persistent_context.call_args.kwargs["headless"])

    def test_visible_launch_keeps_sound(self):
        playwright = Mock()
        launch_profile(playwright, Path("profile"), "chrome", list(ARGS), {}, False, keep_extensions=False)
        called = playwright.chromium.launch_persistent_context.call_args.kwargs
        self.assertNotIn("--mute-audio", called["args"])
        self.assertFalse(called["headless"])

    def test_channel_follows_the_running_platform(self):
        """Windows 用系统安装的浏览器；非 Windows 不传 channel，使用自带 Chromium。"""
        for kind, expected in (("chrome", "chrome"), ("edge", "msedge")):
            with self.subTest(kind=kind):
                playwright = Mock()
                with patch("sys.platform", "win32"):
                    launch_profile(playwright, Path("profile"), kind, list(ARGS), {}, True, keep_extensions=False)
                self.assertEqual(playwright.chromium.launch_persistent_context.call_args.kwargs["channel"], expected)
        playwright = Mock()
        with patch("sys.platform", "linux"):
            launch_profile(playwright, Path("profile"), "chrome", list(ARGS), {}, True, keep_extensions=False)
        self.assertNotIn("channel", playwright.chromium.launch_persistent_context.call_args.kwargs)
