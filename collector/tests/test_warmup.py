"""自动保活养号采集端：浏览行为、结果上报和任务领取顺序。"""

from __future__ import annotations

from contextlib import contextmanager  # 标准库。伪造专用浏览器会话。
from threading import Event  # 标准库。模拟桌面客户端的停止信号。
from types import SimpleNamespace  # 标准库。提供只含 page 与 bridge 的会话对象。
from unittest import TestCase  # 标准库。独立测试入口。
from unittest.mock import patch  # 标准库。隔离真实浏览器、网络和等待时间。

from gm_collector.settings import CollectorError, ProxySettings, Settings  # 项目模块。采集端配置与预定义诊断。
from gm_collector.warmup import perform  # 项目模块。被测的养号流程。
from gm_collector.worker import process_warmup, run_worker  # 项目模块。任务领取与心跳上报。

WATCH_LINK = "/watch?v=dQw4w9WgXcQ"


class FakeElement:
    """只实现养号流程用到的页面元素接口。"""

    def __init__(self, href: str | None = None) -> None:
        self.href = href
        self.pressed = "false"
        self.clicked = 0

    def get_attribute(self, name: str, timeout: int | None = None) -> str | None:
        """返回链接地址或点赞按钮的按下状态。"""
        return self.href if name == "href" else self.pressed

    def is_visible(self) -> bool:
        """测试元素始终可见。"""
        return True

    def count(self) -> int:
        """单个元素计数为一，与 Playwright 的 locator 行为一致。"""
        return 1

    def click(self, timeout: int | None = None) -> None:
        """点赞后按钮变为已赞状态。"""
        self.clicked += 1
        self.pressed = "true"

    def bounding_box(self) -> dict:
        """给出固定位置，供拟人化鼠标移动使用。"""
        return {"x": 10.0, "y": 20.0, "width": 120.0, "height": 32.0}

    def type(self, text: str, delay: int | None = None, timeout: int | None = None) -> None:
        """记录逐字输入。"""


class FakeLocator:
    """按选择器返回预设元素，first 与 all 保持与 Playwright 一致。"""

    def __init__(self, elements: list[FakeElement]) -> None:
        self.elements = elements

    @property
    def first(self) -> FakeElement:
        """返回第一个元素，缺失时返回空元素。"""
        return self.elements[0] if self.elements else FakeElement()

    def all(self) -> list[FakeElement]:
        """返回全部元素。"""
        return list(self.elements)

    def count(self) -> int:
        """返回元素数量。"""
        return len(self.elements)

    def inner_text(self, timeout: int | None = None) -> str:
        """页面正文为空，人机校验检测按无命中处理。"""
        return ""


class FakeMouse:
    """记录滚动和移动，避免真实窗口。"""

    def move(self, *args, **kwargs) -> None:
        """忽略鼠标移动。"""

    def wheel(self, *args, **kwargs) -> None:
        """忽略滚轮。"""


class FakeContext:
    """记录语言对齐注入的脚本与请求头。"""

    def __init__(self) -> None:
        self.scripts: list[str] = []
        self.headers: dict = {}

    def add_init_script(self, script: str) -> None:
        """记录注入脚本。"""
        self.scripts.append(script)

    def set_extra_http_headers(self, headers: dict) -> None:
        """记录附加请求头。"""
        self.headers.update(headers)


class FakePage:
    """只实现养号流程访问的页面方法。"""
    def __init__(self, *, like_button: bool = True) -> None:
        self.like = FakeElement()
        self.like_buttons = [self.like] if like_button else []
        self.mouse = FakeMouse()
        self.urls: list[str] = []
        self.url = "https://www.youtube.com/"
        self.context = FakeContext()

    def goto(self, url: str, **kwargs):
        """记录访问过的地址。"""
        self.urls.append(url)
        return None

    def locator(self, selector: str) -> FakeLocator:
        """按选择器给出视频链接、播放器或点赞按钮。"""
        if selector == "a#video-title-link[href*='/watch']":
            return FakeLocator([FakeElement(WATCH_LINK)])
        if selector.startswith("ytd-rich-item-renderer") or selector.startswith("a#video-title"):
            return FakeLocator([FakeElement(WATCH_LINK)])
        if selector == "video":
            return FakeLocator([FakeElement()])
        if selector.startswith("#segmented-like-button") or selector.startswith("like-button-view-model"):
            return FakeLocator(self.like_buttons)
        return FakeLocator([])

    def get_by_role(self, role: str, **kwargs) -> FakeLocator:
        """没有同意弹窗。"""
        return FakeLocator([])

    def evaluate(self, script: str, *args):
        """播放器始终在播放且已有进度。"""
        return 42.0


def settings() -> Settings:
    """构造不需要真实网络的采集端配置。"""
    return Settings(
        cloud_url="https://example.test", worker_id="warmup-pc", poll_seconds=5, windows_notifications=False,
        browser_profiles={"Profile 1": "chrome"}, adspower_url="http://127.0.0.1:50325",
        adspower_profiles=frozenset(), proxy_profiles={},
    )


def job(**plan) -> dict:
    """构造后台下发的养号任务。"""
    return {
        "id": 7, "kind": "warmup", "account_id": 3, "environment_id": 2, "email_digest": "digest",
        "browser": {"kind": "chrome", "profile_id": "Profile 1", "options": {}},
        "proxy": None, "lease_token": "lease-token-placeholder-000000000000",
        "plan": {"watch_minutes": [8, 20], "videos": [1, 3], "like_chance": 1.0, "search_chance": 0.0,
                 "google_chance": 0.0, **plan},
    }


@contextmanager
def fake_browser(page: FakePage):
    """伪造 open_check_page 交出的会话。"""
    yield SimpleNamespace(page=page, bridge=None)


class WarmupFlowTests(TestCase):
    """验证养号流程的成功、点赞与身份不符中断。"""

    def run_perform(self, page: FakePage, *, network=None, verify_error=None, binding=None, **plan) -> dict:
        """在隔离浏览器和固定观看时长下执行一次养号。"""
        network = network or {"http_ok": True, "exit_ip": "203.0.113.9", "exit_country": "JP", "reason": None}
        patches = [
            patch("gm_collector.warmup.open_check_page", side_effect=lambda *a, **k: fake_browser(page)),
            patch("gm_collector.warmup.resolve_browser_proxy", return_value=binding),
            patch("gm_collector.warmup.check_browser_network", return_value=network),
            patch("gm_collector.warmup.visit"),
            patch("gm_collector.warmup.check_interruption"),
            patch("gm_collector.warmup.verify_account", side_effect=verify_error),
            patch("gm_collector.warmup.wait", return_value=True),
            patch("gm_collector.stealth.pause", return_value=True),
            patch("gm_collector.warmup.watch_video", side_effect=lambda page, seconds, rng, stop: seconds),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return perform(settings(), job(**plan), Event())

    def test_watch_and_like_are_reported(self):
        """播放视频后按概率点赞，结果包含观看时长和动作列表。"""
        page = FakePage()
        result = self.run_perform(page, like_chance=1.0)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["liked"])
        self.assertGreater(result["watch_seconds"], 0)
        kinds = [item["kind"] for item in result["actions"]]
        self.assertIn("youtube_home", kinds)
        self.assertIn("youtube_watch", kinds)
        self.assertIn("youtube_like", kinds)
        self.assertTrue(any("HTMLMediaElement.prototype.play" in script for script in page.context.scripts))
        self.assertTrue(any(url.startswith("https://www.youtube.com/watch") for url in page.urls))

    def test_progress_callback_receives_live_steps(self):
        """养号执行期间会通过 on_progress 回调推送实时步骤列表。"""
        page = FakePage()
        snapshots = []
        network = {"http_ok": True, "exit_ip": "203.0.113.9", "exit_country": "JP", "reason": None}
        with (
            patch("gm_collector.warmup.open_check_page", side_effect=lambda *a, **k: fake_browser(page)),
            patch("gm_collector.warmup.resolve_browser_proxy", return_value=None),
            patch("gm_collector.warmup.check_browser_network", return_value=network),
            patch("gm_collector.warmup.visit"),
            patch("gm_collector.warmup.check_interruption"),
            patch("gm_collector.warmup.verify_account"),
            patch("gm_collector.warmup.wait", return_value=True),
            patch("gm_collector.stealth.pause", return_value=True),
            patch("gm_collector.warmup.watch_video", side_effect=lambda p, seconds, rng, stop, on_tick=None: (on_tick(30) if on_tick else None) or seconds),
        ):
            perform(settings(), job(like_chance=0.0, videos=[1, 1]), Event(), on_progress=lambda a, w: snapshots.append((a, w)))
        self.assertGreaterEqual(len(snapshots), 3)
        self.assertTrue(any(any(item["kind"] == "youtube_watch" and item["seconds"] == 30 for item in actions) for actions, _ in snapshots))

    def test_unmuted_warmup_skips_mute_script_and_forwards_preview(self):
        """关闭静音开关时透传 mute_audio=False 并回传实时预览图。"""
        page = FakePage()
        fake_jpeg = b"\xff\xd8\xff\xe0" + b"frame-bytes"
        page.screenshot = lambda **kwargs: fake_jpeg
        seen_open_kwargs = []
        seen_previews = []

        @contextmanager
        def capture_browser(*args, **kwargs):
            seen_open_kwargs.append(kwargs)
            yield SimpleNamespace(page=page, bridge=None)

        network = {"http_ok": True, "exit_ip": "203.0.113.9", "exit_country": "JP", "reason": None}
        with (
            patch("gm_collector.warmup.open_check_page", side_effect=capture_browser),
            patch("gm_collector.warmup.resolve_browser_proxy", return_value=None),
            patch("gm_collector.warmup.check_browser_network", return_value=network),
            patch("gm_collector.warmup.visit"),
            patch("gm_collector.warmup.check_interruption"),
            patch("gm_collector.warmup.verify_account"),
            patch("gm_collector.warmup.wait", return_value=True),
            patch("gm_collector.stealth.pause", return_value=True),
            patch("gm_collector.warmup.watch_video", side_effect=lambda p, seconds, rng, stop, on_tick=None, mute_audio=True: seconds),
        ):
            result = perform(
                settings(), job(like_chance=0.0, videos=[1, 1], mute_audio=False), Event(),
                on_progress=lambda a, w, p=None: seen_previews.append(p),
            )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(seen_open_kwargs[0].get("mute_audio"), False)
        self.assertFalse(any("HTMLMediaElement.prototype.play" in script for script in page.context.scripts))
        self.assertTrue(any(isinstance(item, str) and len(item) > 10 for item in seen_previews))

    def test_no_like_when_probability_is_zero(self):
        """点赞概率为零时不会点击点赞按钮。"""
        page = FakePage()
        result = self.run_perform(page, like_chance=0.0)
        self.assertFalse(result["liked"])
        self.assertEqual(page.like.clicked, 0)

    def test_identity_mismatch_stops_before_browsing(self):
        """账号身份不符时立即失败，不产生 YouTube 行为。"""
        page = FakePage()
        result = self.run_perform(page, verify_error=CollectorError("account_mismatch", "模拟身份不符"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason_code"], "account_mismatch")
        self.assertFalse(any("youtube" in url for url in page.urls))

    def test_unverified_exit_blocks_google(self):
        """已绑定代理但出口未验证时直接失败，不打开任何 Google 页面。"""
        page = FakePage()
        result = self.run_perform(
            page, binding=(1, ProxySettings("203.0.113.9", 8080, "http", False)),
            network={"http_ok": False, "exit_ip": None, "exit_country": None, "reason": "无出口"},
        )
        self.assertEqual(result["reason_code"], "browser_network_unverified")
        self.assertEqual(page.urls, [])


class FakeCloud:
    """按顺序返回预设响应，并记录请求路径。"""

    def __init__(self, responses: list[dict]) -> None:
        self.responses = list(responses)
        self.routes: list[str] = []
        self.posts: list[tuple[str, dict]] = []

    def post(self, route: str, data: dict) -> dict:
        """返回下一条预设响应。"""
        self.routes.append(route)
        self.posts.append((route, data))
        return self.responses.pop(0) if self.responses else {"job": None}


class WorkerLoopTests(TestCase):
    """核验队列为空时继续领取养号任务。"""

    def test_worker_claims_warmup_after_empty_check_queue(self):
        """先查核验队列，空队列时再查养号队列。"""
        cloud = FakeCloud([{"job": None}, {"job": job()}])
        with patch("gm_collector.worker.process_warmup") as warmup_job:
            run_worker(cloud, settings(), once=True, stopped=Event())
        self.assertEqual(cloud.routes, ["/api/collector/claim", "/api/collector/warmup/claim"])
        warmup_job.assert_called_once()
        self.assertEqual(warmup_job.call_args.args[2]["id"], 7)

    def test_process_warmup_posts_live_heartbeat_and_preview(self):
        """process_warmup 执行期间会把实时步骤、观看秒数与预览图送到心跳接口。"""
        cloud = FakeCloud([{}, {}])

        def fake_perform(_settings, _job, _stopped, on_progress=None):
            self.assertIsNotNone(on_progress)
            on_progress([{"kind": "youtube_watch", "detail": "第 1 个视频", "seconds": 12}], 12, "ZmFrZWpwZWc=")
            return {"lease_token": _job["lease_token"], "status": "completed", "watch_seconds": 60, "actions": []}

        with patch("gm_collector.worker.perform_warmup", side_effect=fake_perform):
            process_warmup(cloud, settings(), job(), Event())

        heartbeats = [data for route, data in cloud.posts if route == "/api/collector/warmup/7/heartbeat"]
        self.assertEqual(len(heartbeats), 1)
        self.assertEqual(heartbeats[0]["watch_seconds"], 12)
        self.assertEqual(heartbeats[0]["preview_jpeg_b64"], "ZmFrZWpwZWc=")
        self.assertEqual(heartbeats[0]["actions"][0]["kind"], "youtube_watch")
        self.assertIn("/api/collector/warmup/7/complete", cloud.routes)

    def test_process_warmup_stops_immediately_when_heartbeat_returns_409(self):
        """后台取消任务返回 HTTP 409 时，report_progress 立即置位中断信号，停止养号浏览。"""
        from gm_collector.worker import WorkerError

        class CancelCloud:
            def __init__(self):
                self.completed_called = False

            def post(self, route: str, _data: dict) -> dict:
                if route.endswith("/heartbeat"):
                    raise WorkerError(409, "cancelled")
                if route.endswith("/complete"):
                    self.completed_called = True
                return {}

        cloud = CancelCloud()
        seen_stopped = []

        def fake_perform(_settings, _job, stop, on_progress=None):
            self.assertFalse(stop.is_set())
            on_progress([{"kind": "youtube_watch", "detail": "第 1 个视频", "seconds": 3}], 3, None)
            seen_stopped.append(stop.is_set())
            return {"lease_token": _job["lease_token"], "status": "completed", "watch_seconds": 3, "actions": []}

        with patch("gm_collector.worker.perform_warmup", side_effect=fake_perform):
            process_warmup(cloud, settings(), job(), Event())

        self.assertEqual(seen_stopped, [True])
        self.assertFalse(cloud.completed_called)
