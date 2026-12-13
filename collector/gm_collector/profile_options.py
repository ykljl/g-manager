"""在应用管理的独立 Chromium 数据目录设置语言和站点权限。"""

import json  # Python 标准库。解析 Chromium Preferences。
from pathlib import Path  # Python 标准库。验证专用目录。
from tempfile import NamedTemporaryFile  # Python 标准库。原子保存设置。

from .settings import CollectorError

PERMISSIONS = {"geolocation": "geolocation", "camera": "media_stream_camera",
               "microphone": "media_stream_mic", "notifications": "notifications"}
VALUES = {"allow": 1, "block": 2, "ask": 3}


def apply_preferences(directory: Path, options: dict) -> dict:
    """合并用户设定的权限与语言，并返回浏览器会话的区域参数。"""
    if not isinstance(options, dict) or not options:
        return {}
    target = directory / "Default" / "Preferences"
    if target.resolve() != target:
        raise CollectorError("browser_unavailable", "浏览器设置文件存在路径重定向")
    try:
        current = json.loads(target.read_text(encoding="utf-8")) if target.is_file() else {}
        intl = current.setdefault("intl", {})
        interface = options.get("interface_language")
        languages = options.get("page_languages")
        if interface:
            intl["app_locale"] = interface
        elif "interface_language" in options:
            intl.pop("app_locale", None)
        if languages:
            intl["accept_languages"] = languages
        elif "page_languages" in options:
            intl.pop("accept_languages", None)
        profile = current.setdefault("profile", {})
        defaults = profile.setdefault("default_content_setting_values", {})
        exceptions = profile.get("content_settings", {}).get("exceptions", {})
        for key, chromium_setting in PERMISSIONS.items():
            mode = options.get(key)
            if mode in VALUES:
                defaults[chromium_setting] = VALUES[mode]
                if mode in {"block", "allow"}:
                    exceptions.pop(chromium_setting, None)
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(current, stream, ensure_ascii=False)
        try:
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    except (AttributeError, OSError, ValueError):
        raise CollectorError("browser_unavailable", "无法保存独立浏览器的权限设置") from None
    session = {}
    if languages or interface:
        session["locale"] = languages.split(",")[0] if languages else interface
    if options.get("timezone"):
        session["timezone_id"] = options["timezone"]
    if languages:
        entries = languages.split(",")
        session["extra_http_headers"] = {"Accept-Language": ", ".join(
            code if i == 0 else f"{code};q={1-i/10:.1f}" for i, code in enumerate(entries)
        )}
    return session
