"""Windows 应用入口：桌面程序与后台采集进程共用同一套已打包依赖。"""

from contextlib import suppress  # Python 标准库。标准流不可重配置时忽略失败。
from pathlib import Path  # Python 标准库。取得启动的可执行文件名。
import sys  # Python 标准库。命令行参数原样传给对应入口。

from gm_collector import cli as worker  # 项目模块。运行无界面的后台采集任务。
from gm_collector import desktop  # 项目模块。提供集成的 WebView2 工作台。
from gm_collector import client_window  # 项目模块。显示独立浏览器及后台入口。


def utf8_streams() -> None:
    """把标准输出固定为 UTF-8。

    冻结后的 EXE 不读 PYTHONUTF8 与 PYTHONIOENCODING，日志会按系统代码页写出；
    而桌面窗口是按 UTF-8 读子进程管道的，不统一编码时中文会显示成乱码。
    """
    for stream in (sys.stdout, sys.stderr):
        with suppress(Exception):
            stream.reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    utf8_streams()
    # 独立的 Worker EXE 有标准输入输出，图形窗口能通过管道收日志并发出停止信号。
    if Path(sys.executable).stem == "g-manager-worker":
        entrypoint = worker.main
    elif "--classic" in sys.argv:
        sys.argv.remove("--classic")
        entrypoint = client_window.main
    elif "--smoke" in sys.argv:
        entrypoint = client_window.main
    else:
        entrypoint = desktop.main
    raise SystemExit(entrypoint())
