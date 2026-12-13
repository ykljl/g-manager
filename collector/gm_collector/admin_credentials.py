"""通过当前 Windows 用户的凭据管理器记住管理工作台的登录资料。"""

from win32ctypes.pywin32 import pywintypes, win32cred  # keyring 的 Windows 依赖。直接读写一条本机凭据。

from .settings import CollectorError

NOT_FOUND = 1168


def _target(origin: str) -> str:
    """用工作台地址限定作用域，与采集端代理凭据独立。"""
    return f"g-manager.admin-login:{origin}"


def read_login(origin: str, username: str | None = None) -> dict | None:
    """先返回已记住的账号。指定相同账号时读取密码供登录页回填。"""
    try:
        record = win32cred.CredRead(Type=win32cred.CRED_TYPE_GENERIC, TargetName=_target(origin))
        if not record:
            return None
        saved_user = record["UserName"]
        if username is None:
            return {"username": saved_user}
        if username != saved_user:
            return None
        return {"username": saved_user, "password": record["CredentialBlob"].decode("utf-16-le")}
    except pywintypes.error as error:
        if error.winerror == NOT_FOUND:
            return None
        raise CollectorError("configuration_error", "无法读取 Windows 凭据管理器中的登录信息。") from None
    except (KeyError, UnicodeError):
        raise CollectorError("configuration_error", "已记住的登录信息无法读取，请重新填写。") from None


def update_login(origin: str, username: str | None, password: str | None) -> bool:
    """只替换当前工作台对应的一条凭据，或在用户取消记住时删除。"""
    target = _target(origin)
    if username is None and password is None:
        try:
            win32cred.CredDelete(Type=win32cred.CRED_TYPE_GENERIC, TargetName=target)
        except pywintypes.error as error:
            if error.winerror != NOT_FOUND:
                raise CollectorError("configuration_error", "无法清除记住的密码，请重试。") from None
        return True
    if not isinstance(username, str) or not isinstance(password, str) or not 0 < len(username) <= 254 or not 0 < len(password) <= 256:
        raise ValueError("管理员账号或密码格式无效。")
    try:
        win32cred.CredWrite({
            "Type": win32cred.CRED_TYPE_GENERIC, "TargetName": target, "UserName": username,
            "CredentialBlob": password, "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
        }, 0)
    except (pywintypes.error, UnicodeError):
        raise CollectorError("configuration_error", "登录成功，但 Windows 凭据管理器未能记住密码。") from None
    return True
