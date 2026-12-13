"""只读取当前浏览器实际呈现的区域信息；缺项不使用配置值补齐。"""

from contextlib import suppress
from datetime import UTC, datetime
from re import fullmatch

from playwright.sync_api import Error, Page


def language(value) -> bool:
    return isinstance(value, str) and len(value) <= 64 and bool(fullmatch(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*", value))


def measure_locale(page: Page, kind: str, *, language_only: bool = False) -> dict | None:
    sample = {}
    with suppress(Error, AttributeError, TypeError):
        script = ("() => ({languages: Array.from(navigator.languages)})" if language_only else
                  """() => ({timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
                             languages: Array.from(navigator.languages)})""")
        values = page.evaluate(script)
        if isinstance(values, dict):
            zone = None if language_only else values.get("timezone")
            if isinstance(zone, str) and len(zone) <= 80 and fullmatch(r"UTC|GMT|[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)+", zone):
                sample["timezone"] = zone
            tags = [tag for tag in values.get("languages", []) if language(tag)]
            if tags:
                sample["page_languages"] = tags[:32]
    # 内置版本页的根节点语言来自浏览器 UI 资源，不是网页端的 navigator.language。
    if kind in {"chrome", "edge"}:
        url = f"{kind}://version/"
        with suppress(Error, AttributeError, TypeError):
            tab = page.context.new_page()
            try:
                tab.goto(url, wait_until="domcontentloaded", timeout=4000)
                if tab.url == url:
                    tag = tab.evaluate("document.documentElement.lang")
                    if language(tag):
                        sample["interface_language"] = tag
            finally:
                tab.close()
    return {**sample, "checked_at": datetime.now(UTC).isoformat()} if sample else None
