"""离线验证官方名单结构、地区归一化及产品判定；样本使用模拟页面。"""

import json  # 标准库 json 构造模拟 GitHub Releases 接口响应体。
import unittest  # 标准库 unittest 运行各项离线断言，无需浏览器或网络。
from datetime import UTC, datetime  # 标准库 datetime 注入固定测试时间来验证版本稳定性。
from html import escape  # 标准库 html 安全写入模拟地区名称中的字符。
from unittest.mock import patch  # 标准库 unittest.mock 用网络失败替代真实请求。
from urllib.error import URLError  # 标准库 urllib.error 构造离线连接异常。

import pycountry  # 第三方 pycountry 为模拟完整 HTML 提供 ISO 地区名填充数据。

from server import version as app_version  # 项目版本模块：测试版本比较与 GitHub 更新检查。
from server.catalog import CatalogError, evaluate_support, fetch_catalog, parse_catalog  # 项目官方名单模块是测试对象。
from server.regions import country_code, country_name_zh, search_location_region  # 项目地区模块统一中英文地区名称。


def _sample_names(*omit: str) -> list[str]:
    """构建模拟名单名称，omit 用于指定刻意缺少的地区；列表仅供测试使用。"""
    return [country.name for country in pycountry.countries if country.alpha_2 not in omit]


def _items(names: list[str]) -> str:
    """将模拟地区 names 渲染为列表，让测试覆盖真实程序读取的 HTML 层次。"""
    return "<ul>" + "".join(f"<li>{escape(name)}</li>" for name in names) + "</ul>"


def _table(names: list[str]) -> str:
    """将 names 分成两栏，返回模仿 Google 帮助正文结构的名单表格。"""
    midpoint = len(names) // 2
    return f'<div><table><tr><td>{_items(names[:midpoint])}</td><td>{_items(names[midpoint:])}</td></tr></table></div>'


def _article(title: str, content: str) -> str:
    """用模拟帮助页正文包装 content，并在正文外加相似标题以测试解析范围。"""
    return f'<nav><h2>Supported countries &amp; territories</h2><ul><li>Unrelated</li></ul></nav><article><section class="article-container"><h1>{title}</h1><div class="cc">{content}</div></section></article>'


def _web(names: list[str]) -> str:
    """生成包含语言表和地区表的模拟 Gemini 网页版页面。"""
    return _article(
        "Where you can use the Gemini web app",
        f'<h2>Supported languages</h2>{_table(["English", "Japanese"])}<h2>Supported countries &amp; territories</h2>{_table(names)}',
    )


class RegionTests(unittest.TestCase):
    """验证服务条款地区和搜索估算地区各自使用的精确规则。"""

    def test_normalizes_iso_and_google_display_names(self):
        """中英文地区、官方特殊拼法和 ISO 代码应归为相同地区。"""
        for value, code in {"日本": "JP", "Japan": "JP", "JPN": "JP", "Türkiye": "TR", "巴勒斯坦": "PS", "Kosovo": "XK"}.items():
            with self.subTest(value=value):
                self.assertEqual(country_code(value), code)
        self.assertEqual(country_name_zh("JP"), "日本")
        self.assertIsNone(country_code("未知国家"))

    def test_search_uses_explicit_location_components(self):
        """可识别 Oregon 和明确中国大陆地址，歧义地点保持未知。"""
        self.assertEqual(search_location_region("Tillamook, Oregon"), ("US", "Oregon"))
        self.assertEqual(search_location_region("中国大陆"), ("CN", None))
        self.assertEqual(search_location_region("中国北京市朝阳区"), ("CN", "北京"))
        self.assertEqual(search_location_region("新宿区、東京都"), ("JP", "東京都"))
        self.assertEqual(search_location_region("大阪府大阪市"), ("JP", "大阪府"))
        self.assertEqual(search_location_region("新宿区"), (None, None))
        self.assertEqual(search_location_region("China, Texas"), ("US", "Texas"))
        self.assertEqual(search_location_region("Georgia"), (None, None))
        self.assertEqual(search_location_region("An unexplained point"), (None, None))

    def test_us_state_abbreviations_and_zip_formats(self):
        """可识别带美国邮编或无歧义州缩写的美区位置，并拒绝歧义裸缩写。"""
        self.assertEqual(search_location_region("Jordan Valley, OR 97910"), ("US", "Oregon"))
        self.assertEqual(search_location_region("Los Angeles, CA 90001-1234"), ("US", "California"))
        self.assertEqual(search_location_region("97910, Jordan Valley, OR"), ("US", "Oregon"))
        self.assertEqual(search_location_region("90001, Los Angeles, CA"), ("US", "California"))
        self.assertEqual(search_location_region("Jordan Valley, Oregon 97910"), ("US", "Oregon"))
        self.assertEqual(search_location_region("Jordan Valley, OR"), ("US", "Oregon"))
        self.assertEqual(search_location_region("Jordan Valley, OR, USA"), ("US", "Oregon"))
        self.assertEqual(search_location_region("Toronto, CA"), (None, None))
        self.assertEqual(search_location_region("OR"), (None, None))

    def test_territories_are_distinct_from_mainland_china(self):
        """港澳台标签带有 China 或「中国」时仍保留各自地区代码。"""
        examples = {
            "中国香港特别行政区": "HK", "香港， 中国": "HK", "Hong Kong SAR China": "HK",
            "Macau, China": "MO", "澳門特別行政區": "MO", "中国澳门氹仔": "MO",
            "Taipei, Taiwan, China": "TW", "台灣": "TW", "中国台湾": "TW",
        }
        for value, code in examples.items():
            with self.subTest(value=value):
                self.assertEqual(search_location_region(value)[0], code)


class CatalogTests(unittest.TestCase):
    """用脱敏的模拟 HTML 验证产品名单、来源、版本和状态转换。"""

    def test_web_workspace_requirement(self):
        """完整网页名单中的 Workspace 限定要对三种账号类型给出不同解释。"""
        html = _web(_sample_names("CN", "AQ") + ["Mainland China (Workspace only)"])
        snapshot = parse_catalog("gemini_web", {"default": html})
        self.assertEqual(snapshot["entries"]["CN"]["original"], "Mainland China (Workspace only)")
        for account_type, status in {"personal": "unsupported", "workspace": "conditional", "unknown": "conditional"}.items():
            with self.subTest(account_type=account_type):
                result = evaluate_support("gemini_web", "CN", account_type, snapshot)
                self.assertEqual(result["status"], status)
                self.assertIn("Workspace", result["reason"])
                self.assertEqual(result["source_url"], snapshot["source_url"])
        self.assertEqual(evaluate_support("gemini_web", "AQ", "personal", snapshot)["status"], "unsupported")

    def test_partial_and_ambiguous_text_are_refused(self):
        """名单截断或含未知条目时应报告失败，不能让调用方根据缺失行标红。"""
        samples = [
            ["Japan", "United States", "Brazil", "Germany", "Zimbabwe"],
            _sample_names() + ["A made-up country"],
            _sample_names() + ["Türkiye"],
        ]
        for names in samples:
            with self.subTest(count=len(names)):
                with self.assertRaises(CatalogError):
                    parse_catalog("gemini_web", {"default": _web(names)})

    def test_failure_status_is_unknown_even_with_historical_snapshot(self):
        """源站失败时上一次有效快照仍可提供来源和时间，当次判定显示未知。"""
        good = parse_catalog("gemini_web", {"default": _web(_sample_names("CN"))})
        with patch("server.catalog._read_official_html", side_effect=CatalogError("模拟网络失败")):
            with self.assertRaises(CatalogError):
                fetch_catalog("gemini_web")
        result = evaluate_support("gemini_web", "CN", "personal", good, source_available=False)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["version_hash"], good["version_hash"])
        self.assertEqual(evaluate_support("gemini_web", "JP", "personal", None)["status"], "unknown")
        self.assertEqual(evaluate_support("gemini_web", "ZZ", "personal", good)["status"], "unknown")
        self.assertEqual(evaluate_support("google_ai_pro", "JP", "personal", good)["status"], "unknown")

    def test_version_changes_only_with_content(self):
        """不同抓取时间只改变时间，有效地区增删才改变内容指纹。"""
        names = _sample_names()
        document = {"default": _web(names)}
        initial = parse_catalog("gemini_web", document, fetched_at=datetime(2026, 12, 1, tzinfo=UTC))
        later = parse_catalog("gemini_web", document, fetched_at=datetime(2026, 12, 2, tzinfo=UTC))
        changed = parse_catalog("gemini_web", {"default": _web(_sample_names("AQ"))})
        self.assertEqual(initial["version_hash"], later["version_hash"])
        self.assertNotEqual(initial["fetched_at"], later["fetched_at"])
        self.assertNotEqual(initial["version_hash"], changed["version_hash"])

    def test_ai_pro_applies_consumer_subscription_eligibility(self):
        """AI Pro 订阅读取自己的地区名单，并将个人账号要求纳入判定。"""
        html = _article("Get a Google AI Pro membership", (
            '<h2>Eligibility</h2><ul><li>Sign in with your personal Google Account.</li></ul>'
            '<a id="ai_pro_countries">List of countries &amp; regions where Google AI Pro is supported</a>'
            f'<div>{_items(_sample_names("CN"))}</div>'
            '<h2>Other benefits</h2><ul><li>Other feature data</li></ul>'
        ))
        snapshot = parse_catalog("google_ai_pro", {"default": html})
        self.assertEqual(evaluate_support("google_ai_pro", "JP", "personal", snapshot)["status"], "supported")
        self.assertEqual(evaluate_support("google_ai_pro", "JP", "workspace", snapshot)["status"], "unsupported")
        self.assertEqual(evaluate_support("google_ai_pro", "JP", "unknown", snapshot)["status"], "conditional")

    def test_mobile_uses_independent_platform_lists(self):
        """单平台支持、Android 邀请制和 Workspace 许可证应各自保留原因。"""
        preface = '<p>Check if you have a plan or license.</p><h2>Supported countries &amp; territories</h2>'
        android = _article("Gemini mobile app availability", (
            f'{preface}<a id="gps_countries">Where you can download the Gemini app from the Google Play Store</a>'
            f'{_table(_sample_names("CN", "GU"))}'
            '<a id="gma_countries">Where you can switch to Gemini through Google Assistant</a>'
            f'<div><p>Wait for an invitation.</p>{_table(_sample_names("CN"))}</div>'
        ))
        ios = _article("Gemini mobile app availability", (
            f'{preface}<p>Rolling out gradually on iPhones and iPads.</p>'
            f'<a id="gma_countries">Where you can use Gemini mobile apps</a>{_table(_sample_names("CN", "HK"))}'
        ))
        snapshot = parse_catalog("gemini_mobile", {"android": android, "ios": ios})
        for code, expected in {"HK": ("supported", "unsupported"), "GU": ("conditional", "supported")}.items():
            with self.subTest(code=code):
                result = evaluate_support("gemini_mobile", code, "personal", snapshot)
                self.assertEqual(result["status"], "conditional")
                self.assertEqual((result["platforms"]["android"]["status"], result["platforms"]["ios"]["status"]), expected)
        self.assertEqual(evaluate_support("gemini_mobile", "JP", "workspace", snapshot)["status"], "conditional")
        with self.assertRaises(CatalogError):
            parse_catalog("gemini_mobile", {"android": android, "ios": android})

    def test_faq_has_versioned_source_without_eligibility_list(self):
        """条款地区说明有可追溯的章节版本，且空表不会判定产品不支持。"""
        html = ('<div id="associated-country"></div><h2>Why is my account associated with a region?</h2>'
                '<p>Test explanatory paragraph.</p><h3>Determining the region associated with your account</h3>'
                '<p>Test evidence.</p><h2>Other section</h2>')
        snapshot = parse_catalog("terms_faq", {"default": html})
        self.assertIn("#associated-country", snapshot["source_url"])
        self.assertTrue(snapshot["version_hash"])
        self.assertEqual(snapshot["entries"], {})
        self.assertEqual(evaluate_support("terms_faq", "JP", "personal", snapshot)["status"], "unknown")


class VersionUpdateTests(unittest.TestCase):
    """离线验证语义化版本号解析、GitHub API/跳转回退与错误降级。"""

    def setUp(self):
        app_version._update_cache = None

    def test_parse_semver(self):
        self.assertEqual(app_version.parse_semver("v0.5.15"), (0, 5, 15))
        self.assertEqual(app_version.parse_semver("1.2.3"), (1, 2, 3))
        self.assertIsNone(app_version.parse_semver("v1.2.3-beta"))
        self.assertIsNone(app_version.parse_semver("invalid"))

    def test_check_latest_release_api_newer_and_same(self):
        newer_body = json.dumps({
            "tag_name": "v9.9.9",
            "name": "G Manager v9.9.9",
            "html_url": "https://github.com/ykljl/g-manager/releases/tag/v9.9.9",
            "body": "修复列表",
            "published_at": "2026-12-14T07:00:00Z",
            "draft": False,
            "prerelease": False,
        }).encode("utf-8")
        with patch("server.version._http_get", return_value=(200, {}, newer_body)):
            result = app_version.check_latest_release(force=True)
        self.assertTrue(result["has_update"])
        self.assertEqual(result["latest_version"], "9.9.9")
        self.assertEqual(result["notes"], "修复列表")
        self.assertIsNone(result["error"])

        same_body = json.dumps({
            "tag_name": f"v{app_version.APP_VERSION}",
            "html_url": "https://github.com/ykljl/g-manager/releases/latest",
            "draft": False,
            "prerelease": False,
        }).encode("utf-8")
        with patch("server.version._http_get", return_value=(200, {}, same_body)):
            same = app_version.check_latest_release(force=True)
        self.assertFalse(same["has_update"])
        self.assertEqual(same["latest_version"], app_version.APP_VERSION)

    def test_check_latest_release_rate_limit_fallback_and_network_error(self):
        with patch(
            "server.version._http_get",
            side_effect=[
                (403, {}, b""),
                (302, {"location": "https://github.com/ykljl/g-manager/releases/tag/v9.9.8"}, b""),
            ],
        ):
            fallback = app_version.check_latest_release(force=True)
        self.assertTrue(fallback["has_update"])
        self.assertEqual(fallback["latest_version"], "9.9.8")
        self.assertEqual(fallback["release_url"], "https://github.com/ykljl/g-manager/releases/tag/v9.9.8")

        with patch("server.version._http_get", side_effect=URLError("offline")):
            failed = app_version.check_latest_release(force=True)
        self.assertFalse(failed["has_update"])
        self.assertIsNone(failed["latest_version"])
        self.assertTrue(failed["error"])
