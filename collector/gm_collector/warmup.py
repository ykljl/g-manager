"""自动保活养号：在专用配置里播放 YouTube 视频、偶尔点赞并做几次普通 Google 搜索。

养号只使用已经由人工登录好的浏览器配置。这里不输入密码、不改账号设置、
不提交表单，只做真实浏览器里常见的浏览行为，并回报观看时长与动作列表。
"""

from __future__ import annotations

from base64 import b64encode
from contextlib import suppress  # 标准库。单个页面控件缺失时继续后面的动作。
from random import Random  # 标准库。在配置的区间内取随机时长和概率。
from threading import Event  # 标准库。桌面客户端停止采集时中断等待。
from time import monotonic, sleep  # 标准库。按真实秒数播放视频。
from urllib.parse import quote  # 标准库。编码搜索词。
import logging  # 标准库。只输出任务编号和预定义诊断。

from playwright.sync_api import Error as PlaywrightError, Page  # 第三方 Playwright。控制专用页面。

from .browser import open_check_page  # 项目模块。打开已绑定的专用浏览器配置。
from .browser_locale import measure_locale
from .google import SEARCH_HOME, check_interruption, verify_account, visit  # 项目模块。Google 首页与身份核验。
from .proxy import check_browser_network, resolve_browser_proxy  # 项目模块。确认浏览器实际出口。
from .settings import CollectorError, Settings  # 项目模块。预定义诊断信息。
from .stealth import (  # 项目模块。拟人化操作、语言对齐与人机校验识别。
    align_locale, ensure_human, human_click, human_pause, human_scroll, human_type,
)

LOGGER = logging.getLogger("g-manager.collector.warmup")
YOUTUBE_HOME = "https://www.youtube.com/"
YOUTUBE_SEARCH = "https://www.youtube.com/results?search_query="
GOOGLE_SEARCH = "https://www.google.com/search?q="
VIDEO_LINKS = (
    "a#video-title-link[href*='/watch']",
    "ytd-rich-item-renderer a[href*='/watch']",
    "a#video-title[href*='/watch']",
    "ytd-video-renderer a#video-title[href*='/watch']",
)
LIKE_BUTTONS = (
    "#segmented-like-button button",
    "like-button-view-model button",
    "ytd-segmented-like-dislike-button-renderer button",
)
PLAY_BUTTONS = (".ytp-play-button", "button.ytp-large-play-button")
CONSENT_BUTTONS = ("Accept all", "Reject all", "接受全部", "全部接受", "同意", "接受所有")
# 只用普通中文与英文词条，避免出现账号或地区相关的敏感内容。
SEARCH_TERMS = (
    "天气预报", "今日新闻", "旅游攻略", "咖啡做法", "跑步训练计划",
    "documentary", "lo-fi music", "city walking tour", "learn python", "space documentary",
)
MAX_ACTION_SECONDS = 7200
MUTE_MEDIA_SCRIPT = """(() => {
  const silence = (el) => {
    if (!el) return;
    try { el.muted = true; el.volume = 0; } catch (_) {}
  };
  const origPlay = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function (...args) {
    silence(this);
    return origPlay.apply(this, args);
  };
  document.addEventListener('play', (e) => silence(e.target), true);
  document.addEventListener('loadedmetadata', (e) => silence(e.target), true);
})();"""


def mute_media(page: Page) -> None:
    """强制静音页面内所有音视频元素，确保养号全程静默无声。"""
    with suppress(PlaywrightError):
        page.evaluate(
            "() => { for (const el of document.querySelectorAll('video, audio')) { el.muted = true; el.volume = 0; } }"
        )


def ensure_unmuted(page: Page) -> None:
    """用户选择开启声音时，解除播放器静音并以适中音量播放。"""
    with suppress(PlaywrightError):
        page.evaluate(
            "() => { for (const el of document.querySelectorAll('video, audio')) { if (el.muted) el.muted = false; if (el.volume === 0) el.volume = 0.6; } }"
        )


def capture_preview(page: Page | None) -> str | None:
    """抓取当前保活浏览器页面的 JPEG 实时画面。"""
    if page is None:
        return None
    screenshot = getattr(page, "screenshot", None)
    if not callable(screenshot):
        return None
    with suppress(Exception):
        raw = screenshot(type="jpeg", quality=55)
        if isinstance(raw, (bytes, bytearray)) and 0 < len(raw) <= 450 * 1024:
            return b64encode(bytes(raw)).decode("ascii")
    return None


def wait(seconds: float, stop: Event | None) -> bool:
    """按秒等待；采集端被要求停止时提前返回 False。"""
    deadline = monotonic() + max(seconds, 0)
    while monotonic() < deadline:
        if stop is not None and stop.is_set():
            return False
        sleep(min(1.0, max(deadline - monotonic(), 0.05)))
    return True


def open_url(page: Page, url: str) -> None:
    """打开一个允许的 Google 或 YouTube 页面，并识别中断页面与人机校验。"""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
    except PlaywrightError:
        check_interruption(page)
        raise CollectorError("network_error", "YouTube 或 Google 页面打开超时。") from None
    check_interruption(page)
    ensure_human(page)


def human_search(page: Page, rng: Random, term: str, stop: Event | None = None) -> None:
    """在 Google 首页逐字输入搜索词再回车；找不到输入框时退回直接打开结果页。"""
    box = page.locator('textarea[name="q"], input[name="q"]').first
    if human_type(page, rng, box, term, stop):
        human_pause(page, rng, stop, 0.4, 1.4)
        with suppress(PlaywrightError):
            page.keyboard.press("Enter")
            page.wait_for_load_state("domcontentloaded", timeout=20000)
        check_interruption(page)
        ensure_human(page)
        return
    open_url(page, GOOGLE_SEARCH + quote(term))


def dismiss_consent(page: Page) -> None:
    """处理 YouTube 自身的隐私同意页，保留真实浏览路径。"""
    for label in CONSENT_BUTTONS:
        button = page.get_by_role("button", name=label, exact=False).first
        with suppress(PlaywrightError):
            if button.count() and button.is_visible():
                button.click(timeout=4000)
                wait(1.5, None)
                return


def ensure_playing(page: Page, *, mute_audio: bool = True) -> None:
    """视频处于暂停状态时按当前静音配置调整声音并点一次播放控件。"""
    (mute_media if mute_audio else ensure_unmuted)(page)
    with suppress(PlaywrightError):
        player = page.locator("video").first
        if player.count() == 0:
            return
        if page.evaluate("() => { const v = document.querySelector('video'); return !!v && !v.paused }"):
            return
        for selector in PLAY_BUTTONS:
            button = page.locator(selector).first
            if button.count() and button.is_visible():
                button.click(timeout=4000)
                (mute_media if mute_audio else ensure_unmuted)(page)
                return


def current_time(page: Page) -> float:
    """读取播放进度，用来判断视频是否真的在播放。"""
    with suppress(PlaywrightError):
        return float(page.evaluate("() => document.querySelector('video')?.currentTime || 0") or 0)
    return 0.0


def video_candidates(page: Page) -> list[str]:
    """收集当前页面推荐位里的普通视频地址，跳过 Shorts 与直播。"""
    links = []
    for selector in VIDEO_LINKS:
        with suppress(PlaywrightError):
            links.extend(page.locator(selector).all()[:12])
    candidates = []
    for element in links:
        with suppress(PlaywrightError):
            href = element.get_attribute("href")
            if not href or "/watch" not in href or "/shorts/" in href:
                continue
            video_id = href.split("v=")[-1].split("&")[0]
            if len(video_id) < 6:
                continue
            url = f"https://www.youtube.com/watch?v={video_id}"
            if url not in candidates:
                candidates.append(url)
    return candidates


def pick_video(page: Page, rng: Random, stop: Event | None = None, patience: float = 30.0) -> str | None:
    """等推荐位渲染完成后挑一个视频；首屏还没渲染时轻微滚动并重试。"""
    deadline = monotonic() + max(patience, 0)
    while True:
        candidates = video_candidates(page)
        if candidates:
            return rng.choice(candidates)
        if monotonic() >= deadline:
            return None
        with suppress(PlaywrightError):
            page.mouse.wheel(0, rng.randint(400, 900))
        if not wait(2.5, stop):
            return None


def like_video(page: Page, rng: Random) -> bool:
    """移动鼠标再点一次点赞，并确认按钮已变为已赞状态。"""
    for selector in LIKE_BUTTONS:
        button = page.locator(selector).first
        with suppress(PlaywrightError):
            if button.count() == 0 or not button.is_visible():
                continue
            if (button.get_attribute("aria-pressed") or "").lower() == "true":
                return False
            if not human_click(page, rng, button):
                continue
            human_pause(page, rng, None, 1.2, 2.6)
            return (button.get_attribute("aria-pressed") or "").lower() == "true"
    return False


def natural_pause(page: Page, rng: Random) -> None:
    """在播放期间做轻微滚动和鼠标移动，避免长时间静止。"""
    with suppress(PlaywrightError):
        page.mouse.move(rng.randint(240, 900), rng.randint(160, 620), steps=rng.randint(6, 18))
    with suppress(PlaywrightError):
        page.mouse.wheel(0, rng.randint(120, 420))


def watch_video(
    page: Page, seconds: float, rng: Random, stop: Event | None, *, on_tick=None, mute_audio: bool = True,
) -> float:
    """按配置播放指定秒数，定时回传实时画面并保持自然浏览节奏。"""
    started = monotonic()
    ensure_playing(page, mute_audio=mute_audio)
    while monotonic() - started < seconds:
        chunk = min(rng.uniform(15, 32), max(1.0, seconds - (monotonic() - started)))
        chunk_end = monotonic() + chunk
        while monotonic() < chunk_end:
            step = min(4.0, max(0.2, chunk_end - monotonic()))
            if not wait(step, stop):
                break
            (mute_media if mute_audio else ensure_unmuted)(page)
            if on_tick is not None:
                on_tick(monotonic() - started)
        if stop is not None and stop.is_set():
            break
        if current_time(page) < 1:
            ensure_playing(page, mute_audio=mute_audio)
            wait(4, stop)
            if current_time(page) < 1:
                break
        if rng.random() < 0.4:
            natural_pause(page, rng)
    return min(round(monotonic() - started, 1), MAX_ACTION_SECONDS)


def search_youtube(page: Page, term: str) -> None:
    """在 YouTube 里搜索一个普通词条，用于挑选下一个视频。"""
    open_url(page, YOUTUBE_SEARCH + quote(term))
    wait(2.5, None)


def perform(settings: Settings, job: dict, stop: Event | None = None, on_progress=None) -> dict:
    """执行一次养号：Google 搜索、静默播放若干视频、按概率点赞。"""
    plan = job.get("plan") or {}
    rng = Random()
    result = {
        "lease_token": job["lease_token"], "status": "completed", "reason_code": None, "reason": None,
        "watch_seconds": 0, "liked": False, "actions": [],
    }
    actions = result["actions"]
    watched_total = 0.0
    current_page: Page | None = None
    mute_audio = bool(plan.get("mute_audio", True))

    def emit_progress(extra_seconds: float = 0.0) -> None:
        """把当前动作列表、累计观看时长和实时画面推给心跳接口。"""
        if on_progress is not None:
            snapshot_actions = [dict(item) for item in actions]
            watched_sec = int(min(watched_total + extra_seconds, MAX_ACTION_SECONDS))
            preview = capture_preview(current_page)
            with suppress(Exception):
                try:
                    on_progress(snapshot_actions, watched_sec, preview)
                except TypeError:
                    on_progress(snapshot_actions, watched_sec)

    def record(kind: str, detail: str | None = None, seconds: float = 0) -> None:
        """记录一条可上报的行为并触发进度回调。detail 不写入页面原文。"""
        actions.append({"kind": kind, "detail": detail, "seconds": int(min(max(seconds, 0), MAX_ACTION_SECONDS))})
        emit_progress()

    try:
        low, high = (plan.get("watch_minutes") or [8, 20])[:2]
        budget = rng.uniform(float(low), float(high)) * 60
        min_videos, max_videos = (plan.get("videos") or [1, 3])[:2]
        video_count = rng.randint(int(min_videos), int(max_videos))
        binding = resolve_browser_proxy(settings, job["browser"], job.get("proxy"))
        browser_extra = {"mute_audio": False} if not mute_audio else {}
        with open_check_page(settings, job["browser"], binding, headless=True, **browser_extra) as session:
            page = session.page
            current_page = page
            context = getattr(page, "context", None)
            if mute_audio:
                if context is not None and hasattr(context, "add_init_script"):
                    with suppress(PlaywrightError):
                        context.add_init_script(MUTE_MEDIA_SCRIPT)
                mute_media(page)
            else:
                ensure_unmuted(page)
            network = check_browser_network(page)
            if binding and (not network["exit_ip"] or not network["exit_country"]):
                result.update(
                    status="failed", reason_code="browser_network_unverified",
                    reason="无法确认浏览器经已绑定代理上网，本次未打开 Google。",
                )
                return result
            record("network", f'{network["exit_country"] or "未知"} · {network["exit_ip"] or "无出口"}')
            # 语言跟随出口国家，避免 IP 在日本而网页语言是别的地区。
            align_locale(page, network["exit_country"])
            ensure_human(page)

            # 先确认登录身份，再开始浏览。身份不符时立即停止，不产生任何浏览行为。
            visit(page, SEARCH_HOME)
            if sample := measure_locale(page, job["browser"].get("kind")):
                result["browser_locale"] = sample
            verify_account(page, job["email_digest"])
            record("google_home")
            if rng.random() < float(plan.get("search_chance", 0.5)):
                term = rng.choice(SEARCH_TERMS)
                human_search(page, rng, term, stop)
                verify_account(page, job["email_digest"])
                wait(rng.uniform(4, 9), stop)
                record("google_search", term, 6)

            open_url(page, YOUTUBE_HOME)
            dismiss_consent(page)
            human_pause(page, rng, stop, 3, 7)
            if rng.random() < 0.5:
                human_scroll(page, rng, stop)
            record("youtube_home", None, 4)
            watched_total = 0.0
            likes = 0
            for index in range(video_count):
                remaining = budget - watched_total
                if remaining <= 30 or (stop is not None and stop.is_set()):
                    break
                if index and rng.random() < 0.5:
                    search_youtube(page, rng.choice(SEARCH_TERMS))
                url = pick_video(page, rng, stop)
                if not url:
                    search_youtube(page, rng.choice(SEARCH_TERMS))
                    url = pick_video(page, rng, stop)
                if not url:
                    LOGGER.info("养号任务 %s 未找到可播放的视频。", job.get("id"))
                    break
                open_url(page, url)
                (mute_media if mute_audio else ensure_unmuted)(page)
                wait(rng.uniform(2, 5), stop)
                share = remaining / max(1, video_count - index)
                seconds = min(remaining, share * rng.uniform(0.7, 1.15))
                active_idx = len(actions)
                mode_label = "静默播放" if mute_audio else "有声播放"
                actions.append({"kind": "youtube_watch", "detail": f"正在{mode_label}第 {index + 1} 个视频", "seconds": 0})
                emit_progress()

                def tick(elapsed: float, idx: int = active_idx) -> None:
                    actions[idx]["seconds"] = int(min(max(elapsed, 0), MAX_ACTION_SECONDS))
                    emit_progress(elapsed)

                if on_progress is not None:
                    try:
                        watched = watch_video(page, seconds, rng, stop, on_tick=tick, mute_audio=mute_audio)
                    except TypeError:
                        try:
                            watched = watch_video(page, seconds, rng, stop, on_tick=tick)
                        except TypeError:
                            watched = watch_video(page, seconds, rng, stop)
                else:
                    try:
                        watched = watch_video(page, seconds, rng, stop, mute_audio=mute_audio)
                    except TypeError:
                        watched = watch_video(page, seconds, rng, stop)
                watched_total += watched
                actions[active_idx] = {
                    "kind": "youtube_watch",
                    "detail": f"第 {index + 1} 个视频",
                    "seconds": int(min(max(watched, 0), MAX_ACTION_SECONDS)),
                }
                emit_progress()
                if stop is not None and stop.is_set():
                    break
                if watched < 5:
                    break
                if likes == 0 and rng.random() < float(plan.get("like_chance", 0.35)):
                    if like_video(page, rng):
                        likes = 1
                        result["liked"] = True
                        record("youtube_like", "点赞当前视频", 3)
                if rng.random() < 0.45:
                    human_scroll(page, rng, stop)
                    wait(rng.uniform(2, 7), stop)
                if stop is not None and stop.is_set():
                    break

            if (stop is None or not stop.is_set()) and rng.random() < float(plan.get("google_chance", 0.4)):
                visit(page, SEARCH_HOME)
                verify_account(page, job["email_digest"])
                wait(rng.uniform(3, 8), stop)
                record("google_home_again", None, 4)

            # 收尾前再停留一小会儿，像真人一样看完就退出。
            human_pause(page, rng, stop, 2, 6)

            result["watch_seconds"] = int(min(watched_total, MAX_ACTION_SECONDS))
            if result["watch_seconds"] < 30:
                result.update(
                    status="partial", reason_code="idle_session",
                    reason="浏览器没有播放足够的视频时长，本次养号记为部分完成。",
                )
    except CollectorError as error:
        result.update(
            status="failed", reason_code=error.code, reason=error.message,
        )
    except Exception as error:  # noqa: BLE001 - 采集端不把异常文本上传到云端。
        LOGGER.error("养号程序异常（%s）。", type(error).__name__)
        result.update(status="failed", reason_code="internal_error", reason="采集端内部错误，请查看本机运行日志。")
    return result
