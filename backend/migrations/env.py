"""Alembic 读取数据库配置并运行有顺序的迁移。"""

from os import environ  # Python 标准库：从环境读取数据库 URL，避免明文写入版本库。

from alembic import context  # Alembic：控制线上迁移与离线 SQL 生成。
from sqlalchemy import create_engine  # SQLAlchemy：创建短期迁移连接。

from server.database import Base, UTCDateTime  # 项目模块：提供应用声明的表结构与时间类型。
from server import models  # 项目模块：导入表结构以注册到 Base.metadata。

url = environ.get("GM_DATABASE_URL")
if not url:
    raise ValueError("数据库迁移需要 GM_DATABASE_URL")


def render_type(type_, object_, _context):
    """迁移使用 SQLAlchemy 的基础类型，历史迁移不耦合业务实现。"""
    if type_ == "type" and isinstance(object_, UTCDateTime):
        return "sa.DateTime(timezone=True)"
    return False


def run_migrations_offline() -> None:
    """输出 SQL 脚本时，只需数据库 URL 中的方言信息。"""
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True, render_item=render_type)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """连接数据库并原地应用迁移。隐藏驱动 SQL 参数。"""
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata, render_item=render_type)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
