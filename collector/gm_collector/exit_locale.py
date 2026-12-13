"""根据本机或已批准代理的公网出口，为浏览器选择区域设置。"""

import json  # 标准库。只读取 IP 定位源的有界 JSON 响应。
from ipaddress import ip_address  # 标准库。比较两次查询观察到的公网 IP。
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError  # 标准库。验证浏览器可用的 IANA 时区标识。

from babel.core import get_global  # Babel。使用 CLDR 的地区语言和 IANA 时区映射。
import httpx  # HTTPX。复用同一个代理传输设置发起 HTTPS 查询。
from socksio.exceptions import ProtocolError as SocksProtocolError  # httpx 的 SOCKS 依赖。区域探测失败时沿用系统设置。

from .proxy import probe_proxy, proxy_transport

FOLLOW_IP = "exit-ip"
REGIONAL_FIELDS = ("timezone", "interface_language", "page_languages")
GEO_URL = "https://ipwho.is/"
# 简繁中文属于不同 Chromium 界面包，按地区保留 zh-CN/TW/HK 等代码。
LOCALE_EXCEPTIONS = {"CN": "zh-CN", "HK": "zh-TW", "MO": "zh-TW", "TW": "zh-TW"}
PAGE_EXCEPTIONS = {"CN": "zh-CN", "HK": "zh-HK", "MO": "zh-MO", "TW": "zh-TW"}


def locale_from_exit(country: str | None) -> dict:
    """从地区官方语言中挑选首选界面和网页语言，附上同一语言的简码。"""
    if not country:
        return {}
    languages = get_global("territory_languages").get(country, {})
    spoken = sorted(languages, key=lambda tag: languages[tag].get("population_percent", 0), reverse=True)
    primary = next((tag for tag in spoken if languages[tag].get("official_status") in {"official", "de_facto_official"}), None)
    if not primary:
        primary = spoken[0] if spoken else None
    if not primary:
        return {}
    language = primary.replace("_", "-")
    parts = language.split("-")
    tag = language if len(parts[-1]) == 2 and len(parts) > 1 else f"{language}-{country}"
    tag = PAGE_EXCEPTIONS.get(country, tag)
    return {"interface_language": LOCALE_EXCEPTIONS.get(country, tag), "page_languages": f"{tag},{parts[0]}"}


def _resolve_timezone(address: str, country: str, transport) -> str:
    """单一时区用 CLDR，多时区根据同一路径再次核对公网 IP。"""
    zones = get_global("territory_zones").get(country, ())
    if len(zones) == 1:
        return zones[0]
    try:
        with httpx.Client(proxy=transport, trust_env=False, follow_redirects=False, timeout=4) as client:
            with client.stream("GET", GEO_URL) as response:
                response.raise_for_status()
                content = bytearray()
                for part in response.iter_bytes(chunk_size=4096):
                    content.extend(part)
                    if len(content) > 8192:
                        return ""
        result = json.loads(content)
        if (not result.get("success") or result.get("country_code") != country
                or ip_address(result["ip"]) != ip_address(address)):
            return ""
        timezone = result["timezone"]["id"]
        return ZoneInfo(timezone).key
    except (KeyError, TypeError, AttributeError, ValueError, httpx.HTTPError, SocksProtocolError, ZoneInfoNotFoundError):
        return ""


def regional_probe(configuration=None, auth=None, *, lookup_timezone=True) -> dict:
    """返回真实网络状态和可解析的区域设置。连接测试不会改变浏览器或系统配置。"""
    transport = proxy_transport(configuration, auth) if configuration else None
    result = probe_proxy(configuration, auth, transport=transport)
    address, country = result["exit_ip"], result["exit_country"]
    if address and country:
        result.update(locale_from_exit(country))
        if lookup_timezone:
            result["timezone"] = _resolve_timezone(address, country, transport)
    return result


def apply_exit_locale(options: dict, configuration=None, auth=None) -> dict:
    """只替换设置为跟随出口的字段。未识别的自动字段回退到系统设置。"""
    selected = tuple(key for key in REGIONAL_FIELDS if options.get(key) == FOLLOW_IP)
    if not selected:
        return options
    detected = regional_probe(configuration, auth, lookup_timezone="timezone" in selected)
    return {**options, **{key: detected.get(key, "") for key in selected}}
