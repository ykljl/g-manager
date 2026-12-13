"""从 Google 公共帮助页更新独立的产品地区快照，并根据已验证条款地区判定支持状态。"""

import hashlib  # 标准库 hashlib 为名单内容生成 SHA-256 版本指纹。
import json  # 标准库 json 将快照内容转成顺序稳定、可计算指纹的文本。
import re  # 标准库 re 识别官方名单中的地区限定条件。
from datetime import UTC, datetime  # 标准库 datetime 记录统一的 UTC 抓取时间。
from http.client import HTTPException  # 标准库 http.client 捕获响应截断等 HTTP 协议错误。
from urllib.error import URLError  # 标准库 urllib 统一捕获 HTTP 和连接失败。
from urllib.parse import urlsplit  # 标准库 urllib 将官方 URL 拆解为来源协议和主机。
from urllib.request import HTTPRedirectHandler, Request, build_opener  # 标准库 urllib 发起无账号会话的 HTTPS 请求。

from bs4 import BeautifulSoup, Tag  # 第三方 beautifulsoup4 按真实 HTML 结构定位指定名单和标题。

from .regions import country_code as normalize_country_code  # 项目地区模块将帮助页原名转换为统一代码。


PRODUCTS = {
    "gemini_web": {"name": "Gemini 网页版", "source_url": "https://support.google.com/gemini/answer/13575153?hl=en"},
    "gemini_mobile": {"name": "Gemini 手机应用", "source_url": "https://support.google.com/gemini/answer/14579026?hl=en"},
    "google_ai_pro": {"name": "Google AI Pro", "source_url": "https://support.google.com/googleone/answer/16476811?hl=en"},
    "terms_faq": {"name": "Google 服务条款地区说明", "source_url": "https://policies.google.com/faq?hl=en#associated-country"},
}
REGION_PRODUCTS = ("gemini_web", "gemini_mobile", "google_ai_pro")
_MOBILE_URLS = {
    "android": PRODUCTS["gemini_mobile"]["source_url"] + "&co=GENIE.Platform%3DAndroid",
    "ios": PRODUCTS["gemini_mobile"]["source_url"] + "&co=GENIE.Platform%3DiOS",
}
_MAX_HTML_BYTES = 6 * 1024 * 1024
_REQUIRED_CODES = {"BR", "DE", "JP", "US", "ZW"}
_WORKSPACE_LABEL = re.compile(r"\s*\((?:Google )?Workspace only\)\s*$", re.IGNORECASE)


class CatalogError(RuntimeError):
    """官方名单无法获取或无法确认结构时抛出，调用方可保留上一次完整快照。"""


class _OfficialRedirect(HTTPRedirectHandler):
    """限制抓取端的自动跳转范围，防止公开帮助页请求落到登录页或其他来源。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """只有请求 req 和目标 newurl 指向同一 Google 帮助文档时，返回重定向请求。"""
        source = urlsplit(req.full_url)
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc != source.netloc or target.path != source.path:
            raise CatalogError("官方页面重定向到其他内容，无法确认名单来源。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_official_html(url: str) -> bytes:
    """使用公共 HTTPS 连接读取固定 URL，返回大小受限的 HTML 字节。"""
    # 请求采用固定英语内容以稳定解析规则，并且 URL 始终取自模块常量。
    request = Request(url, headers={"User-Agent": "GoogleRegionMonitor/1.0", "Accept-Language": "en-US,en;q=0.8"})
    try:
        with build_opener(_OfficialRedirect()).open(request, timeout=12) as response:
            if response.status != 200 or response.headers.get_content_type() != "text/html":
                raise CatalogError("官方页面未返回完整 HTML。")
            body = response.read(_MAX_HTML_BYTES + 1)
    except (URLError, OSError, HTTPException) as error:
        raise CatalogError("无法访问官方页面。") from error

    if not body or len(body) > _MAX_HTML_BYTES:
        raise CatalogError("官方页面内容为空或超出大小上限。")
    return body


def _label(node: Tag) -> str:
    """读取节点 node 的可见文字并折叠空白，返回单行标签。"""
    return " ".join(node.get_text(" ", strip=True).split())


def _help_article(html: str | bytes, title: str) -> Tag:
    """返回标题等于 title 的 Google 帮助文章容器，以排除外部导航和其他页面。"""
    soup = BeautifulSoup(html, "html.parser", from_encoding="utf-8" if isinstance(html, bytes) else None)
    article = soup.select_one("article .article-container")
    heading = article.find("h1") if article else None
    if not heading or _label(heading).casefold() != title.casefold():
        raise CatalogError("无法确认 Google 帮助页标题和正文结构。")
    return article


def _heading(article: Tag, text: str) -> Tag:
    """在正文 article 内定位唯一精确标题 text，结构改动时停止解析。"""
    headings = [node for node in article.find_all("h2") if _label(node).casefold() == text.casefold()]
    if len(headings) != 1:
        raise CatalogError("官方帮助页的目标地区标题不存在或重复。")
    return headings[0]


def _anchored_list(article: Tag, anchor_id: str, title: str, boundary: Tag | None = None) -> Tag:
    """返回指定锚点后的列表块，并按需验证其归属的地区章节 boundary。"""
    anchors = article.find_all("a", id=anchor_id)
    if len(anchors) != 1 or _label(anchors[0]).casefold() != title.casefold():
        raise CatalogError("官方页面的目标名单子章节不存在或标签已更改。")
    anchor = anchors[0]
    if boundary is not None and anchor.find_previous_sibling("h2") is not boundary:
        raise CatalogError("官方页面的目标名单子章节已移出支持地区章节。")
    block = anchor.find_next_sibling()
    if block is None or block.name not in {"div", "ul", "table"}:
        raise CatalogError("官方名单锚点后缺少列表内容。")
    return block


def _entries(block: Tag, minimum: int, *, table: bool = False) -> dict[str, dict[str, str | None]]:
    """读取名单块 block 并检查数量、结构及 ISO 映射，返回地区代码与官方标签。"""
    if table and (not block.find("table") or len(block.find_all("ul")) < 2):
        raise CatalogError("官方名单表格的多列结构不完整。")
    entries: dict[str, dict[str, str | None]] = {}
    for item in block.find_all("li"):
        original = _label(item)
        plain = _WORKSPACE_LABEL.sub("", original)
        code = normalize_country_code(plain)
        # 任何无法归一化的条目都可能影响遗漏判定，整份快照应等待后续刷新。
        if code is None or code in entries:
            raise CatalogError(f"官方名单存在未知或重复地区条目：{original[:120]}")
        entries[code] = {"original": original, "condition": "workspace_only" if plain != original else None}

    # 门槛依据已检查的官方正文规模，代表性地区来自名单不同部分。
    # 页面截断、仅载入部分列或读到语言表时，均拒绝作为完整名单。
    if len(entries) < minimum or not _REQUIRED_CODES.issubset(entries):
        raise CatalogError("官方名单行数或关键地区不足，无法确认完整性。")
    return entries


def _parse_web(html: str | bytes) -> dict:
    """解析 Gemini 网页版，返回精确支持地区章节中的名单。"""
    article = _help_article(html, "Where you can use the Gemini web app")
    section = _heading(article, "Supported countries & territories")
    block = section.find_next_sibling()
    if not block or block.name != "div":
        raise CatalogError("Gemini 网页版缺少目标名单表格。")
    return {"entries": _entries(block, 231, table=True)}


def _parse_mobile(android_html: str | bytes, ios_html: str | bytes) -> dict:
    """分别验证 Android 下载、Android 助理邀请与 iOS 地区，返回组合快照。"""
    android = _help_article(android_html, "Gemini mobile app availability")
    android_section = _heading(android, "Supported countries & territories")
    google_play = _anchored_list(android, "gps_countries", "Where you can download the Gemini app from the Google Play Store", android_section)
    assistant = _anchored_list(android, "gma_countries", "Where you can switch to Gemini through Google Assistant", android_section)
    if "wait for an invitation" not in _label(assistant).casefold():
        raise CatalogError("Android Google 助理使用条件与已知官方结构不符。")

    ios = _help_article(ios_html, "Gemini mobile app availability")
    ios_section = _heading(ios, "Supported countries & territories")
    ios_list = _anchored_list(ios, "gma_countries", "Where you can use Gemini mobile apps", ios_section)
    if "check if you have a plan or license" not in _label(android).casefold() or "check if you have a plan or license" not in _label(ios).casefold():
        raise CatalogError("未能确认 Gemini 手机应用的 Workspace 许可说明。")

    android_entries = _entries(google_play, 180, table=True)
    assistant_entries = _entries(assistant, 200, table=True)
    ios_entries = _entries(ios_list, 200, table=True)
    return {
        "entries": assistant_entries | android_entries | ios_entries,
        "platforms": {"android": android_entries, "android_assistant": assistant_entries, "ios": ios_entries},
        "source_urls": _MOBILE_URLS.copy(),
        "account_requirement": "workspace_license",
        "ios_gradual_rollout": "rolling out gradually on iphones and ipads" in _label(ios).casefold(),
    }


def _parse_ai_pro(html: str | bytes) -> dict:
    """解析 Google AI Pro 订阅名单，避免混入同页的子功能地区列表。"""
    article = _help_article(html, "Get a Google AI Pro membership")
    eligibility = _heading(article, "Eligibility").find_next_sibling()
    if eligibility is None or "sign in with your personal google account" not in _label(eligibility).casefold():
        raise CatalogError("未能确认 Google AI Pro 的个人账号订阅要求。")
    block = _anchored_list(article, "ai_pro_countries", "List of countries & regions where Google AI Pro is supported")
    return {"entries": _entries(block, 150), "account_requirement": "personal_only"}


def _parse_faq(html: str | bytes) -> dict:
    """提取官方 FAQ 的账号地区解释，为相关章节建立版本指纹。"""
    soup = BeautifulSoup(html, "html.parser", from_encoding="utf-8" if isinstance(html, bytes) else None)
    anchor = soup.find(id="associated-country")
    title = anchor.find_next_sibling() if anchor else None
    if title is None or title.name != "h2" or _label(title) != "Why is my account associated with a region?":
        raise CatalogError("未找到官方 FAQ 的账号关联地区说明。")
    paragraphs: list[str] = []
    for sibling in title.find_next_siblings():
        if sibling.name == "h2":
            break
        if sibling.name in {"p", "ol", "h3"}:
            paragraphs.append(_label(sibling))
    if len(paragraphs) < 3 or "Determining the region associated with your account" not in paragraphs:
        raise CatalogError("官方 FAQ 地区关联章节不完整。")
    return {
        "entries": {},
        "explanation": ["Google 使用条款中的关联地区确定服务实体、条款版本及地区特定要求。"],
        "section_hash": hashlib.sha256("\n".join(paragraphs).encode("utf-8")).hexdigest(),
    }


def parse_catalog(product_id: str, documents: dict[str, str | bytes], *, fetched_at: datetime | None = None) -> dict:
    """将产品 product_id 的官方文档 documents 解析为可写入数据库的 JSON 型快照。

    documents 使用 default 存放单页内容，移动端使用 android 和 ios。fetched_at 可注入测试时间。
    仅返回检查完整的快照，遇到未知结构抛出 CatalogError。
    """
    if product_id == "gemini_mobile":
        content = _parse_mobile(documents["android"], documents["ios"])
    else:
        parser = {"gemini_web": _parse_web, "google_ai_pro": _parse_ai_pro, "terms_faq": _parse_faq}[product_id]
        content = parser(documents["default"])

    source_url = PRODUCTS[product_id]["source_url"]
    snapshot = {"product_id": product_id, "source_url": source_url, "complete": True} | content
    # 抓取时间独立保存，相同内容在不同日期仍使用相同版本。
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    snapshot["version_hash"] = hashlib.sha256(encoded).hexdigest()
    snapshot["fetched_at"] = (fetched_at or datetime.now(UTC)).isoformat()
    return snapshot


def fetch_catalog(product_id: str) -> dict:
    """取回指定产品 product_id 的固定官方文档，返回经完整性检查的快照。"""
    urls = _MOBILE_URLS if product_id == "gemini_mobile" else {"default": PRODUCTS[product_id]["source_url"]}
    documents = {name: _read_official_html(url) for name, url in urls.items()}
    return parse_catalog(product_id, documents)


def _entry_state(entry: dict | None, account_type: str) -> tuple[str, str]:
    """用单条名单 entry 及 account_type 判定地区状态，返回枚举和中文原因。"""
    if entry is None:
        return "unsupported", "已确认完整的官方支持地区名单未列入此条款地区。"
    if entry.get("condition") == "workspace_only":
        if account_type == "personal":
            return "unsupported", "官方在此地区仅支持符合条件的 Workspace，个人账号不支持。"
        if account_type == "workspace":
            return "conditional", "官方在此地区仅支持符合条件的 Workspace，需确认组织权限和许可。"
        return "conditional", "官方在此地区仅支持符合条件的 Workspace，请先确认账号类型。"
    if entry.get("condition") not in {None, ""}:
        return "unknown", "该地区带有无法核验的官方限定条件。"
    return "supported", "条款地区已列入官方支持名单。"


def _mobile_state(code: str, account_type: str, snapshot: dict) -> tuple[str, str, dict]:
    """根据同一移动端快照给出 Android 和 iOS 判定，并保留不同平台的原因。"""
    platforms = snapshot.get("platforms", {})
    if not all(platforms.get(name) for name in ("android", "android_assistant", "ios")):
        return "unknown", "移动端资料缺少一个或多个平台的完整名单。", {}

    android_status, android_reason = _entry_state(platforms["android"].get(code), account_type)
    assistant_status, _ = _entry_state(platforms["android_assistant"].get(code), account_type)
    if android_status == "unsupported" and assistant_status in {"supported", "conditional"}:
        android_status, android_reason = "conditional", "官方列入 Android Google 助理入口，需要 Google 发出邀请。"

    ios_status, ios_reason = _entry_state(platforms["ios"].get(code), account_type)
    if ios_status == "supported" and snapshot.get("ios_gradual_rollout"):
        ios_reason += " 官方说明 iOS 应用正在逐步推出。"

    if snapshot.get("account_requirement") == "workspace_license" and account_type == "workspace":
        if android_status == "supported":
            android_status, android_reason = "conditional", "Android 地区已列入，Workspace 需拥有包含 Gemini Apps 的方案或许可。"
        if ios_status == "supported":
            ios_status, ios_reason = "conditional", "iOS 地区已列入，Workspace 需拥有包含 Gemini Apps 的方案或许可。"

    urls = snapshot.get("source_urls", _MOBILE_URLS)
    detail = {
        "android": {"status": android_status, "reason": android_reason, "source_url": urls["android"]},
        "ios": {"status": ios_status, "reason": ios_reason, "source_url": urls["ios"]},
    }
    reason = f"Android：{android_reason} iOS：{ios_reason}"
    if android_status == ios_status:
        return android_status, reason, detail
    if "unknown" in {android_status, ios_status}:
        return "unknown", reason, detail
    return "conditional", reason, detail


def evaluate_support(product_id: str, country_code: str | None, account_type: str, snapshot: dict | None, *, source_available: bool = True) -> dict:
    """用已验证条款地区 country_code 判断 product_id 的支持状态，返回来源和理由。

    snapshot 为此产品的历史快照。source_available 为最近一次刷新状态，刷新失败时使用灰色未知。
    账号类型使用 personal、workspace 或 unknown。参数 country_code 不接收搜索定位或代理地区。
    """
    status = "unknown"
    reason = "关联地区尚未验证或无法识别。"
    detail: dict = {}
    entries = snapshot.get("entries") if snapshot else None
    valid_snapshot = bool(
        source_available and snapshot and snapshot.get("product_id") == product_id
        and snapshot.get("complete") is True and isinstance(entries, dict) and entries
    )
    recognized_code = country_code is not None and normalize_country_code(country_code) == country_code
    if product_id == "terms_faq":
        reason = "Google 官方 FAQ 解释条款关联地区的用途。"
    elif recognized_code and not valid_snapshot:
        reason = "当前无法确认官方支持名单完整或最新，等待成功刷新。"
    elif recognized_code and product_id == "gemini_mobile":
        status, reason, detail = _mobile_state(country_code, account_type, snapshot)
    elif recognized_code:
        status, reason = _entry_state(entries.get(country_code), account_type)
        if status == "supported" and snapshot.get("account_requirement") == "personal_only":
            if account_type == "workspace":
                status, reason = "unsupported", "地区已列入，官方订阅要求使用个人 Google 账号。"
            elif account_type != "personal":
                status, reason = "conditional", "地区已列入，官方订阅要求使用个人 Google 账号，请确认账号类型。"

    return {
        "product_id": product_id,
        "name": PRODUCTS[product_id]["name"],
        "status": status,
        "reason": reason,
        "source_url": PRODUCTS[product_id]["source_url"],
        "fetched_at": snapshot.get("fetched_at") if snapshot else None,
        "version_hash": snapshot.get("version_hash") if snapshot else None,
        "account_type": account_type,
        "platforms": detail,
    }
