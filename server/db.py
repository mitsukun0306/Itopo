"""データベース（ローカルでは SQLite、Render では PostgreSQL）。

接続先は環境変数 DATABASE_URL で決まります。未設定なら server/ と同じ場所の itopo-server.db を使います。
"""
from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Integer, MetaData, String, Table, Text,
    create_engine, event, func,
)

metadata = MetaData()

users = Table(
    "users", metadata,
    Column("id", Integer, primary_key=True),
    Column("username", String(64), nullable=False, unique=True),
    Column("display_name", String(100), nullable=False, default=""),
    Column("password_hash", String(255), nullable=False),
    Column("role", String(16), nullable=False, default="user"),  # "admin" か "user"
    Column("active", Boolean, nullable=False, default=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

offers = Table(
    "offers", metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(200), nullable=False),
    Column("reward", String(100), nullable=False, default=""),
    Column("description", Text, nullable=False, default=""),
    Column("conditions", Text, nullable=False, default=""),
    Column("url", Text, nullable=False),
    Column("selector", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

assignments = Table(
    "assignments", metadata,
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("offer_id", Integer, ForeignKey("offers.id", ondelete="CASCADE"), primary_key=True),
)

sessions = Table(
    "sessions", metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
)


def database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url and os.environ.get("RENDER"):
        # Render のディスクは再起動で消えるので、SQLite で動かすとアカウントや案件が消えてしまう
        raise RuntimeError("DATABASE_URL が設定されていません。Render の Environment に"
                           " データベースの Internal Database URL を設定してください。")
    if not url:
        return "sqlite:///" + str(Path(__file__).resolve().parent / "itopo-server.db")
    return normalize_url(url)


def normalize_url(url: str) -> str:
    """Render などが出す postgres:// 形式を SQLAlchemy + psycopg 3 用に直す"""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def make_engine(url: str | None = None):
    url = normalize_url(url) if url else database_url()
    kwargs = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # SQLite は外部キー（削除の連動）を明示的に有効にする必要がある
            dbapi_conn.execute("PRAGMA foreign_keys=ON")
    metadata.create_all(engine)
    return engine
