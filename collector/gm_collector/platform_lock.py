"""进程级独占文件锁：Windows 用 msvcrt，POSIX 用 fcntl，对外行为保持一致。"""

from __future__ import annotations

from contextlib import contextmanager  # 标准库。交出持锁区间，退出时一定释放。
from pathlib import Path  # 标准库。定位锁文件。
from typing import Iterator  # 标准库。标注上下文管理器交出的值。
import os  # 标准库。按文件描述符定位要加锁的字节。
import sys  # 标准库。按平台选择加锁实现。

from .settings import CollectorError  # 项目模块。锁冲突沿用已有的诊断信息。

WINDOWS = sys.platform == "win32"

if WINDOWS:
    import msvcrt  # Windows 标准库。LK_NBLCK 对文件首字节加独占锁。
else:
    import fcntl  # POSIX 标准库。flock 对打开的文件加独占锁。

# 与专用浏览器配置的现有提示一致，调用方不需要区分平台。
LOCK_CONFLICT_MESSAGE = "该配置已打开，请完全关闭其浏览器窗口后重试。"


def lock(descriptor: int) -> None:
    """非阻塞地独占锁文件首字节。锁已被其他句柄持有时抛出 OSError。"""
    # msvcrt 从当前文件位置开始计算锁定范围，两种实现都从首字节开始。
    os.lseek(descriptor, 0, os.SEEK_SET)
    if WINDOWS:
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


def unlock(descriptor: int) -> None:
    """释放同一文件描述符上的独占锁。"""
    os.lseek(descriptor, 0, os.SEEK_SET)
    if WINDOWS:
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(descriptor, fcntl.LOCK_UN)


@contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    """在 path 上持有进程级独占锁，按需创建父目录；拿不到锁时抛出 CollectorError。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            lock(handle.fileno())
        except OSError:
            # 锁冲突只说明另一个窗口正在使用同一份数据，不暴露底层错误文本。
            raise CollectorError("browser_unavailable", LOCK_CONFLICT_MESSAGE) from None
        try:
            yield
        finally:
            unlock(handle.fileno())
