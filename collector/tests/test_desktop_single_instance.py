"""验证桌面客户端在 Windows 下的单实例互斥锁行为。"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch
import uuid

sys.modules.setdefault("webview", SimpleNamespace(settings={}))
sys.modules.setdefault("yaml", SimpleNamespace())

from gm_collector.settings import CollectorError
from gm_collector.desktop import _acquire_single_instance, _release_single_instance, _wait_for_browser_window


@skipUnless(sys.platform == "win32", "单实例互斥锁仅用于 Windows 桌面版")
class DesktopSingleInstanceTests(TestCase):
    """确保同一台 Windows 上不会多开两个 G Manager 桌面实例。"""

    def test_second_acquire_fails_until_released(self):
        """互斥锁在未释放前阻止第二次获取，释放后可再次正常获取。"""
        mutex_name = f"Local\\GManagerTest_{uuid.uuid4().hex}"
        first = _acquire_single_instance(mutex_name)
        self.assertIsNotNone(first)
        try:
            second = _acquire_single_instance(mutex_name)
            self.assertIsNone(second)
        finally:
            _release_single_instance(first)

        reacquired = _acquire_single_instance(mutex_name)
        self.assertIsNotNone(reacquired)
        _release_single_instance(reacquired)

    def test_wait_for_browser_window_waits_for_new_hwnd(self):
        """新浏览器窗口句柄出现后才结束等待，而不是进程刚拉起就返回。"""
        proc = SimpleNamespace(poll=lambda: None)
        snapshots = iter([{101}, {101}, {101, 202}])
        with patch("gm_collector.desktop._visible_browser_hwnds", side_effect=lambda: next(snapshots)), patch(
            "gm_collector.desktop.time.sleep"
        ):
            _wait_for_browser_window(proc, {101}, timeout=2.0)

    def test_wait_for_browser_window_raises_if_process_exits_early(self):
        """子进程尚未弹出窗口就退出时立即抛出浏览器不可用错误。"""
        proc = SimpleNamespace(poll=lambda: 1)
        with patch("gm_collector.desktop._visible_browser_hwnds", return_value={101}):
            with self.assertRaises(CollectorError):
                _wait_for_browser_window(proc, {101}, timeout=2.0)
