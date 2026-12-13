"""验证记住密码的范围及 Windows 凭据调用方式。"""

from types import SimpleNamespace  # 标准库。模拟凭据管理器的错误字段。
from unittest import TestCase  # 标准库。沿用采集端测试入口。
from unittest.mock import patch  # 标准库。使单元测试与实际 Windows 账号隔离。

from gm_collector.admin_credentials import read_login, update_login, win32cred, pywintypes

ORIGIN = "https://fixture.example.test"
TARGET = "g-manager.admin-login:" + ORIGIN


class AdminCredentialsTests(TestCase):
    """桌面登录只管理对应工作台的一条本机凭据。"""

    @patch.object(win32cred, "CredRead")
    def test_password_is_only_returned_for_matching_account(self, read):
        """空参数仅取账号，不匹配时拒绝返回已记住的密码。"""
        password = " 带空格的测试密码 "
        read.return_value = {"UserName": "fixture", "CredentialBlob": password.encode("utf-16-le")}
        self.assertEqual(read_login(ORIGIN), {"username": "fixture"})
        self.assertIsNone(read_login(ORIGIN, "different"))
        self.assertEqual(read_login(ORIGIN, "fixture"), {"username": "fixture", "password": password})
        read.assert_called_with(Type=win32cred.CRED_TYPE_GENERIC, TargetName=TARGET)

    @patch.object(win32cred, "CredWrite")
    def test_remember_uses_local_machine_scope(self, write):
        """密码写到当前 Windows 用户的本机存储，可在进程重启后读取。"""
        self.assertTrue(update_login(ORIGIN, "fixture", " 模拟密码 "))
        self.assertEqual(write.call_args.args[0]["TargetName"], TARGET)
        self.assertEqual(write.call_args.args[0]["Persist"], win32cred.CRED_PERSIST_LOCAL_MACHINE)
        self.assertEqual(write.call_args.args[0]["CredentialBlob"], " 模拟密码 ")
        with self.assertRaises(ValueError):
            update_login(ORIGIN, "fixture", None)

    @patch.object(win32cred, "CredDelete")
    def test_forget_is_idempotent(self, delete):
        """未找到凭据时也满足清除要求。"""
        class Missing(Exception):
            winerror = 1168

        delete.side_effect = Missing
        with patch("gm_collector.admin_credentials.pywintypes", SimpleNamespace(error=Missing)):
            self.assertTrue(update_login(ORIGIN, None, None))
        delete.assert_called_once_with(Type=win32cred.CRED_TYPE_GENERIC, TargetName=TARGET)
