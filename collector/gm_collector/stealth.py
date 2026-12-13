"""养号时的拟人化操作与自动化指纹收敛。

这里不伪造身份，也不绕过 Google 的验证：只把自动化留下的明显标记收掉
（HeadlessChrome、navigator.webdriver、--enable-automation），把点击、输入、
滚动和停顿做得接近真人，并在出现人机校验时立即停下这次养号。
"""

from __future__ import annotations

from contextlib import suppress  # 标准库。单个页面控件缺失时继续后面的动作。
from random import Random  # 标准库。在区间内取随机时长与落点。
from threading import Event  # 标准库。采集端停止时中断等待。
from time import sleep  # 标准库。按真实毫秒输入与停顿。
from urllib.parse import urlsplit  # 标准库。识别 /sorry 与 /challenge 路径。
import re  # 标准库。匹配多语言的人机校验文案。

from playwright.sync_api import Error as PlaywrightError, Locator, Page  # 第三方 Playwright。操作专用页面。

from .exit_locale import locale_from_exit  # 项目模块。按出口国家取官方语言。
from .settings import CollectorError  # 项目模块。预定义诊断信息。

# Playwright 与 Chrome 留下的自动化标记：webdriver 属性、权限查询与通知状态不一致。
STEALTH_SCRIPT = """
(() => {
  try {
    Object.defineProperty(navigator, 'webdriver', {get: () => undefined, configurable: true});
  } catch (error) {}
  try {
    const query = navigator.permissions && navigator.permissions.query;
    if (query) {
      navigator.permissions.query = (parameters) => parameters && parameters.name === 'notifications'
        ? Promise.resolve({state: Notification.permission}) : query.call(navigator.permissions, parameters);
    }
  } catch (error) {}
})();
"""
# 站点检测到自动化时常用的页面文案，覆盖中文、繁中、日文与英文。
CHALLENGE_TEXT = re.compile(
    r"(?:unusual traffic|not a robot|verify you are human|confirm you'?re not a robot|"
    r"our systems have detected|异常流量|異常流量|不是机器人|不是機器人|確認你不是機器人|"
    r"ロボットでないこと|ロボットではありません|アクセスが集中|verify your identity|验证您的身份|確認您的身分)",
    re.IGNORECASE,
)
CHALLENGE_SELECTORS = (
    'iframe[src*="recaptcha"]',
    'iframe[src*="hcaptcha"]',
    'form[action*="/sorry/"]',
    "#captcha-form",
    "div.g-recaptcha",
    "ytd-captcha-renderer",
)
CHALLENGE_PATHS = ("/sorry", "/challenge")


def pause(seconds: float, stop: Event | None = None) -> bool:
    """按秒等待；采集端被要求停止时提前返回 False。"""
    from time import monotonic

    deadline = monotonic() + max(seconds, 0)
    while monotonic() < deadline:
        if stop is not None and stop.is_set():
            return False
        sleep(min(0.5, max(deadline - monotonic(), 0.02)))
    return True


def human_pause(page: Page, rng: Random, stop: Event | None = None, low: float = 1.2, high: float = 4.2) -> bool:
    """随机停顿，顺带做一次很小的鼠标移动，避免长时间静止。"""
    with suppress(PlaywrightError):
        page.mouse.move(rng.randint(120, 1100), rng.randint(90, 620), steps=rng.randint(4, 12))
    return pause(rng.uniform(low, high), stop)


def human_move(page: Page, rng: Random, box: dict | None = None) -> None:
    """把鼠标分几步移到目标中心，落点带几像素抖动。"""
    if not box:
        with suppress(PlaywrightError):
            page.mouse.move(rng.randint(160, 1000), rng.randint(120, 560), steps=rng.randint(5, 14))
        return
    x = box["x"] + box["width"] * rng.uniform(0.35, 0.65)
    y = box["y"] + box["height"] * rng.uniform(0.35, 0.65)
    with suppress(PlaywrightError):
        page.mouse.move(x, y, steps=rng.randint(8, 20))


def human_click(page: Page, rng: Random, target: Locator) -> bool:
    """先移动鼠标再点击目标；目标不可见时返回 False，由调用方决定后续动作。"""
    with suppress(PlaywrightError):
        if target.count() == 0 or not target.is_visible():
            return False
        human_move(page, rng, target.bounding_box())
        pause(rng.uniform(0.15, 0.6), None)
        target.click(timeout=5000)
        return True
    return False


def human_type(page: Page, rng: Random, target: Locator, text: str, stop: Event | None = None) -> bool:
    """逐字输入，字符间隔与中途停顿都随机；停止信号触发时立刻放弃。"""
    with suppress(PlaywrightError):
        if target.count() == 0 or not target.is_visible():
            return False
        human_move(page, rng, target.bounding_box())
        target.click(timeout=5000)
        pause(rng.uniform(0.2, 0.7), stop)
        for index, char in enumerate(text):
            target.type(char, delay=rng.randint(70, 190), timeout=5000)
            if index and rng.random() < 0.12 and not pause(rng.uniform(0.25, 0.9), stop):
                return False
        return True
    return False


def human_scroll(page: Page, rng: Random, stop: Event | None = None) -> None:
    """滚一小段再回一点，模拟浏览时的来回移动。"""
    with suppress(PlaywrightError):
        page.mouse.wheel(0, rng.randint(220, 720))
    pause(rng.uniform(0.6, 1.8), stop)
    if rng.random() < 0.3:
        with suppress(PlaywrightError):
            page.mouse.wheel(0, -rng.randint(80, 260))


def detect_challenge(page: Page) -> str | None:
    """识别 Google 与 YouTube 的人机校验页；命中时返回证据类别。"""
    with suppress(PlaywrightError):
        url = urlsplit(page.url)
        if any(part in url.path for part in CHALLENGE_PATHS):
            return "url"
    for selector in CHALLENGE_SELECTORS:
        with suppress(PlaywrightError):
            nodes = page.locator(selector).all()[:3]
            if any(node.is_visible() for node in nodes):
                return selector
    with suppress(PlaywrightError):
        text = page.locator("body").inner_text(timeout=1500)[:4000]
        if text and CHALLENGE_TEXT.search(text):
            return "text"
    return None


def ensure_human(page: Page) -> None:
    """出现人机校验就结束本次养号，不再继续点击或播放。"""
    marker = detect_challenge(page)
    if marker:
        raise CollectorError("security_challenge", "Google 或 YouTube 要求人机验证，本次养号已停止。")


def align_locale(page: Page, country: str | None) -> bool:
    """让网页语言跟随代理出口国家，避免语言与地区互相矛盾。"""
    options = locale_from_exit(country)
    languages = options.get("page_languages")
    if not languages:
        return False
    entries = [item for item in languages.split(",") if item]
    if not entries:
        return False
    header = ", ".join(code if index == 0 else f"{code};q={1 - index / 10:.1f}" for index, code in enumerate(entries))
    script = (
        f"Object.defineProperty(navigator, 'languages', {{get: () => {entries!r}, configurable: true}});"
        f"Object.defineProperty(navigator, 'language', {{get: () => {entries[0]!r}, configurable: true}});"
    )
    with suppress(PlaywrightError):
        page.context.set_extra_http_headers({"Accept-Language": header})
        page.context.add_init_script(script)
        return True
    return False


def stealth_script(user_agent: str | None = None) -> str:
    """返回在每次导航前注入的指纹收敛脚本。"""
    if not user_agent:
        return STEALTH_SCRIPT
    override = (
        f"try {{ Object.defineProperty(navigator, 'userAgent', "
        f"{{get: () => {user_agent!r}, configurable: true}}); }} catch (error) {{}}"
    )
    return STEALTH_SCRIPT + "\n" + override


CHROME_KEYS = (
    ("HKCU", r"Software\Google\Chrome\BLBeacon"),
    ("HKLM", r"SOFTWARE\WOW6432Node\Google\Update\Clients\{8A69D345-D564-463c-AFF1-A69D9E530F96}"),
    ("HKLM", r"SOFTWARE\Google\Update\Clients\{8A69D345-D564-463c-AFF1-A69D9E530F96}"),
)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/{version} Safari/537.36"
)


def chrome_version() -> str:
    """从注册表读取已安装 Chrome 的完整版本号，读不到时返回空字符串。"""
    try:
        import winreg  # Windows 标准库。只在需要时导入，其他平台保持可导入。
    except ImportError:
        return ""
    for hive, path in CHROME_KEYS:
        root = winreg.HKEY_CURRENT_USER if hive == "HKCU" else winreg.HKEY_LOCAL_MACHINE
        try:
            with winreg.OpenKey(root, path) as key:
                value = winreg.QueryValueEx(key, "version")[0]
        except OSError:
            continue
        version = str(value).strip()
        if re.fullmatch(r"\d+(?:\.\d+){2,3}", version):
            return version
    return ""


def desktop_user_agent(version: str) -> str:
    """用真实版本号拼出普通桌面 Chrome 的 User-Agent。"""
    return USER_AGENT.format(version=version)


def headless_user_agent(kind: str, headless: bool) -> str | None:
    """无头启动时给出替代 User-Agent；有窗口启动或非 Chrome 时返回 None。"""
    if not headless or kind != "chrome":
        return None
    version = chrome_version()
    return desktop_user_agent(version) if version else None


def challenge_markers(text: str) -> bool:
    """给测试和日志复用的文案匹配。"""
    return bool(CHALLENGE_TEXT.search(text or ""))
