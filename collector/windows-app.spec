# -*- mode: python ; coding: utf-8 -*-
"""收集 Python 运行时、Tk 图形库和 Playwright 驱动，生成免安装 Windows 应用。"""

from pathlib import Path  # Python 标准库。定位构建所需的入口脚本和默认模板。
from PyInstaller.utils.hooks import collect_data_files, collect_submodules  # PyInstaller。收集 Windows 的时区数据和包目录。

collector = Path(SPECPATH)
analysis = Analysis(
    [str(collector / "package_entry.py")],
    datas=[
        (str(collector / "settings.example.json"), "gm_collector"),
        (str(collector.parent / "frontend" / "public" / "g-manager.png"), "gm_collector"),
    ] + collect_data_files("tzdata") + collect_data_files("babel", includes=["global.dat"]),
    hiddenimports=["keyring.backends.Windows"] + collect_submodules("tzdata"),
)
modules = PYZ(analysis.pure)
icon = str(collector.parent / "frontend" / "public" / "g-manager.png")
desktop = EXE(modules, analysis.scripts, [], name="G Manager", exclude_binaries=True, console=False, upx=False, icon=icon)
worker = EXE(modules, analysis.scripts, [], name="g-manager-worker", exclude_binaries=True, console=True, upx=False)
# 两个入口共用 _internal 下的运行时，避免重复打包。
package = COLLECT(desktop, worker, analysis.binaries, analysis.datas, name="G Manager", upx=False)
