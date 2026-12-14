"""使用合成、脱敏样本验证解析、账号识别、证据截图及代理安全边界。"""

from __future__ import annotations

from base64 import b64decode  # 标准库。按真实 API 数据验证 PNG 截图。
from hashlib import sha256  # 标准库。生成测试用占位邮箱摘要。
from io import BytesIO  # 标准库。直接打开内存中的 PNG。
from pathlib import Path  # 标准库。定位测试 HTML，避免访问真实账号。
import socket  # 标准库。模拟代理 DNS 失败类型。
import unittest  # 标准库。提供独立测试入口。
from unittest.mock import patch  # 标准库。隔离真实系统、网络和浏览器账户。

from PIL import Image  # 第三方 Pillow。验证云端接收的 PNG 可解码。
from playwright.sync_api import sync_playwright  # 第三方 Playwright。使用临时 Chromium 上下文渲染样本。

from gm_collector.browser import local_cdp_url
from gm_collector.google import read_search, read_terms, screenshot_fragment, verify_account
from gm_collector.parsing import (
    effective_date, email_status, location_value, same_location_place, source_line, terms_country,
)
from gm_collector.proxy import SocksProtocolError, check_proxy, parse_trace, probe_proxy
from gm_collector.settings import CollectorError, ProxySettings, Settings, validate_endpoint
from gm_collector.worker import perform

FIXTURES = Path(__file__).parent / "fixtures"
DIGEST = sha256(b"fixture@example.invalid").hexdigest()


def fixture_settings(proxies: dict | None = None) -> Settings:
    """返回不调用真正网络和不启动用户浏览器的基础测试设置。"""
    return Settings("http://127.0.0.1:8000", "test", 15, False, {}, "http://127.0.0.1:50325", frozenset(), proxies or {})


class ParsingTests(unittest.TestCase):
    """输入已标记的页面文本，检验不同定位依据及条款日期。"""

    def test_location_sources_remain_distinct(self):
        """历史活动、IP、设备、家庭和单位地址分别有确定翻译。"""
        pairs = (
            ("Based on your past activity", "根据过去的 Google 活动"),
            ("From your internet address", "根据互联网 IP 地址"),
            ("From your device", "根据设备位置"),
            ("Based on your places (Home)", "根据已保存的家庭地址"),
            ("Based on your places (Work)", "根据已保存的工作地址"),
        )
        for original, chinese in pairs:
            with self.subTest(label=original):
                self.assertEqual(source_line(original), (original, chinese))

    def test_unknown_source_only_in_explicit_context(self):
        """未知来源由明确标签提供时保留原文，普通正文保持未知。"""
        self.assertIsNone(source_line("According to browser details"))
        self.assertEqual(
            source_line("Source: According to browser details"), ("According to browser details", "未知"),
        )
        self.assertIsNone(source_line("Source: account@example.invalid"))

    def test_chinese_and_english_terms(self):
        """标签匹配含中英文变体的地区和日期，日期合法性由标准库检查。"""
        self.assertEqual(terms_country("国家/地区版本：  日本"), "日本")
        self.assertEqual(terms_country("Country version: Japan"), "Japan")
        self.assertEqual(effective_date("生效日期：2026年7月30日 | 下载"), "2026-07-30")
        self.assertEqual(effective_date(" Effective  July 30, 2026"), "2026-07-30")
        self.assertIsNone(effective_date("Effective February 30, 2026"))

    def test_account_digest_detects_missing_or_mismatched_identity(self):
        """同一账户的大小写归一化，多个邮箱或错配的账户必须停下。"""
        self.assertEqual(email_status(["Google Account: Test (FIXTURE@example.invalid)"], DIGEST), "verified")
        self.assertEqual(email_status(["other@example.invalid"], DIGEST), "mismatch")
        self.assertEqual(email_status(["fixture@example.invalid", "other@example.invalid"], DIGEST), "unknown")

    def test_same_location_place_matches_us_formats(self):
        """卡片邮编地点与页脚州缩写/全称格式一致时判定为同一地点。"""
        self.assertTrue(same_location_place("Jordan Valley, OR 97910", "97910, Jordan Valley, OR"))
        self.assertTrue(same_location_place("Jordan Valley, OR 97910", "Jordan Valley, OR"))
        self.assertTrue(same_location_place("Jordan Valley, OR 97910", "Jordan Valley, Oregon"))
        self.assertTrue(same_location_place("Jordan Valley, OR 97910", "Jordan Valley, Oregon, USA"))
        self.assertTrue(same_location_place("Jordan Valley, OR 97910", "97910, Oregon"))
        self.assertFalse(same_location_place("Jordan Valley, OR 97910", "97910, Washington"))
        self.assertFalse(same_location_place("大阪府大阪市", "東京都新宿区"))
        self.assertFalse(same_location_place("Phoenix, AZ 85001", "Jordan Valley, OR 97910"))
        self.assertFalse(same_location_place("Portland, OR", "Portland, ME"))


class AdapterSecurityTests(unittest.TestCase):
    def test_socks_malformed_reply_returns_diagnostic(self):
        """代理握手截断时返回明确网络故障，避免把区域选择中断报成程序异常。"""
        proxy = ProxySettings("127.0.0.1", 1080, "socks5", False)
        with (
            patch("gm_collector.proxy.has_tcp_connection", return_value=True),
            patch("gm_collector.proxy.httpx.Client") as client,
        ):
            client.return_value.__enter__.return_value.stream.side_effect = SocksProtocolError("Malformed reply")
            result = probe_proxy(proxy)
        self.assertTrue(result["tcp_ok"])
        self.assertFalse(result["http_ok"])
        self.assertIn("SOCKS5 握手回复异常", result["reason"])

    """用模拟网络结果核验本机白名单、地区解析及错配账号流程。"""

    def test_cloud_endpoint_and_debug_port_are_constrained(self):
        """HTTP 云端和远端调试都应被拒绝。"""
        self.assertEqual(validate_endpoint("http://127.0.0.1:8000"), "http://127.0.0.1:8000")
        self.assertEqual(validate_endpoint("https://example.invalid/"), "https://example.invalid")
        with self.assertRaises(ValueError):
            validate_endpoint("http://example.invalid")
        with self.assertRaises(ValueError):
            validate_endpoint("https://example.invalid:443/?access_token=abc")
        with self.assertRaises(CollectorError):
            local_cdp_url({"ws": {"puppeteer": "ws://example.invalid:8123/devtools/browser/id"}})

    def test_proxy_unknown_and_dns_failure(self):
        """云端下发未经本机允许的地址时无网络调用，已批准代理的 DNS 故障被保留。"""
        request = {"id": 10, "host": "proxy.example.invalid", "port": 8080, "protocol": "http"}
        with patch("gm_collector.proxy.socket.getaddrinfo", side_effect=socket.gaierror("test-only")) as resolve:
            self.assertIsNone(check_proxy(fixture_settings(), request)["dns_ok"])
            resolve.assert_not_called()
            profiles = {10: ProxySettings("proxy.example.invalid", 8080, "http", False)}
            result = check_proxy(fixture_settings(profiles), request)
            self.assertIs(result["dns_ok"], False)
            self.assertIsNone(result["tcp_ok"])

    def test_proxy_exit_fields(self):
        """诊断源使用 loc 字段，不误用 Cloudflare 机房 colo 或本地 IP。"""
        self.assertEqual(parse_trace("loc=JP\nip=1.1.1.1\ncolo=LAX"), ("1.1.1.1", "JP"))
        self.assertEqual(parse_trace("loc=JP\nip=127.0.0.1"), (None, None))

    def test_wrong_account_discards_prior_terms(self):
        """先读取条款后发现搜索身份不符，整个账号的 Google 结果改为未验证。"""
        job = {"lease_token": "fake", "browser": {}, "email_digest": DIGEST}
        with (
            patch("gm_collector.worker.open_check_page"),
            patch("gm_collector.worker.read_terms", return_value={"terms_country_original": "日本"}),
            patch("gm_collector.worker.visit"),
            patch("gm_collector.worker.verify_account", side_effect=[
                None, CollectorError("account_mismatch", "身份错配。"),
            ]),
        ):
            outcome = perform(fixture_settings(), job)
        self.assertEqual(outcome["status"], "blocked")
        self.assertEqual(outcome["reason_code"], "account_mismatch")
        self.assertFalse(outcome["terms"]["signed_in_verified"])
        self.assertIsNone(outcome["terms"]["terms_country_original"])
        self.assertIsNone(outcome["search"])

    def test_terms_are_not_read_before_google_account_verification(self):
        """未登录、需要人工验证或身份错配时，连条款解析都不会执行。"""
        job = {"lease_token": "fake", "browser": {}, "email_digest": DIGEST}
        for code in (
            "invalid_login", "account_mismatch", "security_challenge", "consent_required", "browser_sign_in_unsupported",
        ):
            with (
                self.subTest(code=code),
                patch("gm_collector.worker.open_check_page"),
                patch("gm_collector.worker.visit"),
                patch("gm_collector.worker.verify_account", side_effect=CollectorError(code, "模拟验证中断")),
                patch("gm_collector.worker.read_terms") as read,
            ):
                outcome = perform(fixture_settings(), job)
                read.assert_not_called()
                self.assertEqual(outcome["status"], "blocked")
                self.assertEqual(outcome["reason_code"], code)
                self.assertFalse(outcome["terms"]["signed_in_verified"])
                self.assertIsNone(outcome["terms"]["terms_country_original"])

    def test_single_item_recheck_reads_only_requested_page(self):
        """单项复检只访问要重测的页面，另一项缺失也不判失败。"""
        proxy = {"http_ok": True, "exit_ip": "133.157.88.193", "exit_country": "JP"}
        network = {"exit_ip": "133.157.88.193", "exit_country": "JP", "reason": None}
        for scope in ("location", "terms"):
            with (
                self.subTest(scope=scope),
                patch("gm_collector.worker.measure_locale") as locale,
                patch("gm_collector.worker.open_check_page"),
                patch("gm_collector.worker.check_proxy", return_value=dict(proxy)),
                patch("gm_collector.worker.check_browser_network", return_value=dict(network)),
                patch("gm_collector.worker.read_search", return_value={
                    "estimated_location": "东京都新宿区", "source_label_original": "From your internet address",
                }) as read_search,
                patch("gm_collector.worker.read_terms", return_value={
                    "terms_country_original": "日本", "signed_in_verified": True,
                }) as read_terms,
                patch("gm_collector.worker.visit"),
                patch("gm_collector.worker.verify_account"),
            ):
                job = {"lease_token": "fake", "browser": {}, "email_digest": DIGEST, "scope": scope}
                outcome = perform(fixture_settings(), job)
            self.assertEqual(outcome["status"], "completed")
            locale.assert_not_called()
            if scope == "location":
                read_terms.assert_not_called()
                self.assertIsNone(outcome["terms"])
                self.assertEqual(outcome["search"]["estimated_location"], "东京都新宿区")
            else:
                read_search.assert_not_called()
                self.assertIsNone(outcome["search"])
                self.assertEqual(outcome["terms"]["terms_country_original"], "日本")

    def test_proxy_failure_preserves_google_evidence(self):
        """代理故障仍保留已验证的 Google 线索，后台可单独标记代理状态。"""
        job = {"lease_token": "fake", "browser": {}, "email_digest": DIGEST}
        proxy = {"http_ok": False, "exit_ip": None, "exit_country": None}
        terms = {"terms_country_original": "日本", "terms_effective_date": "2026-07-30", "screenshot_base64": "fixture"}
        search = {"estimated_location": "Tillamook, Oregon", "source_label_original": "From your internet address",
                  "screenshot_base64": "fixture"}
        with (
            patch("gm_collector.worker.open_check_page"),
            patch("gm_collector.worker.check_proxy", return_value=proxy),
            patch("gm_collector.worker.read_terms", return_value=terms),
            patch("gm_collector.worker.read_search", return_value=search),
            patch("gm_collector.worker.visit"),
            patch("gm_collector.worker.verify_account"),
        ):
            outcome = perform(fixture_settings(), job)
        self.assertEqual(outcome["status"], "partial")
        self.assertEqual(outcome["reason_code"], "proxy_unavailable")
        self.assertEqual(outcome["terms"], terms)
        self.assertEqual(outcome["search"], search)


class BrowserFixtureTests(unittest.TestCase):
    """使用 Windows 本机 Chrome 真实渲染 HTML，无 Google 会话或外部网络访问。"""

    @classmethod
    def setUpClass(cls):
        """启动一个临时隐身浏览器。全类共用进程，并按用例隔离页面。"""
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch(channel="chrome", headless=True, chromium_sandbox=True)
        cls.addClassCleanup(cls.browser.close)

    def render(self, fixture: str):
        """加载指定脱敏 fixture，并禁止浏览器页面发起网络请求。"""
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.route("**/*", lambda route: route.abort())
        page.set_content((FIXTURES / fixture).read_text(encoding="utf-8"))
        return page

    def assert_png(self, screenshot: str, *, rows=1):
        """证据图可打开，且尺寸符合裁剪内容。"""
        with Image.open(BytesIO(b64decode(screenshot))) as image:
            self.assertEqual(image.format, "PNG")
            self.assertGreaterEqual(image.height, 15 * rows)
            self.assertLess(image.height, 450)
            self.assertLessEqual(image.width, 1800)

    def test_google_browser_rejection_is_distinct_from_ordinary_sign_in(self):
        """用官方主机路由的本地页面样本，区分中英文拒绝提示和普通登录。"""
        samples = (
            ("rejected", "This browser or app may not be secure", "browser_sign_in_unsupported"),
            ("rejected", "此浏览器或应用可能不安全。", "browser_sign_in_unsupported"),
            ("identifier", "Sign in to your Google Account", "invalid_login"),
        )
        for path, content, code in samples:
            with self.subTest(content=content):
                page = self.browser.new_page()
                self.addCleanup(page.close)
                page.route("**/*", lambda route: route.abort())
                url = f"https://accounts.google.com/v3/signin/{path}"
                page.route(url, lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=f"<main>{content}</main>"))
                page.goto(url)
                with self.assertRaises(CollectorError) as error:
                    verify_account(page, DIGEST)
                self.assertEqual(error.exception.code, code)

    def test_search_card_and_details_screenshot(self):
        """捕获 Tillamook, Oregon、弹窗定位依据和真正浏览器截图。"""
        page = self.render("search.html")
        verify_account(page, DIGEST)
        result = read_search(page)
        self.assertEqual(result["estimated_location"], "Tillamook, Oregon")
        self.assertEqual(result["source_label_original"], "Based on your past activity")
        self.assert_png(result["screenshot_base64"], rows=2)

    def test_japanese_location_bar_with_delayed_ip_details(self):
        """按真实日文页面的语义结构回放，优先读取地图上方标题及对应弹窗内的定位依据。"""
        page = self.render("search.html")
        page.set_content("""
            <header><a aria-label="Google アカウント: Example (fixture@example.invalid)">Account</a></header>
            <div>
              <div role="heading"><span role="img" aria-label="検索の場所"></span><span>東京都新宿区</span></div>
              <div>· <a role="button" href="#" onclick="window.unwanted=true">地域を選択</a></div>
              <div><a href="#" role="button" aria-label="現在地情報の使用方法"
                onclick="setTimeout(() => document.querySelector('dialog').showModal(), 100);return false">⋮</a></div>
            </div>
            <main><h2>別の地域</h2><p>From your device</p></main>
            <footer><span>Other place</span><span>Based on your past activity</span></footer>
            <dialog><div role="heading">この場所について</div>
              <div role="heading"><span>IP アドレスに基づく情報</span></div>
              <p>IP アドレスからおおよその地域が推定されています。</p>
              <button onclick="window.unwanted=true">正確な現在地を使用</button>
            </dialog>
        """)
        verify_account(page, DIGEST)
        result = read_search(page)
        self.assertEqual(result["estimated_location"], "東京都新宿区")
        self.assertEqual(result["source_label_original"], "IP アドレスに基づく情報")
        self.assertEqual(result["source_label_chinese"], "根据互联网 IP 地址")
        self.assertFalse(page.evaluate("Boolean(window.unwanted)"))
        self.assert_png(result["screenshot_base64"], rows=2)

    def test_location_bar_ignores_external_help_and_unrelated_sources(self):
        """外链、精确定位授权和另一地点的来源均不得覆盖当前地点。"""
        page = self.render("search.html")
        page.set_content("""
            <div><h2>大阪府大阪市</h2><button>地域を選択</button>
              <a role="button" href="https://example.invalid/" onclick="window.unwanted=true">現在地情報の使用方法</a>
              <button onclick="window.unwanted=true">正確な現在地を使用</button>
            </div>
            <footer><span>東京都新宿区</span><span>From your device</span></footer>
        """)
        result = read_search(page)
        self.assertEqual(result["estimated_location"], "大阪府大阪市")
        self.assertIsNone(result["source_label_original"])
        self.assertFalse(page.evaluate("Boolean(window.unwanted)"))

    def test_japanese_footer_pairs_local_source_with_location(self):
        """无地图时可读取日文页脚的地点、带分隔符的来源，排除单独显示的国家和操作按钮。"""
        page = self.render("search-footer.html")
        page.set_content("""
            <div id="fbar"><div>日本</div><a role="button">
              <div>新宿区、東京都</div><div>-&nbsp;ソース: あなたの IP アドレス</div>
            </a><button>現在地を更新</button></div>
        """)
        result = read_search(page)
        self.assertEqual(result["estimated_location"], "新宿区、東京都")
        self.assertEqual(result["source_label_original"], "あなたの IP アドレス")
        self.assertEqual(result["source_label_chinese"], "根据互联网 IP 地址")

    def test_search_footer_location_and_ip_source(self):
        """在没有卡片标题时用页脚的位置和已知 IP 来源识别，避免读取页脚整体国家。"""
        result = read_search(self.render("search-footer.html"))
        self.assertEqual(result["estimated_location"], "Tillamook, Oregon")
        self.assertEqual(result["source_label_original"], "From your internet address")
        self.assert_png(result["screenshot_base64"])

    def test_search_footer_preserves_place_before_home_source_and_action(self):
        """Google 页脚的地点可独立显示在 Home 来源控件前，没有空格也能读取。"""
        page = self.render("search-footer.html")
        layouts = (
            '<span>Tillamook, Oregon</span><a>Based on your places (Home)</a><a>Update location</a>',
            'Tillamook, Oregon – Based on your places (Home) – <a>Update location</a>',
            '<b>Tillamook, Oregon</b><span><a>Based on your places (Home)</a><a>Update location</a></span>',
        )
        for body in layouts:
            with self.subTest(body=body):
                page.set_content(f'<footer><div>United States</div><div id="fsl">{body}</div></footer>')
                result = read_search(page)
                self.assertEqual(result["estimated_location"], "Tillamook, Oregon")
                self.assertEqual(result["source_label_original"], "Based on your places (Home)")
                self.assertEqual(result["source_label_chinese"], "根据已保存的家庭地址")

    def test_search_footer_keeps_home_source_without_inventing_a_place(self):
        """页脚整体国家与 Home 来源可同时存在，但只有来源时不推定估算地点。"""
        page = self.render("search-footer.html")
        page.set_content('''
            <footer><div>Japan</div><div><a>Based on your places (Home)</a><a>Update location</a></div></footer>
        ''')
        result = read_search(page)
        self.assertIsNone(result["estimated_location"])
        self.assertEqual(result["source_label_original"], "Based on your places (Home)")

    def test_search_footer_reveals_delayed_two_part_location_button(self):
        """滚动后读取 Google 页脚两个独立字段，并保留地区原文斜杠。"""
        page = self.render("search-footer.html")
        page.set_content("""
            <main style="min-height:250vh"></main>
            <footer><div>Japan</div><div id="fbar"></div></footer>
            <script>
              window.addEventListener('scroll', () => {
                document.querySelector('#fbar').innerHTML = `
                    <a role="button"><div>Kadıköy/İstanbul, Türkiye</div>
                    <div><span>—</span><span>Based on your places (Home)</span></div></a>
                    <update-location>Update location</update-location>
                `;
              }, { once: true });
            </script>
        """)
        result = read_search(page)
        self.assertEqual(result["estimated_location"], "Kadıköy/İstanbul, Türkiye")
        self.assertEqual(result["source_label_chinese"], "根据已保存的家庭地址")
        self.assert_png(result["screenshot_base64"])

    def test_location_slash_preserves_text_separators(self):
        """保留 Unicode 行政区分隔符，继续拒绝网站地址、路径和伪造分隔符。"""
        self.assertEqual(location_value("东城区／北京市"), "东城区／北京市")
        self.assertEqual(location_value("Kadıköy / İstanbul"), "Kadıköy / İstanbul")
        for value in ("https://example.test/secret", "example.test/secret", "A//B", "/private", "C:/private"):
            with self.subTest(value=value):
                self.assertIsNone(location_value(value))

    def test_search_explicit_card_keeps_place_without_optional_support(self):
        """明确的中文位置卡片可独立保留地点，即使截图没有生成。"""
        page = self.render("search.html")
        page.set_content('<main><section><h2>您的估算位置</h2><div>中国上海市</div></section></main>')
        with patch("gm_collector.google.screenshot_fragment", return_value=None):
            result = read_search(page)
        self.assertEqual(result["estimated_location"], "中国上海市")
        self.assertIsNone(result["source_label_original"])
        self.assertIsNone(result["screenshot_base64"])

    def test_search_japanese_bar_uses_footer_source_without_duplicate_place(self):
        """日文地图栏读出地点后，即使页脚不再重复地名，仍保留页脚的定位依据。"""
        page = self.render("search.html")
        page.set_content("""
            <main>
              <div><h2>東京都新宿区</h2><button type="button">地域を選択</button></div>
            </main>
            <footer><div id="fbar"><span>インターネット アドレスから</span></div></footer>
        """)
        with patch("gm_collector.google.screenshot_fragment", return_value=None):
            result = read_search(page)
        self.assertEqual(result["estimated_location"], "東京都新宿区")
        self.assertEqual(result["source_label_original"], "インターネット アドレスから")
        self.assertEqual(result["source_label_chinese"], "根据互联网 IP 地址")

    def test_search_us_bar_matches_reordered_footer_zip_and_source(self):
        """美区地图栏含后缀邮编而页脚邮编前置时，仍匹配页脚定位依据。"""
        page = self.render("search.html")
        page.set_content("""
            <main>
              <div><h2>Jordan Valley, OR 97910</h2><button type="button">Choose area</button></div>
            </main>
            <footer><div>United States</div><div id="fbar"><span>97910, Jordan Valley, OR</span><span> - From your IP address - </span><a>Update location</a></div></footer>
        """)
        with patch("gm_collector.google.screenshot_fragment", return_value=None):
            result = read_search(page)
        self.assertEqual(result["estimated_location"], "Jordan Valley, OR 97910")
        self.assertEqual(result["source_label_original"], "From your IP address")
        self.assertEqual(result["source_label_chinese"], "根据互联网 IP 地址")

    def test_search_us_bar_matches_zip_state_only_footer_source(self):
        """美区地图栏为城市+州+邮编而页脚仅显示邮编+州名时，仍匹配页脚定位依据。"""
        page = self.render("search.html")
        page.set_content("""
            <main>
              <div><h2>Jordan Valley, OR 97910</h2><button type="button">Choose area</button></div>
            </main>
            <footer><div id="fbar"><span>97910, Oregon - Based on your past activity - </span><a>Update location</a></div></footer>
        """)
        with patch("gm_collector.google.screenshot_fragment", return_value=None):
            result = read_search(page)
        self.assertEqual(result["estimated_location"], "Jordan Valley, OR 97910")
        self.assertEqual(result["source_label_original"], "Based on your past activity")
        self.assertEqual(result["source_label_chinese"], "根据过去的 Google 活动")

    def test_terms_country_date_screenshot_and_mail_mask(self):
        """条款的国家及日期可准确获取，包含邮箱的元素不能截取。"""
        page = self.render("terms.html")
        verify_account(page, DIGEST)
        result = read_terms(page)
        self.assertEqual(result["terms_country_original"], "日本")
        self.assertEqual(result["terms_effective_date"], "2026-07-30")
        self.assert_png(result["screenshot_base64"], rows=2)
        page.locator("header").evaluate("(node) => node.append('fixture@example.invalid')")
        self.assertIsNone(screenshot_fragment(page.locator("header")))

    def test_screenshot_disables_overlaid_or_invisible_content(self):
        """覆盖在证据上的其他页面元素，以及原本隐藏的子元素，都不能出现在截图。"""
        page = self.render("terms.html")
        page.set_content('''
            <div id="evidence" style="position:absolute;left:20px;top:20px;width:300px;height:30px;background:white">
                Country version: Japan
                <span style="visibility:hidden;color:#ff0000">hidden fixture label</span>
            </div>
            <div style="position:absolute;left:20px;top:20px;width:300px;height:30px;background:#ff0000"></div>
        ''')
        fragment = screenshot_fragment(page.locator("#evidence"))
        self.assertIsNotNone(fragment)
        with Image.open(BytesIO(fragment)) as capture:
            self.assertNotIn((255, 0, 0), set(capture.convert("RGB").get_flattened_data()))
