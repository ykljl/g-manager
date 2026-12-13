"""验证采集端的平台差异：独占文件锁、私有凭据文件和目录覆盖环境变量。"""

import json  # 标准库。核对凭据文件里的实际结构。
import os  # 标准库。判断 POSIX 并操作测试环境变量。
import subprocess  # 标准库。用真实进程验证导入期的环境变量覆盖。
import sys  # 标准库。以当前解释器启动探针进程。
from pathlib import Path  # 标准库。定位采集端目录和临时文件。
from stat import S_IMODE  # 标准库。读取实际文件权限位。
from tempfile import TemporaryDirectory  # 标准库。建立并清理隔离目录。
from unittest import TestCase, skipUnless  # 标准库。POSIX 权限断言在其他平台跳过。
from unittest.mock import patch  # 标准库。固定凭据后端，不读取真实用户凭据。

from gm_collector.browser import installed_browser
from gm_collector.platform_lock import LOCK_CONFLICT_MESSAGE, exclusive_lock
from gm_collector.proxy import CREDENTIAL_FILE_ENV, credential_file, credential_identity, proxy_auth, save_credential
from gm_collector.settings import (
    PROJECT_ROOT, RUNTIME_DIR, CollectorError, ProxySettings, _packaged_project_root, profile_directory, profile_root,
)

COLLECTOR = Path(__file__).resolve().parents[1]
PROXY_ID = 7
CONFIGURATION = ProxySettings("proxy.example.test", 1080, "socks5", True)
IDENTITY = credential_identity(PROXY_ID, CONFIGURATION)
USERNAME = "fixture-user"
PASSWORD = "synthetic-proxy-secret"


class FileCredentialBackendTests(TestCase):
    """非 Windows 用 0600 私有文件保存代理凭据，读写结构与 Windows 凭据一致。"""

    def setUp(self):
        """把凭据文件指向隔离目录，并强制使用文件后端，避免碰到真实凭据。"""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.path = self.directory / "private" / "credentials.json"
        environment = patch.dict(os.environ, {CREDENTIAL_FILE_ENV: str(self.path)})
        self.addCleanup(environment.stop)
        environment.start()
        backend = patch("gm_collector.proxy.using_windows_vault", return_value=False)
        self.addCleanup(backend.stop)
        backend.start()

    def test_saved_credential_is_readable_and_keyed_by_identity(self):
        """写入后能读回用户名和密码，文件按凭据作用域保存同一份 JSON。"""
        save_credential(PROXY_ID, CONFIGURATION, USERNAME, PASSWORD)
        self.assertEqual(proxy_auth(PROXY_ID, CONFIGURATION), (USERNAME, PASSWORD))
        stored = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(stored, {IDENTITY: [USERNAME, PASSWORD]})

    def test_other_endpoint_cannot_read_the_credential(self):
        """改变地址或协议就换了作用域，旧密码不能被读出来。"""
        save_credential(PROXY_ID, CONFIGURATION, USERNAME, PASSWORD)
        for configuration in (
            ProxySettings("other.example.test", 1080, "socks5", True),
            ProxySettings("proxy.example.test", 1081, "socks5", True),
            ProxySettings("proxy.example.test", 1080, "http", True),
        ):
            with self.subTest(configuration=configuration), self.assertRaises(CollectorError) as caught:
                proxy_auth(PROXY_ID, configuration)
            self.assertEqual(caught.exception.code, "proxy_credentials_missing")

    def test_missing_file_reports_missing_credentials(self):
        """凭据文件还没写入时给出既有的缺失提示，不创建文件。"""
        with self.assertRaises(CollectorError) as caught:
            proxy_auth(PROXY_ID, CONFIGURATION)
        self.assertEqual(caught.exception.code, "proxy_credentials_missing")
        self.assertFalse(self.path.exists())

    def test_credential_without_credentials_flag_is_none(self):
        """代理声明不需要凭据时不读取任何存储。"""
        configuration = ProxySettings("proxy.example.test", 1080, "socks5", False)
        self.assertIsNone(proxy_auth(PROXY_ID, configuration))

    def test_second_credential_keeps_the_first(self):
        """写入另一条凭据不会丢掉已有的凭据。"""
        save_credential(PROXY_ID, CONFIGURATION, USERNAME, PASSWORD)
        save_credential(9, CONFIGURATION, "second-user", "second-secret")
        self.assertEqual(proxy_auth(PROXY_ID, CONFIGURATION), (USERNAME, PASSWORD))
        self.assertEqual(proxy_auth(9, CONFIGURATION), ("second-user", "second-secret"))

    def test_temporary_file_is_replaced_not_left_behind(self):
        """原子替换后目录里只剩凭据文件本身。"""
        save_credential(PROXY_ID, CONFIGURATION, USERNAME, PASSWORD)
        save_credential(PROXY_ID, CONFIGURATION, "fixture-another", "another-secret")
        self.assertEqual(sorted(entry.name for entry in self.path.parent.iterdir()), ["credentials.json"])
        self.assertEqual(proxy_auth(PROXY_ID, CONFIGURATION), ("fixture-another", "another-secret"))

    def test_empty_password_is_rejected(self):
        """用户名或密码为空时保持原有的配置错误。"""
        for username, password in ((USERNAME, ""), ("", PASSWORD)):
            with self.subTest(username=username), self.assertRaises(CollectorError) as caught:
                save_credential(PROXY_ID, CONFIGURATION, username, password)
            self.assertEqual(caught.exception.code, "configuration_error")
        self.assertFalse(self.path.exists())

    def test_default_path_is_runtime_dir(self):
        """没有 GM_CREDENTIAL_FILE 时使用项目数据目录下的凭据文件。"""
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(CREDENTIAL_FILE_ENV, None)
            self.assertEqual(credential_file(), RUNTIME_DIR / "credentials.json")

    @skipUnless(os.name == "posix", "文件权限断言只在 POSIX 上成立。")
    def test_credential_file_and_directory_are_private(self):
        """凭据文件是 0600，父目录是 0700，其他账户读不到。"""
        save_credential(PROXY_ID, CONFIGURATION, USERNAME, PASSWORD)
        self.assertEqual(S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(S_IMODE(self.path.parent.stat().st_mode), 0o700)


class PlatformLockTests(TestCase):
    """同一锁文件的第二次获取必须失败，释放之后可以再次获取。"""

    def setUp(self):
        """锁文件放在还不存在的子目录里，同时验证按需创建父目录。"""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "nested" / ".g-manager-profile.lock"

    def test_lock_file_and_parent_are_created(self):
        """首次加锁会创建锁文件和它的父目录。"""
        with exclusive_lock(self.path):
            self.assertTrue(self.path.is_file())
        self.assertTrue(self.path.parent.is_dir())

    def test_second_acquisition_conflicts_until_release(self):
        """持锁期间再拿同一路径抛出 CollectorError，释放后重新可用。"""
        with exclusive_lock(self.path):
            with self.assertRaises(CollectorError) as caught:
                with exclusive_lock(self.path):
                    self.fail("同一路径不应同时拿到两把锁。")
            self.assertEqual(caught.exception.code, "browser_unavailable")
            self.assertEqual(caught.exception.message, LOCK_CONFLICT_MESSAGE)
        with exclusive_lock(self.path):
            self.assertTrue(self.path.is_file())

    def test_lock_is_released_when_body_raises(self):
        """持锁区间抛异常后锁仍然被释放，不会把配置永久锁死。"""
        with self.assertRaises(RuntimeError):
            with exclusive_lock(self.path):
                raise RuntimeError("模拟中断")
        with exclusive_lock(self.path):
            self.assertTrue(self.path.is_file())


class InstalledBrowserPlatformTests(TestCase):
    """非 Windows 上没有系统安装的浏览器，交互登录直接给出预定义诊断。"""

    def test_non_windows_reports_browser_unavailable(self):
        """模拟 Linux 平台时抛出 CollectorError，而不是 winreg 的导入错误。"""
        with patch("sys.platform", "linux"), self.assertRaises(CollectorError) as caught:
            installed_browser("chrome")
        self.assertEqual(caught.exception.code, "browser_unavailable")


PROBE = (
    "import json\n"
    "from gm_collector import settings\n"
    "print(json.dumps({\n"
    "    'default': str(settings.DEFAULT_SETTINGS),\n"
    "    'runtime': str(settings.RUNTIME_DIR),\n"
    "    'root': str(settings.profile_root()),\n"
    "}))\n"
)


def probe_settings(overrides: dict) -> dict:
    """在全新进程里导入采集端配置模块，读出导入期的路径解析结果。"""
    environment = {
        key: value for key, value in os.environ.items()
        if key not in {"GM_COLLECTOR_SETTINGS", "GM_PROFILE_ROOT"}
    }
    environment.update(overrides, PYTHONIOENCODING="utf-8", PYTHONPATH=str(COLLECTOR))
    completed = subprocess.run(
        [sys.executable, "-c", PROBE], cwd=str(COLLECTOR), env=environment,
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    if completed.returncode != 0:
        raise AssertionError(completed.stderr)
    return json.loads(completed.stdout)


class SettingsOverrideTests(TestCase):
    """GM_COLLECTOR_SETTINGS 覆盖配置路径，GM_PROFILE_ROOT 覆盖专用浏览器目录根。"""

    def test_profile_root_override_drives_profile_directory(self):
        """覆盖后专用配置目录落在新根下，并按需创建。"""
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {"GM_PROFILE_ROOT": temporary}):
            self.assertEqual(profile_root(), Path(temporary))
            created = profile_directory("chrome", "fixture", create=True)
            self.assertEqual(created, Path(temporary).resolve() / "chrome" / "fixture")
            self.assertTrue(created.is_dir())

    def test_default_profile_root_is_project_local(self):
        """没有覆盖时仍然使用项目数据目录，并保留调用方传入的项目根。"""
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GM_PROFILE_ROOT", None)
            self.assertEqual(profile_root(), PROJECT_ROOT / ".local" / "profiles")
            self.assertEqual(profile_root(Path("fixture-root")), Path("fixture-root") / ".local" / "profiles")

    def test_settings_environment_overrides_are_imported(self):
        """启动前设置的覆盖变量在导入期生效，两个路径都跟着变化。"""
        with TemporaryDirectory() as temporary:
            custom = Path(temporary) / "server" / "collector.json"
            root = Path(temporary) / "server-profiles"
            data = probe_settings({"GM_COLLECTOR_SETTINGS": str(custom), "GM_PROFILE_ROOT": str(root)})
        self.assertEqual(Path(data["default"]), custom)
        self.assertEqual(Path(data["root"]), root)

    def test_settings_defaults_are_unchanged_without_environment(self):
        """没有覆盖变量时配置路径仍是项目数据目录下的 collector.json。"""
        data = probe_settings({})
        self.assertEqual(Path(data["default"]), Path(data["runtime"]) / "collector.json")
        self.assertEqual(Path(data["root"]), Path(data["runtime"]) / "profiles")

    def test_packaged_project_root_handles_split_edition_subfolders(self):
        """无论是旧版平铺还是新版双子目录发行结构，都能准确定位项目根目录。"""
        with TemporaryDirectory() as temporary:
            repo = Path(temporary).resolve()
            legacy = repo / "dist" / "v0.5.1" / "G Manager.exe"
            server_ed = repo / "dist" / "v0.5.2" / "服务器版" / "G Manager.exe"
            local_ed = repo / "dist" / "v0.5.2" / "Windows本地版" / "G Manager.exe"
            self.assertEqual(_packaged_project_root(legacy), repo)
            self.assertEqual(_packaged_project_root(server_ed), repo)
            self.assertEqual(_packaged_project_root(local_ed), repo)
