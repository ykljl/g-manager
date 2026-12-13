from unittest import TestCase
from unittest.mock import Mock, patch

from playwright.sync_api import Error

from gm_collector.browser_locale import measure_locale


class LocaleTests(TestCase):
    @patch.dict("sys.modules", {"webview": Mock(), "yaml": Mock()})
    def test_desktop_language_only_skips_timezone_and_external_pages(self):
        from gm_collector.desktop import Desktop

        desktop, client = Mock(), Mock()
        desktop._result.side_effect = lambda callback: callback()
        row = {"external_id": "Profile 2", "kind": "chrome", "proxy": None, "configuration_at": "revision",
               "options": {"timezone": "exit-ip", "interface_language": "ja", "page_languages": "tr-TR"}}
        desktop._registered_environment.return_value = (Mock(), client, row)
        with (patch("gm_collector.desktop.load_settings"), patch("gm_collector.desktop.resolve_browser_proxy"),
              patch("gm_collector.desktop.open_check_page") as launch):
            page = launch.return_value.__enter__.return_value.page
            page.evaluate.return_value = {"timezone": "UTC", "languages": ["tr-TR"]}
            tab = page.context.new_page.return_value
            tab.url = "chrome://version/"
            tab.evaluate.return_value = "ja"
            self.assertTrue(Desktop.check_environment_locale(desktop, 2))
            self.assertNotIn("timezone", launch.call_args.args[1]["options"])
            self.assertEqual(row["options"]["timezone"], "exit-ip")
            page.goto.assert_called_once_with("about:blank")
            tab.goto.assert_called_once_with("chrome://version/", wait_until="domcontentloaded", timeout=4000)
            self.assertNotIn("timezone", page.evaluate.call_args.args[0].lower())
            self.assertIn("navigator.languages", page.evaluate.call_args.args[0])
        client.post.assert_called_once()
        path, body = client.post.call_args.args
        self.assertEqual(path, "/api/collector/environments/2/locale")
        self.assertTrue(body["language_only"])
        self.assertEqual(body["browser_locale"]["interface_language"], "ja")
        self.assertEqual(body["browser_locale"]["page_languages"], ["tr-TR"])
        self.assertNotIn("timezone", body["browser_locale"])

    def test_ui_and_web_are_independent(self):
        page = Mock()
        page.evaluate.return_value = {"timezone": "Asia/Tokyo", "languages": ["tr-TR", "en", "bad tag"]}
        tab = page.context.new_page.return_value
        tab.url = "edge://version/"
        tab.evaluate.return_value = "ja"
        result = measure_locale(page, "edge")
        self.assertEqual(result["timezone"], "Asia/Tokyo")
        self.assertEqual(result["interface_language"], "ja")
        self.assertEqual(result["page_languages"], ["tr-TR", "en"])
        tab.close.assert_called_once()
        page.goto.assert_not_called()

    def test_no_inference_when_browser_ui_is_unavailable(self):
        page = Mock()
        page.evaluate.return_value = {"timezone": "exit-ip", "languages": ["zh-CN"]}
        tab = page.context.new_page.return_value
        tab.goto.side_effect = Error("unavailable")
        result = measure_locale(page, "chrome")
        self.assertNotIn("timezone", result)
        self.assertNotIn("interface_language", result)
        tab.close.assert_called_once()
        page.evaluate.side_effect = Error("closed")
        self.assertIsNone(measure_locale(page, "chrome"))
