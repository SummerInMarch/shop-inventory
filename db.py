"""数据库连接：SQLAlchemy 引擎与会话。"""
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from config import Config

engine = create_engine(
    Config.database_url(),
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    echo=Config.SQLALCHEMY_ECHO,
    future=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


@contextmanager
def session_scope():
    """业务事务边界：正常结束提交，异常回滚。"""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
