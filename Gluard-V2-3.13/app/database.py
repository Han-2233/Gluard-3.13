import os
from sqlalchemy import create_engine, text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

from config import settings

# 使用绝对路径
if not os.path.isabs(settings.DB_PATH):
    _base = os.path.dirname(os.path.abspath(__file__))
    db_path = os.path.join(_base, settings.DB_PATH)
else:
    db_path = settings.DB_PATH

os.makedirs(os.path.dirname(db_path), exist_ok=True)

SQLALCHEMY_DATABASE_URL = f"sqlite:///{db_path}"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False}
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _migrate_add_columns():
    """轻量迁移：create_all 不会给已有表加列，启动时检查并补齐（SQLite ALTER，幂等）。"""
    add_cols = {
        "user_profiles": [
            ("reg_source", "VARCHAR(20) DEFAULT 'manual'"),
            ("external_ref", "VARCHAR(100)"),
        ],
    }
    with engine.begin() as conn:
        for table, cols in add_cols.items():
            rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
            existing = {r[1] for r in rows}
            for col, ddl in cols:
                if col not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))


def init_db():
    import models  # noqa: F401  确保所有表已注册
    Base.metadata.create_all(bind=engine)
    _migrate_add_columns()
    models.ensure_default_admin()
    models.ensure_default_carousel()
    models.ensure_default_stun()
