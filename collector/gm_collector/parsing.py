"""仅处理可验证的 Google 页面标签，做不到时返回 None。"""

from __future__ import annotations

from datetime import date, datetime, timezone  # 标准库。统一保存精确的 UTC 查询时间和 ISO 生效日期。
from hashlib import sha256  # 标准库。与后台提交的摘要比较，避免在任务元数据中暴露邮箱。
from hmac import compare_digest  # 标准库。以恒定时间对比摘要。
import re  # 标准库。处理有明确边界的邮箱、界面标签和日期格式。
import unicodedata  # 标准库。规范化不同宽度与空白的地名表示。

# 要求返回该账号按钮里唯一、完整的邮箱。业务账户可使用私有邮件域名。
EMAIL = re.compile(r"[\w.!#$%&'*+/=?^_{|}~-]+@(?:[\w-]+\.)+[\w-]+", re.UNICODE)
EMAIL_REDACTION = re.compile(r"[\w.!#$%&'*+/=?^_{|}~-]+@[\w.-]+", re.UNICODE)
TERMS_COUNTRY = re.compile(r"^(?:Country version|国家\s*[/／]\s*地区版本)\s*[:：]\s*(.*)$", re.IGNORECASE)
DATE_LABEL = re.compile(r"^(?:Effective(?:\s+date)?\s*[:：]?\s*|生效日期\s*[:：]\s*|自\s*(?=\d))", re.IGNORECASE)
DATE_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}\b")
DATE_ZH = re.compile(r"^(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
DATE_EN = re.compile(r"^([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})\b")
LOCATION = re.compile(
    r"^(?:Your (?:estimated |approximate )?location|Estimated location|您的(?:预估|估算|大致|大概)?位置|您估计所在的位置)"
    r"(?:\s*[:：]\s*(.*))?$",
    re.IGNORECASE,
)
# Google 的定位栏、弹窗标题和按钮各自使用不同的无障碍名称，按完整文案匹配。
AREA_SELECTOR = re.compile(
    r"^(?:地域を選択|选择(?:地区|区域|位置)|選擇(?:地區|區域|位置)|(?:Choose|Select) (?:an? )?(?:area|location))$",
    re.IGNORECASE,
)
DETAIL_CONTROL = re.compile(
    r"^(?:About (?:your|this) location|How (?:(?:your )?location is used|we use your location)|"
    r"关于您的位置|关于此位置|了解您的位置|如何使用您的位置信息|您的位置信息的使用方式|"
    r"この場所について|現在地情報の使用方法)$", re.IGNORECASE,
)
LOCATION_ACTION = re.compile(
    r"^(?:Update location|Use precise location|更新(?:您的)?位置|使用精确位置|使用确切位置|"
    r"正確な現在地を使用|現在地を更新|詳細)$", re.IGNORECASE,
)
LOCATION_SOURCE = re.compile(
    r"^(?:Location source|Source of your location|Source|位置来源|定位依据|位置依据|ソース)\s*[:：]\s*(.*)$",
    re.IGNORECASE,
)

# 键表示 Google 实际显示的原文。国际化变体仍按来源类型分别解释。
SOURCES = {
    "based on your past activity": "根据过去的 Google 活动",
    "from your past activity": "根据过去的 Google 活动",
    "from your internet address": "根据互联网 IP 地址",
    "from your ip address": "根据互联网 IP 地址",
    "based on your ip address": "根据互联网 IP 地址",
    "based on your internet address": "根据互联网 IP 地址",
    "from your general area": "根据大致区域",
    "based on your general area": "根据大致区域",
    "根据您的 ip 地址": "根据互联网 IP 地址",
    "ip アドレスに基づく情報": "根据互联网 IP 地址",
    "ipアドレスに基づく情報": "根据互联网 IP 地址",
    "あなたの ip アドレス": "根据互联网 IP 地址",
    "あなたの ipアドレス": "根据互联网 IP 地址",
    "インターネット アドレスから": "根据互联网 IP 地址",
    "インターネットアドレスから": "根据互联网 IP 地址",
    "ip アドレスから": "根据互联网 IP 地址",
    "ipアドレスから": "根据互联网 IP 地址",
    "デバイスの位置情報": "根据设备位置",
    "過去のアクティビティに基づく情報": "根据过去的 Google 活动",
    "過去のアクティビティから": "根据过去的 Google 活动",
    "保存した場所（自宅）に基づく情報": "根据已保存的家庭地址",
    "保存した場所（職場）に基づく情報": "根据已保存的工作地址",
    "自宅に基づく情報": "根据已保存的家庭地址",
    "職場に基づく情報": "根据已保存的工作地址",
    "from your device": "根据设备位置",
    "based on your device": "根据设备位置",
    "based on your places (home)": "根据已保存的家庭地址",
    "based on your places (work)": "根据已保存的工作地址",
    "from your places (home)": "根据已保存的家庭地址",
    "from your places (work)": "根据已保存的工作地址",
    "根据您过去的活动": "根据过去的 Google 活动",
    "根据您的过去活动": "根据过去的 Google 活动",
    "根据您的互联网地址": "根据互联网 IP 地址",
    "来自您的互联网地址": "根据互联网 IP 地址",
    "来自您的设备": "根据设备位置",
    "根据您的地点（家）": "根据已保存的家庭地址",
    "根据您的地点（单位）": "根据已保存的工作地址",
}

# 采用固定公历月份表，避免中文 Windows 区域设置影响英文月份解析。
MONTHS = {month: index for index, month in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"), 1
)}


def utc_now() -> str:
    """返回当前 UTC 时间的 ISO 字符串，供接口和历史记录使用。"""
    return datetime.now(timezone.utc).isoformat()


def normalize(text: str) -> str:
    """折叠不换行空格和多个空白，得到界面内容的一行表示。"""
    return " ".join(text.split())


def is_shareable(text: str, *, limit: int = 220) -> bool:
    """在提取和截图前屏蔽邮箱、URL、长令牌及异常超长内容。"""
    return (
        0 < len(text) <= limit
        and not EMAIL_REDACTION.search(text)
        and not re.search(r"(?:https?://|oauth|sessionid|bearer\s+|[A-Za-z0-9_-]{35,})", text, re.IGNORECASE)
    )


def email_status(labels: list[str], digest: str) -> str:
    """比较可见账号头像的唯一完整邮箱。返回 verified、mismatch 或 unknown。"""
    emails = {mail.strip().casefold() for label in labels for mail in EMAIL.findall(label)}
    if len(emails) != 1 or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return "unknown"
    candidate = next(iter(emails))
    return "verified" if compare_digest(sha256(candidate.encode("utf-8")).hexdigest(), digest) else "mismatch"


def effective_date(line: str) -> str | None:
    """解析 Google 标明的条款生效日期，支持中文、英文和 ISO 写法。"""
    line = normalize(line)
    label = DATE_LABEL.match(line)
    if label is None:
        return None
    tail = normalize(line[label.end():])
    try:
        if match := DATE_ZH.match(tail):
            year, month, day = map(int, match.groups())
            return date(year, month, day).isoformat()
        if match := DATE_EN.match(tail):
            month_name, day, year = match.groups()
            return date(int(year), MONTHS[month_name.casefold()], int(day)).isoformat()
        if match := DATE_ISO.match(tail):
            return date.fromisoformat(match.group()).isoformat()
    except (ValueError, KeyError):
        return None
    return None


def terms_country(line: str) -> str | None:
    """从完整条款地区标签取出地区文本，避免把正文里的城市或公司地址当作地区。"""
    match = TERMS_COUNTRY.fullmatch(normalize(line))
    if not match:
        return None
    value = match.group(1).strip()
    return value if is_shareable(value, limit=120) and not re.search(r"[<>{}|:/]", value) else None


def source_line(line: str, *, trusted_slot: bool = False) -> tuple[str, str] | None:
    """返回 Google 原文和中文解释。只在明确的详情来源位置接受未知原文。"""
    value = normalize(line).strip(" .·-–—。")
    explicit = LOCATION_SOURCE.fullmatch(value)
    if explicit:
        value = explicit.group(1)
    if not is_shareable(value):
        return None
    translation = SOURCES.get(value.casefold())
    if translation:
        return value, translation
    if explicit or (trusted_slot and re.match(r"^(?:Based on\b|From\b|根据|来自)", value, re.IGNORECASE)):
        return value, "未知"
    return None


def location_value(line: str) -> str | None:
    """校验候选估算地点字段。明确的来源标签或帮助控件文字不能成为地点。"""
    value = normalize(line).strip(" .·–—。")
    # 地区名可用斜杠连接行政区，例如“卡德柯伊/伊斯坦布尔”。仅忽略文字之间的单个分隔符。
    checked = re.sub(r"(?<=[^\W\d_])\s*[/／]\s*(?=[^\W\d_])", "", value)
    if (
        not is_shareable(value, limit=180) or LOCATION.fullmatch(value) or AREA_SELECTOR.fullmatch(value)
        or DETAIL_CONTROL.fullmatch(value) or LOCATION_ACTION.fullmatch(value) or source_line(value, trusted_slot=True)
        or re.search(r"[<>{}|:/／?\\]", checked)
        or re.search(r"\b[\w-]+(?:\.[\w-]+)+\s*[/／]", value)
        or not any(character.isalpha() for character in value)
    ):
        return None
    return value


_US_STATE_ABBR_TO_NAME = {
    "al": "alabama", "ak": "alaska", "az": "arizona", "ar": "arkansas", "ca": "california",
    "co": "colorado", "ct": "connecticut", "de": "delaware", "fl": "florida", "ga": "georgia",
    "hi": "hawaii", "id": "idaho", "il": "illinois", "in": "indiana", "ia": "iowa",
    "ks": "kansas", "ky": "kentucky", "la": "louisiana", "me": "maine", "md": "maryland",
    "ma": "massachusetts", "mi": "michigan", "mn": "minnesota", "ms": "mississippi", "mo": "missouri",
    "mt": "montana", "ne": "nebraska", "nv": "nevada", "nh": "new hampshire", "nj": "new jersey",
    "nm": "new mexico", "ny": "new york", "nc": "north carolina", "nd": "north dakota", "oh": "ohio",
    "ok": "oklahoma", "or": "oregon", "pa": "pennsylvania", "ri": "rhode island", "sc": "south carolina",
    "sd": "south dakota", "tn": "tennessee", "tx": "texas", "ut": "utah", "vt": "vermont",
    "va": "virginia", "wa": "washington", "wv": "west virginia", "wi": "wisconsin", "wy": "wyoming",
    "dc": "district of columbia",
}
_US_STATE_NAMES = frozenset(_US_STATE_ABBR_TO_NAME.values())
_US_COUNTRY_LABELS = frozenset({"us", "usa", "u.s.", "u.s.a.", "united states", "united states of america"})
_ZIP_OR_DIGITS = re.compile(r"^(?:\d{5}(?:-\d{4})?|\d+)$")
_US_ZIP5 = re.compile(r"\b(\d{5})(?:-\d{4})?\b")


def _place_segments(text: str) -> list[str]:
    """将地点拆分为去掉邮编/美国后缀并将末尾两位州缩写展开为全称的段列表。"""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    segments: list[str] = []
    for raw_part in re.split(r"[,、]", normalized):
        tokens = [tok for tok in raw_part.split() if not _ZIP_OR_DIGITS.fullmatch(tok)]
        if tokens:
            segments.append(" ".join(tokens))
    while len(segments) > 1 and segments[-1] in _US_COUNTRY_LABELS:
        segments.pop()
    if segments and segments[-1] in _US_STATE_ABBR_TO_NAME:
        segments[-1] = _US_STATE_ABBR_TO_NAME[segments[-1]]
    return segments


def _place_signature(text: str) -> list[str]:
    """将地点原文规范为可跨卡片与页脚格式比对的词元列表。"""
    return [tok for seg in _place_segments(text) for tok in seg.split()]


def same_location_place(left: str | None, right: str | None) -> bool:
    """比较搜索栏与页脚/弹窗地点是否指代同一位置（兼容邮编位置与州名缩写差异）。"""
    if not left or not right:
        return False
    if re.sub(r"\s+", "", left).casefold() == re.sub(r"\s+", "", right).casefold():
        return True
    segs_left = _place_segments(left)
    segs_right = _place_segments(right)
    sig_left = [tok for seg in segs_left for tok in seg.split()]
    sig_right = [tok for seg in segs_right for tok in seg.split()]
    if bool(sig_left) and sig_left == sig_right:
        return True
    zips_left = set(_US_ZIP5.findall(unicodedata.normalize("NFKC", left)))
    zips_right = set(_US_ZIP5.findall(unicodedata.normalize("NFKC", right)))
    if zips_left and zips_left == zips_right:
        state_left = segs_left[-1] if segs_left and segs_left[-1] in _US_STATE_NAMES else None
        state_right = segs_right[-1] if segs_right and segs_right[-1] in _US_STATE_NAMES else None
        if (
            (state_left is None or state_right is None or state_left == state_right)
            and (not segs_left or not segs_right or segs_left[-1] == segs_right[-1])
        ):
            return True
    return False
