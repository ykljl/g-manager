"""封装数据库会话、时区转换和多进程写入串行化。"""

from collections.abc import Iterator  # Python 标准库：标注事务上下文产出的会话。
from contextlib import contextmanager  # Python 标准库：把提交和回滚规则放到 with 块外层。
from datetime import UTC, datetime  # Python 标准库：统一历史时间为 UTC。

from sqlalchemy import DateTime, create_engine, event, text  # SQLAlchemy：连接数据库并执行锁、连接初始化。
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker  # SQLAlchemy：声明模型和创建会话。
from sqlalchemy.types import TypeDecorator  # SQLAlchemy：定义跨 SQLite/PostgreSQL 的字段类型。


def now_utc() -> datetime:
    """返回带 UTC 时区信息的当前时间。"""
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator):
    """SQLite 未持久化时区时补回 UTC，PostgreSQL 时间也统一转换为 UTC。"""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        """把应用的 datetime 转成 UTC 后交给数据库驱动。"""
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("日期时间需包含时区")
        return value.astimezone(UTC)

    def process_result_value(self, value, dialect):
        """把数据库恢复出的时间转换成 UTC datetime。"""
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    """数据库模型共同使用的映射基类。"""


class Database:
    """保存数据库连接池并控制读写事务边界。"""

    def __init__(self, url: str):
        """创建连接池，并为所有 SQLite 连接开启外键和锁等待。"""
        self.engine = create_engine(url, pool_pre_ping=True, hide_parameters=True)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.sqlite = self.engine.dialect.name == "sqlite"
        if self.sqlite:

            @event.listens_for(self.engine, "connect")
            def configure_sqlite(connection, _record):
                """为每个 SQLite 连接配置外键约束和短时间锁等待。"""
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys = ON")
                cursor.execute("PRAGMA busy_timeout = 10000")
                cursor.close()

    @contextmanager
    def read(self) -> Iterator[Session]:
        """打开只读业务会话，退出时释放连接。"""
        with self.sessions() as session:
            yield session

    @contextmanager
    def write(self) -> Iterator[Session]:
        """在事务内取得写锁。避免重复分配采集任务、别名或通知。"""
        with self.sessions.begin() as session:
            if self.sqlite:
                session.execute(text("BEGIN IMMEDIATE"))
            else:
                # PostgreSQL 事务级建议锁在提交或回滚时由数据库自动释放。
                session.execute(text("SELECT pg_advisory_xact_lock(719090001)"))
            yield session
