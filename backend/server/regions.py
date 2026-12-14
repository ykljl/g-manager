"""将已明确的 Google 地区名称转换为统一代码，保留无法确认的搜索地点。"""

import re  # 标准库 re 提供正则匹配，用于识别港澳台与边界明确的地址组成部分。
import unicodedata  # 标准库 unicodedata 处理全角字形、连字符和带重音的地区名称。
from functools import lru_cache  # 标准库 functools 缓存只读地区索引，避免每次检测重建。

import pycountry  # 第三方 pycountry 提供 ISO 3166-1 地区和 ISO 3166-2 行政区数据。
from babel import Locale  # 第三方 Babel 提供 Unicode CLDR 的中英文地区名称。


# 写法来自 Google 官方列表或常见页面展示。XK 是 CLDR 使用的保留代码。
_PLACE_ALIASES = {
    "Mainland China": "CN", "China Mainland": "CN", "China PRC": "CN",
    "中国大陆": "CN", "中國大陸": "CN", "中国内地": "CN", "中國內地": "CN",
    "中华人民共和国": "CN", "中華人民共和國": "CN",
    "Hong Kong SAR China": "HK", "Hong Kong SAR": "HK", "Hong Kong China": "HK",
    "China Hong Kong": "HK", "香港": "HK", "香港特别行政区": "HK", "香港特別行政區": "HK",
    "中国香港": "HK", "中國香港": "HK", "中国香港特别行政区": "HK", "中國香港特別行政區": "HK",
    "Macao SAR China": "MO", "Macau SAR China": "MO", "Macao SAR": "MO",
    "Macau SAR": "MO", "Macao China": "MO", "Macau China": "MO",
    "China Macao": "MO", "China Macau": "MO", "Macau": "MO", "澳门": "MO", "澳門": "MO",
    "澳门特别行政区": "MO", "澳門特別行政區": "MO", "中国澳门": "MO", "中國澳門": "MO",
    "中国澳门特别行政区": "MO", "中國澳門特別行政區": "MO",
    "Taiwan China": "TW", "China Taiwan": "TW", "Taiwan Province of China": "TW",
    "中国台湾": "TW", "中國臺灣": "TW", "中國台灣": "TW", "臺灣": "TW", "台湾地区": "TW",
    "Antigua & Barbuda": "AG", "Trinidad & Tobago": "TT", "Cape Verde": "CV",
    "Republic of Cyprus": "CY", "Czech Republic": "CZ", "Czechia": "CZ",
    "Democratic Republic of Congo": "CD", "Democratic Republic of the Congo": "CD",
    "Republic of the Congo": "CG", "Congo Brazzaville": "CG", "Congo Kinshasa": "CD",
    "Eswatini": "SZ", "Falkland Islands Islas Malvinas": "FK", "Ivory Coast": "CI",
    "Pitcairn Islands": "PN", "Kosovo": "XK", "科索沃": "XK", "Palestine": "PS", "巴勒斯坦": "PS", "Saint Martin": "MF",
    "St. Martin": "MF", "The Gambia": "GM", "The Bahamas": "BS",
    "Turks and Caicos": "TC", "U.S. Virgin Islands": "VI", "US Virgin Islands": "VI",
    "Vatican City": "VA", "Türkiye": "TR", "Turkey": "TR", "UK": "GB", "U.K.": "GB",
    "U.S.": "US", "U.S.A.": "US", "United States of America": "US",
    "England": "GB", "Scotland": "GB", "Wales": "GB", "Northern Ireland": "GB",
}
_CHINESE_DISPLAY_NAMES = {"CN": "中国大陆", "HK": "香港", "MO": "澳门", "TW": "台湾", "XK": "科索沃"}
_MAINLAND_SUBDIVISIONS = (
    "安徽", "北京", "福建", "甘肃", "甘肅", "广东", "廣東", "广西", "廣西", "贵州", "貴州",
    "海南", "河北", "黑龙江", "黑龍江", "河南", "湖北", "湖南", "内蒙古", "內蒙古", "江苏", "江蘇",
    "江西", "吉林", "辽宁", "遼寧", "宁夏", "寧夏", "青海", "陕西", "陝西", "山东", "山東",
    "上海", "山西", "四川", "天津", "西藏", "新疆", "云南", "雲南", "浙江", "重庆", "重慶",
)
_REGION_SUFFIX = re.compile(r"(?:市|省|自治区|自治區|壮族自治区|壯族自治區|回族自治区|回族自治區|维吾尔自治区|維吾爾自治區)$")
_US_STATE_ZIP = re.compile(r"^([A-Z]{2})\s+\d{5}(?:-\d{4})?$")
_US_STATE_FULL_ZIP = re.compile(r"^(.+?)\s+\d{5}(?:-\d{4})?$")
_US_ZIP_ONLY = re.compile(r"^\d{5}(?:-\d{4})?$")
# 日文地点常连写成“東京都新宿区”。要求完整都道府县名，避免把单个区名或相似字误归到日本。
_JAPAN_PREFECTURE = re.compile(
    r"^(?:日本\s*)?(北海道|東京都|京都府|大阪府|(?:青森|岩手|宮城|秋田|山形|福島|茨城|栃木|群馬|埼玉|千葉|"
    r"神奈川|新潟|富山|石川|福井|山梨|長野|岐阜|静岡|愛知|三重|滋賀|兵庫|奈良|和歌山|鳥取|島根|岡山|"
    r"広島|山口|徳島|香川|愛媛|高知|福岡|佐賀|長崎|熊本|大分|宮崎|鹿児島|沖縄)県)"
)


def _normalize(value: str) -> str:
    """将名称 value 转成索引使用的查找键，返回忽略大小写和标点差异的字符串。"""
    normalized = unicodedata.normalize("NFKD", value).casefold()
    normalized = "".join(character for character in normalized if not unicodedata.combining(character))
    normalized = normalized.replace("&", " and ")
    return " ".join(re.sub(r"[^\w]+", " ", normalized).split())


@lru_cache(maxsize=1)
def _country_index() -> dict[str, str]:
    """生成并缓存地区名称索引，返回中英文名称和 ISO 字母代码的映射。"""
    index: dict[str, str] = {}
    names_by_locale = [Locale.parse(locale).territories for locale in ("en", "zh_Hans", "zh_Hant")]
    for country in pycountry.countries:
        # ISO 名称与常用地区名称可能不同，逐项登记，不进行模糊匹配。
        code = country.alpha_2
        names = [country.alpha_2, country.alpha_3, country.name]
        names.extend(country._fields[key] for key in ("official_name", "common_name") if key in country._fields)
        names.extend(translation.get(code, "") for translation in names_by_locale)
        index.update({_normalize(name): code for name in names if name})

    index.update({_normalize(name): code for name, code in _PLACE_ALIASES.items()})
    index["xk"] = "XK"
    return index


def country_code(value: str | None) -> str | None:
    """将明确的国家或地区名称 value 转成 ISO 3166-1 字母代码；找不到则返回 None。"""
    if value is None:
        return None
    return _country_index().get(_normalize(value))


def country_name_zh(code: str | None) -> str | None:
    """将国家或地区代码 code 转成界面用的简体中文名称；未知值返回 None。"""
    if code is None:
        return None
    code = code.upper()
    return _CHINESE_DISPLAY_NAMES.get(code) or Locale.parse("zh_Hans").territories.get(code)


@lru_cache(maxsize=1)
def _subdivision_index() -> dict[str, tuple[str, str]]:
    """为明确出现的中国大陆行政区和美国州构建查找表，返回地区代码及原名称。"""
    index: dict[str, tuple[str, str]] = {}
    for code in ("US", "CN"):
        for region in pycountry.subdivisions.get(country_code=code) or ():
            # 排除美国属地及其他地区，防止把关岛等单独辖区合并到 US。
            valid_type = {"State", "District"} if code == "US" else {"Province", "Autonomous region", "Municipality"}
            if region.type in valid_type:
                index[_normalize(region.name)] = (code, region.name)

    index.update({_normalize(name): ("CN", name) for name in _MAINLAND_SUBDIVISIONS})
    return index


@lru_cache(maxsize=1)
def _us_state_abbr_index() -> dict[str, str]:
    """为美国 50 个州及哥伦比亚特区构建两位字母缩写到州全称的索引。"""
    index: dict[str, str] = {}
    for region in pycountry.subdivisions.get(country_code="US") or ():
        if region.type in {"State", "District"} and "-" in region.code:
            abbr = region.code.split("-", 1)[1].upper()
            if len(abbr) == 2:
                index[abbr] = region.name
    return index


@lru_cache(maxsize=1)
def _iso_alpha2_codes() -> frozenset[str]:
    """缓存 ISO 3166-1 两位国家代码，避免将 CA/DE/IN/GA 等重叠缩写误判为美国州。"""
    return frozenset(country.alpha_2.upper() for country in pycountry.countries)


@lru_cache(maxsize=1)
def _turkey_province_index() -> dict[str, str]:
    """土耳其地址常以“区/省”（如 Kağıthane/İstanbul）呈现，单独建立省级精确索引。"""
    index: dict[str, str] = {}
    for region in pycountry.subdivisions.get(country_code="TR") or ():
        if region.type == "Province":
            index[_normalize(region.name)] = region.name
    return index


def search_location_region(value: str | None) -> tuple[str | None, str | None]:
    """从搜索地点 value 提取可证实的国家和州省，以 (国家代码, 州省) 返回。

    只识别明确的国家名称、已知行政区及明确的中式地址组合。未知地点原文由调用方另存。
    """
    if not value:
        return None, None
    # 先标准化全角逗号，再按地址层级取尾部字段，避免把名为 China 的城市标成中国大陆。
    original = unicodedata.normalize("NFKC", value).strip()
    parts = [part.strip() for part in re.split("[,、]", original) if part.strip()]
    if not parts:
        return None, None

    tail = parts[-1]
    code = country_code(tail)
    subdivision = _subdivision_index().get(_normalize(_REGION_SUFFIX.sub("", tail)))

    # Georgia 同时是国家和美国州。没有显式国家时保留不确定状态。
    if _normalize(tail) == "georgia":
        return None, None

    if code and re.fullmatch(r"[A-Za-z]{2,3}", tail) and tail not in {"US", "USA", "CN", "CHN", "HK", "MO", "TW", "UK"}:
        # 裸缩写可能是州名、地名或国家代码，本处只承认稳定无歧义的值。
        code = None

    if code == "CN" and len(parts) > 1:
        territory = country_code(parts[-2])
        if territory in {"HK", "MO", "TW"}:
            return territory, None

    if code:
        region = parts[-2] if len(parts) > 1 else None
        if code == "US" and region and region in _us_state_abbr_index():
            return code, _us_state_abbr_index()[region]
        explicit_subdivision = _subdivision_index().get(_normalize(_REGION_SUFFIX.sub("", region or "")))
        return code, region if explicit_subdivision and explicit_subdivision[0] == code else None
    if subdivision:
        return subdivision[0], tail
    if state_zip := _US_STATE_ZIP.fullmatch(tail):
        state_name = _us_state_abbr_index().get(state_zip.group(1))
        if state_name:
            return "US", state_name
    if full_zip := _US_STATE_FULL_ZIP.fullmatch(tail):
        matched = _subdivision_index().get(_normalize(full_zip.group(1)))
        if matched and matched[0] == "US":
            return "US", matched[1]
    if len(parts) >= 2 and re.fullmatch(r"[A-Z]{2}", tail) and tail in _us_state_abbr_index():
        if _US_ZIP_ONLY.fullmatch(parts[0]) or tail not in _iso_alpha2_codes():
            return "US", _us_state_abbr_index()[tail]
    if prefecture := _JAPAN_PREFECTURE.match(tail):
        return "JP", prefecture.group(1)

    # 土耳其地址常见格式：“34400, Gürsel, Kağıthane/İstanbul”，斜杠右侧为省级行政区。
    if "/" in tail:
        district, _, province = tail.rpartition("/")
        if district.strip() and province.strip():
            matched_province = _turkey_province_index().get(_normalize(province))
            if matched_province:
                return "TR", matched_province

    # 紧凑的中式地址只接受已知省级前缀，特殊行政区优先独立判定。
    for prefixes, territory in ((
        ("中国香港", "中國香港", "香港"), "HK"
    ), (("中国澳门", "中國澳門", "澳门", "澳門"), "MO"), (("中国台湾", "中國臺灣", "中國台灣", "台湾", "台灣", "臺灣"), "TW")):
        if any(tail.startswith(prefix) for prefix in prefixes):
            return territory, None

    for name in _MAINLAND_SUBDIVISIONS:
        if re.match(rf"^(?:中国|中國)?{name}(?:省|市|自治区|自治區|壮族自治区|壯族自治區|回族自治区|回族自治區|维吾尔自治区|維吾爾自治區)", tail):
            return "CN", name

    return None, None
