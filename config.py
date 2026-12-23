"""集中配置：从环境变量 / .env 读取。"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _seekdb_path() -> str:
    """SeekDB 嵌入式引擎不支持非 ASCII 路径，这里兜底到系统临时目录。"""
    raw = os.getenv("SEEKDB_PATH") or os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "shop_inventory_seekdb"
    )
    try:
        raw.encode("ascii")
        return raw
    except UnicodeEncodeError:
        fallback = os.path.join(
            os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "shop_inventory_seekdb"
        )
        return fallback


class Config:
    DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
    DB_PORT = int(os.getenv("DB_PORT", "3306"))
    DB_USER = os.getenv("DB_USER", "root")
    DB_PASSWORD = os.getenv("DB_PASSWORD", "")
    DB_NAME = os.getenv("DB_NAME", "shop_inventory")
    SEEKDB_PATH = _seekdb_path()
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-change-me")

    SQLALCHEMY_ECHO = os.getenv("SQL_ECHO", "0") == "1"

    @classmethod
    def server_url(cls) -> str:
        """不带库名的连接串，用于建库。"""
        return (
            f"mysql+pymysql://{cls.DB_USER}:{cls.DB_PASSWORD}"
            f"@{cls.DB_HOST}:{cls.DB_PORT}/?charset=utf8mb4"
        )

    @classmethod
    def database_url(cls) -> str:
        return (
            f"mysql+pymysql://{cls.DB_USER}:{cls.DB_PASSWORD}"
            f"@{cls.DB_HOST}:{cls.DB_PORT}/{cls.DB_NAME}?charset=utf8mb4"
        )
