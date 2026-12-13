"""养号拟人化与指纹收敛：人机校验识别、语言对齐与逐字输入。"""

from __future__ import annotations

from unittest import TestCase  # 标准库。独立测试入口。
from unittest.mock import patch  # 标准库。跳过真实等待与浏览器。
from random import Random  # 标准库。固定随机种子。

from gm_collector.settings import CollectorError  # 项目模块。预定义诊断。
from gm_collector.stealth import (
    align_locale, challenge_markers, detect_challenge, ensure_human, human_type, stealth_script,
)


class FakeElement:
    """记录逐字输入内容的输入框。"""

    def __init__(self, visible: bool = True) -> None:
        self.visible = visible
        self.typed: list[str] = []

    def count(self) -> int:
        """输入框数量。"""
        return 1

    def is_visible(self) -> bool:
        """是否可见。"""
        return self.visible

    def bounding_box(self) -> dict:
        """返回固定位置，供鼠标移动使用。"""
        return {"x": 10.0, "y": 20.0, "width": 200.0, "height": 30.0}

    def click(self, timeout: int | None = None) -> None:
        """点击输入框。"""

    def type(self, text: str, delay: int | None = None, timeout: int | None = None) -> None:
        """记录逐字输入的字符。"""
        self.typed.append(text)

    def inner_text(self, timeout: int | None = None) -> str:
        """普通元素没有正文。"""
        return ""


class FakeLocator:
    """按选择器返回预设元素。"""

    def __init__(self, elements: list[FakeElement] | None = None, text: str = "") -> None:
        self.elements = elements or []
        self.text = text

    @property
    def first(self) -> FakeElement:
        """第一个元素。"""
        return self.elements[0] if self.elements else FakeElement()

    def all(self) -> list[FakeElement]:
        """全部元素。"""
        return list(self.elements)

    def count(self) -> int:
        """元素数量。"""
        return len(self.elements)

    def inner_text(self, timeout: int | None = None) -> str:
        """页面正文。"""
        return self.text


class FakeMouse:
    """忽略真实鼠标动作。"""

    def move(self, *args, **kwargs) -> None:
        """忽略移动。"""

    def wheel(self, *args, **kwargs) -> None:
        """忽略滚动。"""


class FakeContext:
    """记录注入脚本与请求头。"""

    def __init__(self) -> None:
        self.scripts: list[str] = []
        self.headers: dict = {}

    def add_init_script(self, script: str) -> None:
        """记录注入的脚本。"""
        self.scripts.append(script)

    def set_extra_http_headers(self, headers: dict) -> None:
        """记录附加请求头。"""
        self.headers.update(headers)


class FakePage:
    """按选择器返回元素的页面替身。"""

    def __init__(self, url: str = "https://www.google.com/", *, frames: bool = False, body: str = "") -> None:
        self.url = url
        self.frames = frames
        self.body = body
        self.mouse = FakeMouse()
        self.context = FakeContext()
        self.typed_box = FakeElement()

    def locator(self, selector: str) -> FakeLocator:
        """人机校验页返回可见验证框，普通页面返回正文。"""
        if selector == "body":
            return FakeLocator(text=self.body)
        if self.frames and "recaptcha" in selector:
            return FakeLocator([FakeElement()])
        if "name=\"q\"" in selector:
            return FakeLocator([self.typed_box])
        return FakeLocator([])

    def evaluate(self, script: str, *args):
        """页面脚本没有额外副作用。"""
        return None


class ChallengeDetectionTests(TestCase):
    """人机校验必须被识别出来，并让本次养号停止。"""

    def test_marker_text_covers_three_languages(self):
        """中英日三语的验证文案都能命中。"""
        self.assertTrue(challenge_markers("Our systems have detected unusual traffic"))
        self.assertTrue(challenge_markers("請確認你不是機器人"))
        self.assertTrue(challenge_markers("ロボットではありません"))
        self.assertFalse(challenge_markers("今日の天気と花粉情報"))

    def test_sorry_path_is_a_challenge(self):
        """Google 的 /sorry 页面直接判定为人机校验。"""
        page = FakePage("https://www.google.com/sorry/index?continue=x")
        self.assertEqual(detect_challenge(page), "url")

    def test_visible_captcha_frame_is_a_challenge(self):
        """可见的 reCAPTCHA 框判定为人机校验。"""
        page = FakePage("https://www.youtube.com/", frames=True)
        self.assertEqual(detect_challenge(page), 'iframe[src*="recaptcha"]')

    def test_clean_page_passes(self):
        """普通页面不误判。"""
        page = FakePage("https://www.youtube.com/", body="ホーム ショート 登録チャンネル")
        self.assertIsNone(detect_challenge(page))
        ensure_human(page)

    def test_ensure_human_raises_security_challenge(self):
        """命中时抛出后台已知的 security_challenge。"""
        page = FakePage("https://www.google.com/sorry/index")
        with self.assertRaises(CollectorError) as raised:
            ensure_human(page)
        self.assertEqual(raised.exception.code, "security_challenge")

    def test_stealth_script_hides_webdriver(self):
        """注入脚本必须去掉 navigator.webdriver 标记。"""
        self.assertIn("webdriver", stealth_script())


class LocaleAndTypingTests(TestCase):
    """语言跟随出口，输入逐字进行。"""

    def test_align_locale_follows_exit_country(self):
        """日本出口写入日文 Accept-Language 与 navigator.languages。"""
        page = FakePage()
        self.assertTrue(align_locale(page, "JP"))
        self.assertTrue(page.context.headers["Accept-Language"].startswith("ja"))
        self.assertIn("ja-JP", page.context.scripts[-1])

    def test_align_locale_ignores_unknown_country(self):
        """没有出口国家时保持浏览器原设置。"""
        page = FakePage()
        self.assertFalse(align_locale(page, None))
        self.assertEqual(page.context.headers, {})

    def test_human_type_types_every_character(self):
        """逐字输入不会一次性粘贴整个搜索词。"""
        page = FakePage()
        with patch("gm_collector.stealth.pause", return_value=True):
            self.assertTrue(human_type(page, Random(1), page.locator('input[name="q"]').first, "lo-fi music"))
        self.assertEqual(page.typed_box.typed, list("lo-fi music"))
