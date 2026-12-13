"""支持 python -m gm_collector 运行采集程序。"""

from .cli import main  # 项目模块。与打包后的 Windows Worker 共用采集入口。


if __name__ == "__main__":
    raise SystemExit(main())
