"""管理员密码采用带随机盐的 scrypt 摘要。"""

from hashlib import scrypt  # Python 标准库。计算存储用的密码摘要。
from hmac import compare_digest  # Python 标准库。以常数时间比较摘要。
from re import fullmatch  # Python 标准库。检查用户名和邮箱格式。
from secrets import token_bytes  # Python 标准库。每次配置使用独立随机盐。


def valid_username(username: str) -> bool:
    """允许本地用户名，也允许邮箱形式的管理员账号。"""
    return bool(
        fullmatch(r"[A-Za-z0-9._-]{2,80}", username) or
        (len(username) <= 254 and fullmatch(r"[A-Za-z0-9._+%-]{1,64}@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}", username))
    )


def derive(password: str, salt: bytes) -> bytes:
    """使用固定工作参数派生不可逆的密码摘要。"""
    return scrypt(password.encode("utf-8"), salt=salt, n=2**16, r=8, p=2, maxmem=128 * 1024**2, dklen=32)


def hash_password(password: str) -> str:
    """生成可放入部署配置的盐和摘要，明文仅由管理员保存。"""
    if not 14 <= len(password) <= 256:
        raise ValueError("管理员密码长度需要为 14 至 256 个字符")
    salt = token_bytes(16)
    return salt.hex() + ":" + derive(password, salt).hex()


def verify_password(password: str, stored: str) -> bool:
    """验证密码。配置入口已检查存储摘要的格式。"""
    salt, digest = stored.split(":")
    return compare_digest(derive(password, bytes.fromhex(salt)), bytes.fromhex(digest))
