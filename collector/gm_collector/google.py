"""从专用 Google 页面读取地区线索，并生成脱敏的真实证据。"""

from __future__ import annotations

from base64 import b64encode  # 标准库。把 PNG 放入 HTTPS JSON 结果。
from contextlib import suppress  # 标准库。页面字段缺失时继续检查同类字段的候选节点。
from io import BytesIO  # 标准库。截图始终在内存中处理。
from urllib.parse import urlencode, urlsplit  # 标准库。编码固定查询词，证据链接省略会话参数。
from uuid import uuid4  # 标准库。给当前截图元素打一次性页面标记。
import re  # 标准库。匹配专用页面的语义标签。

from PIL import Image  # 第三方 Pillow。拼接实际浏览器截图的独立证据行。
from playwright.sync_api import Error as PlaywrightError, Locator, Page  # 第三方 Playwright。读取页面和裁剪截图。

from .parsing import (
    AREA_SELECTOR, DATE_LABEL, DETAIL_CONTROL, LOCATION, LOCATION_SOURCE, SOURCES,
    effective_date, email_status, is_shareable, location_value, normalize, same_location_place, source_line,
    terms_country, utc_now,
)
from .settings import CollectorError

TERMS_URL = "https://policies.google.com/terms?hl=zh-CN"
SEARCH_HOME = "https://www.google.com/"
SEARCH_URL = "https://www.google.com/search?" + urlencode({"q": "我的位置"})
TERMS_LABEL = re.compile(r"^(?:Country version|国家\s*[/／]\s*地区版本)\s*[:：]", re.IGNORECASE)
LOCATION_LABEL = LOCATION
SOURCE_LABEL = re.compile("|".join(map(re.escape, SOURCES)), re.IGNORECASE)
FOOTER_AREA = "footer, [role=contentinfo], #fbar, #foot"
FOOTER_SEPARATOR = re.compile(r"(?:\s+-\s+|\s*[–—·]\s*)")
CHALLENGE_TITLE = re.compile(
    r"^(?:Verify your identity|(?:Please )?verify (?:that )?it['’]s you|"
    r"Our systems have detected unusual traffic|确认是您本人|验证您的身份|异常流量)",
    re.IGNORECASE,
)
UNSUPPORTED_SIGN_IN = re.compile(
    r"(?:This browser or app may not be secure|(?:此|这个|這個)[浏瀏][览覽]器或[应應]用(?:程[式序])?可能不安全)",
    re.IGNORECASE,
)
ACCOUNT_AVATAR = (
    '[aria-label^="Google Account:"]'
    ', [aria-label^="Google 帐号："], [aria-label^="Google 账号："]'
    ', [aria-label^="Google 帐号:"], [aria-label^="Google 账号:"]'
    ', [aria-label^="Google アカウント:"]'
    ', a[href*="accounts.google.com/SignOutOptions"]'
    ', a[href*="accounts.google.com/AccountChooser"][aria-label*="@"]'
)
NOTICE_MASK = "gm-region-evidence"
MAX_IMAGE_BYTES = 3 * 1024**2


def visible_lines(element: Locator, limit: int = 600) -> list[str]:
    """返回指定可见区域的短文本分行，排除巨大的正文容器和隐藏节点。"""
    with suppress(PlaywrightError):
        if element.is_visible():
            text = element.inner_text(timeout=1500)
            if len(text) <= limit:
                return [normalize(line) for line in text.splitlines() if normalize(line)]
    return []


def nearby(element: Locator, depth: int = 4):
    """从标签向上遍历少量父级，适配 Google 把标题、地点和值分到相邻节点的布局。"""
    for _ in range(depth):
        yield element
        element = element.locator("..")


def check_interruption(page: Page) -> None:
    """识别可见的 Google 验证页、登录路径和同意弹窗，阻止继续采集。"""
    url = urlsplit(page.url)
    # Google 的账户登录状态由页面身份标识验证。这里仅分类明确的中断。
    if (
        url.path.startswith(("/sorry", "/challenge"))
        or (url.hostname == "accounts.google.com" and "/challenge" in url.path)
        or any(node.is_visible() for node in page.get_by_role("heading", name=CHALLENGE_TITLE).all()[:5])
        or any(node.is_visible() for node in page.locator(
            'iframe[src*="google.com/recaptcha/"], form[action*="/sorry/"]'
        ).all()[:5])
    ):
        raise CollectorError("security_challenge", "Google 显示安全验证，请手动处理后再检测。")
    if (
        url.scheme == "https" and url.hostname == "accounts.google.com"
        and any(node.is_visible() for node in page.get_by_text(UNSUPPORTED_SIGN_IN).all()[:5])
    ):
        raise CollectorError(
            "browser_sign_in_unsupported", "Google 拒绝了当前浏览器的登录。请在受支持的 Chrome 或 Edge 中按 Google 提示操作。",
        )
    if url.hostname == "consent.google.com" or page.get_by_role(
        "heading", name=re.compile(r"^(?:Before you continue to Google|在继续使用 Google 之前)", re.IGNORECASE)
    ).first.is_visible():
        raise CollectorError("consent_required", "Google 正在等待隐私同意操作，请在专用配置中手动处理。")
    if url.hostname == "accounts.google.com":
        raise CollectorError("invalid_login", "Google 要求登录，请在专用浏览器配置中手动操作。")


def visit(page: Page, url: str) -> None:
    """打开固定的 Google 链接，等待 DOM 就绪，并校验 Google 返回的正式主机和路径。"""
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=25000)
        check_interruption(page)
    except PlaywrightError:
        check_interruption(page)
        raise CollectorError("network_error", "Google 页面打开超时或无法连接。") from None
    destination, expected = urlsplit(page.url), urlsplit(url)
    if (
        destination.scheme != "https" or destination.hostname != expected.hostname
        or destination.path.rstrip("/") != expected.path.rstrip("/")
        or destination.username is not None or destination.password is not None
        or destination.port not in {None, 443}
        or response is None or response.status >= 400
    ):
        raise CollectorError("network_error", "Google 未返回本次核验所用的官方页面。")


def verify_account(page: Page, digest: str) -> None:
    """仅比较当前可见的账号头像标签。页面没有明确邮箱或存在多个身份时停下检查。"""
    check_interruption(page)
    avatars = page.locator(ACCOUNT_AVATAR)
    with suppress(PlaywrightError):
        avatars.first.wait_for(state="visible", timeout=3500)
    labels = []
    for element in avatars.all()[:10]:
        if element.is_visible():
            for attribute in ("aria-label", "title"):
                value = element.get_attribute(attribute, timeout=1500)
                if value and len(value) <= 250:
                    labels.append(value)
    status = email_status(labels, digest)
    if status == "mismatch":
        raise CollectorError("account_mismatch", "Google 当前账号与台账不一致，本次检查已停止。")
    if status != "verified":
        raise CollectorError("invalid_login", "页面未显示唯一且可验证的 Google 账号，请检查专用配置的登录状态。")


def screenshot_fragment(element: Locator) -> bytes | None:
    """裁剪可分享的官方证据区域，并隐藏其他内容、媒体、表单和伪元素。"""
    marker = uuid4().hex
    lines = visible_lines(element, 430)
    if not lines or not is_shareable(" ".join(lines), limit=400):
        return None
    selector = f'[{NOTICE_MASK}="{marker}"]'
    style = (
        f"body *:not({selector}):not({selector} *):not(:has({selector})) {{visibility:hidden !important;}}"
        f"{selector} img, {selector} input, {selector} canvas, {selector} svg, {selector} iframe,"
        f"{selector} video, {selector} picture {{visibility:hidden !important;}}"
        f"{selector}, {selector} * {{background-image:none !important; box-shadow:none !important;}}"
        f"{selector}::before, {selector}::after, {selector} *::before, {selector} *::after "
        "{content:none !important;}"
    )
    with suppress(PlaywrightError):
        # 这个临时标记仅作用于页面渲染，不写入配置文件或 Google 账号设置。
        element.evaluate("(node, marker) => node.setAttribute('gm-region-evidence', marker)", marker, timeout=1500)
        try:
            bounds = element.bounding_box(timeout=1500)
            if bounds and 5 <= bounds["width"] <= 1800 and 5 <= bounds["height"] <= 400:
                return element.screenshot(type="png", timeout=3500, scale="css", animations="disabled", style=style)
        finally:
            element.evaluate("(node) => node.removeAttribute('gm-region-evidence')", timeout=1500)
    return None


def join_screenshots(fragments: list[bytes | None]) -> str | None:
    """将真实网页局部图像纵向拼接，保持证据原图，返回限长的 Base64 PNG。"""
    pictures = []
    for fragment in fragments:
        if fragment and fragment not in [raw for raw, _ in pictures]:
            with Image.open(BytesIO(fragment)) as image:
                pictures.append((fragment, image.convert("RGB")))
    if not pictures:
        return None
    images = [image for _, image in pictures]
    canvas = Image.new("RGB", (max(image.width for image in images), sum(image.height + 6 for image in images) - 6), "white")
    top = 0
    for image in images:
        canvas.paste(image, (0, top))
        top += image.height + 6
    buffer = BytesIO()
    canvas.save(buffer, "PNG", optimize=True)
    raw = buffer.getvalue()
    return b64encode(raw).decode("ascii") if len(raw) <= MAX_IMAGE_BYTES else None


def read_terms(page: Page) -> dict:
    """读取已经过身份验证的条款页。返回日期、国家地区原文和证据图。"""
    country, date = None, None
    first_country, first_date = None, None
    for label in page.get_by_text(TERMS_LABEL).all()[:12]:
        for element in nearby(label, 3):
            lines = visible_lines(element, 320)
            if not lines:
                continue
            value = terms_country(lines[0])
            if value is None and TERMS_LABEL.fullmatch(lines[0]) and len(lines) > 1:
                value = terms_country(" ".join(lines[:2]))
            if value:
                country, first_country = value, screenshot_fragment(element)
                break
        if country:
            break
    for label in page.get_by_text(DATE_LABEL).all()[:12]:
        for element in nearby(label, 3):
            if value := effective_date(" ".join(visible_lines(element, 320)[:2])):
                date, first_date = value, screenshot_fragment(element)
                break
        if date:
            break

    return {
        "terms_country_original": country,
        "terms_country_chinese": None,
        "terms_country_code": None,
        "terms_effective_date": date,
        "terms_url": TERMS_URL,
        "checked_at": utc_now(),
        "signed_in_verified": True,
        "screenshot_base64": join_screenshots([first_country, first_date]),
    }


def unknown_terms() -> dict:
    """保存条款未验证状态，账号未核实时不提交页面默认地区、日期或截图。"""
    return {
        "terms_country_original": None, "terms_country_chinese": None, "terms_country_code": None,
        "terms_effective_date": None, "terms_url": TERMS_URL, "checked_at": utc_now(),
        "signed_in_verified": False, "screenshot_base64": None,
    }


def estimate_in(lines: list[str]) -> str | None:
    """仅在明确标记“估算位置”的区域内找地点，接受同一行或下一行表示。"""
    for index, line in enumerate(lines):
        if match := LOCATION.fullmatch(line):
            text = match.group(1) or ""
            if not text and index + 1 < len(lines):
                text = lines[index + 1]
            if candidate := location_value(text):
                return candidate
    return None


def footer_place(lines: list[str], *, allow_previous_line: bool) -> str | None:
    """从同一行或控件内相邻一行读取地点，避开页脚单独显示的默认国家。"""
    for index, line in enumerate(lines):
        parts = FOOTER_SEPARATOR.split(line)
        for position, part in enumerate(parts):
            if not source_line(part):
                continue
            before = parts[position - 1] if position else lines[index - 1] if allow_previous_line and index else ""
            if candidate := location_value(before):
                return candidate
    return None


def first_source(lines: list[str], *, trusted_slot: bool = False) -> tuple[str, str] | None:
    """找到区域中可识别的来源。对页脚同时包含地点和来源的一行做分段。"""
    for index, line in enumerate(lines):
        if LOCATION_SOURCE.fullmatch(line) and line.endswith((":", "：")) and index + 1 < len(lines):
            line += " " + lines[index + 1]
        if source := source_line(line, trusted_slot=trusted_slot):
            return source
        for part in FOOTER_SEPARATOR.split(line):
            if source := source_line(part, trusted_slot=trusted_slot):
                return source
    return None


def location_bar(page: Page) -> tuple[str, Locator, Locator] | None:
    """在“选择地区”按钮的最近一层位置栏内读取唯一地点标题，返回原文、标题和栏容器。"""
    chooser = page.get_by_role("button", name=AREA_SELECTOR).filter(visible=True)
    # 部分搜索页面先渲染账号头像，再异步挂载地图上方的地点栏。
    if urlsplit(page.url).path == "/search":
        with suppress(PlaywrightError):
            chooser.or_(page.get_by_text(LOCATION_LABEL)).first.wait_for(state="visible", timeout=2200)
    if chooser.count() != 1:
        return None
    with suppress(PlaywrightError):
        # 限定为按钮本层或上一级的兄弟标题，排除地图内地名、搜索结果标题和页脚国家。
        for bar in nearby(chooser.locator(".."), 2):
            heading = bar.locator(':scope > :is([role="heading"], h1, h2, h3)').filter(visible=True)
            if heading.count() != 1:
                continue
            lines = visible_lines(heading, 180)
            if len(lines) == 1 and (place := location_value(lines[0])):
                return place, heading, bar
    return None


def read_location_details(page: Page, bar: Locator | None = None) -> tuple[str | None, tuple[str, str] | None, bytes | None]:
    """仅读取当前地点的页内说明，等弹窗内容渲染后截取定位依据所在行。"""
    scope = bar if bar is not None else page
    buttons = scope.get_by_role("button", name=DETAIL_CONTROL).or_(
        scope.get_by_role("link", name=DETAIL_CONTROL)
    ).filter(visible=True)
    if buttons.count() != 1:
        return None, None, None
    with suppress(PlaywrightError):
        # Google 有时将外部链接也标记为 role=button。只允许页内说明，排除跳转和权限操作。
        if buttons.get_attribute("href", timeout=1000) not in (None, "#", "#about-your-location"):
            return None, None, None
        buttons.click(timeout=3500)
        check_interruption(page)
        dialogs = page.locator('dialog, [role="dialog"]').filter(has=page.get_by_text(DETAIL_CONTROL), visible=True)
        with suppress(PlaywrightError):
            dialogs.first.wait_for(state="visible", timeout=3000)
        if dialogs.count() == 1:
            dialog = dialogs.first
            # 日文页面的“この場所について”和定位依据分别是两个标题，地图及说明正文不参与判断。
            source_rows = dialog.get_by_text(SOURCE_LABEL).or_(dialog.get_by_text(LOCATION_SOURCE)).filter(visible=True)
            with suppress(PlaywrightError):
                source_rows.first.wait_for(state="visible", timeout=3000)
            lines = visible_lines(dialog, 750)
            place = estimate_in(lines)
            for row in source_rows.all()[:5]:
                if source := first_source(visible_lines(row, 220)):
                    return place, source, screenshot_fragment(row)
            source = first_source(lines, trusted_slot=True)
            if place:
                return place, source, screenshot_fragment(dialog)
            if source:
                return None, source, None

        # 无语义 dialog 的变体需要明确的“来源”标签，避免把整页正文当作来源。
        if bar is not None or dialogs.count():
            return None, None, None
        for line in page.get_by_text(LOCATION_SOURCE).all()[:10]:
            for element in nearby(line, 3):
                if value := first_source(visible_lines(element, 300)):
                    return None, value, screenshot_fragment(element)
    return None, None, None


def read_footer_location(page: Page) -> tuple[str | None, tuple[str, str] | None, bytes | None, bytes | None]:
    """配对官方页脚的地点和来源控件，同时支持同一文本行中的跟随按钮。"""
    footers = page.locator(FOOTER_AREA)
    labels = footers.get_by_text(SOURCE_LABEL).or_(footers.get_by_text(LOCATION_SOURCE)).filter(visible=True)
    if footers.count() and not labels.count():
        # Google 会延迟挂载页脚。滚动只触发渲染，保留页面提供的地点和定位方式。
        with suppress(PlaywrightError):
            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            labels.first.wait_for(state="visible", timeout=4000)

    source, source_image = None, None
    for footer in footers.all()[:6]:
        if not footer.is_visible():
            continue
        labels = footer.get_by_text(SOURCE_LABEL).or_(footer.get_by_text(LOCATION_SOURCE))
        for label in labels.all()[:12]:
            if not label.is_visible():
                continue
            label_source = first_source(visible_lines(label, 360))
            with suppress(PlaywrightError):
                for element in nearby(label):
                    if not element.evaluate("(node, selector) => !!node.closest(selector)", FOOTER_AREA, timeout=1500):
                        break
                    lines = visible_lines(element, 360)
                    found = label_source or first_source(lines)
                    if not found:
                        continue
                    if source is None:
                        source, source_image = found, screenshot_fragment(label)
                    # 双段位置按钮通常用两个 DIV 分开显示地点和来源。普通页脚的上一个块可能是国家标签。
                    previous = element.locator(
                        "xpath=preceding-sibling::*[1][self::span or self::strong or self::b "
                        "or (self::div and parent::*[(self::button or @role='button') and count(*)=2])]"
                    )
                    previous_lines = visible_lines(previous, 190)
                    if len(previous_lines) == 1 and (place := location_value(previous_lines[0])):
                        return place, found, screenshot_fragment(previous), source_image
                    in_location_control = element.evaluate("(node, selector) => !node.matches(selector)", FOOTER_AREA, timeout=1500)
                    if place := footer_place(lines, allow_previous_line=in_location_control):
                        return place, found, screenshot_fragment(element), source_image
    return None, source, None, source_image


def read_search(page: Page, *, evidence_url: str = SEARCH_URL) -> dict:
    """优先读取地图上方的位置和同栏说明，兼容旧版位置卡片及页脚。"""
    place, source = None, None
    place_image, detail_image = None, None
    bar = location_bar(page)
    if bar:
        place, heading, container = bar
        place_image = screenshot_fragment(heading)
        detail_place, detail_source, image = read_location_details(page, container)
        if not detail_place or same_location_place(place, detail_place):
            source, detail_image = detail_source, image
    else:
        for label in page.get_by_text(LOCATION_LABEL).all()[:12]:
            for element in nearby(label):
                lines = visible_lines(element, 400)
                if value := estimate_in(lines):
                    place = value
                    place_image = screenshot_fragment(element)
                    source = first_source(lines, trusted_slot=True)
                    break
            if place:
                break

    if not place or not source:
        footer_place_name, footer_source, footer_image, footer_source_image = read_footer_location(page)
        if not place:
            place, place_image = footer_place_name, footer_image
        same_place = (
            not place
            or not footer_place_name
            or same_location_place(place, footer_place_name)
        )
        if not source and same_place:
            source, detail_image = footer_source, footer_source_image

    if not bar and (not place or not source):
        detail_place, detail_source, image = read_location_details(page)
        if not place and detail_place:
            place, place_image = detail_place, image
        if detail_source and (not detail_place or same_location_place(place, detail_place)):
            source, detail_image = detail_source, image or detail_image

    return {
        "estimated_location": place,
        "estimated_country": None,
        "estimated_region": None,
        "source_label_original": source[0] if source else None,
        "source_label_chinese": source[1] if source else None,
        "evidence_url": evidence_url,
        "checked_at": utc_now(),
        "screenshot_base64": join_screenshots([place_image, detail_image]),
    }
