"""データベース（ローカルでは SQLite、Render では PostgreSQL）。

接続先は環境変数 DATABASE_URL で決まります。未設定なら server/ と同じ場所の itopo-server.db を使います。
"""
from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Integer, MetaData, String, Table, Text,
    create_engine, event, func, inspect, text,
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
    # 案件ページの読み込み中やログイン中に、ボタン部分を目隠し（メッセージと進行バー）で覆うか
    Column("blind_enabled", Boolean, nullable=False, default=True, server_default=text("true")),
    # 確定済残高（管理者が設定する）
    Column("confirmed_balance", Integer, nullable=False, default=0, server_default=text("0")),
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
    Column("site_id", Integer, ForeignKey("sites.id", ondelete="SET NULL"), nullable=True),
    # 案件の種類: "redirect"（ボタンを押すと標準ブラウザで開く） / "qr"（ボタンを押すと出るQRコードをスマホで読む）
    Column("mode", String(16), nullable=False, default="redirect", server_default="redirect"),
    Column("qr_selector", Text, nullable=False, default="", server_default=""),  # 空なら自動で探す
    # 代替表示: 管理者が登録したQR画像（data URL）。qr_image_enabled がオンならページを読み込まずにこの画像を見せる
    Column("qr_image", Text, nullable=False, default="", server_default=""),
    Column("qr_image_enabled", Boolean, nullable=False, default=False, server_default=text("false")),
    # 案件の状態: "todo"（未着手） / "in_progress"（進行中） / "done"（完了）。進行中・完了は自動割り振りの対象外
    Column("status", String(16), nullable=False, default="todo", server_default="todo"),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

# ポイントサイト（ログイン画面の場所と入力欄）。案件はどのポイントサイトの案件かを site_id で持つ
sites = Table(
    "sites", metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(100), nullable=False),
    Column("login_url", Text, nullable=False),
    Column("username_selector", Text, nullable=False, default=""),  # 空なら自動で探す
    Column("password_selector", Text, nullable=False, default=""),
    Column("submit_selector", Text, nullable=False, default=""),
    # 未ログインのときだけページにある目印（例: ログインリンク）。空なら「獲得ボタンが出ない」で判断
    Column("logged_out_selector", Text, nullable=False, default=""),
    # ログインがポップアップ（URLが変わらない）のサイト用: ログイン画面を開くボタン。空なら「ログイン」の文字で探す
    Column("login_open_selector", Text, nullable=False, default="", server_default=""),
    # 全員共通のログイン情報（ユーザー別が無いときに使う）。暗号化して保存
    Column("shared_login_enc", Text, nullable=True),
    Column("shared_password_enc", Text, nullable=True),
)

# ユーザーごとのポイントサイトのログイン情報（暗号化して保存）
site_credentials = Table(
    "site_credentials", metadata,
    Column("site_id", Integer, ForeignKey("sites.id", ondelete="CASCADE"), primary_key=True),
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("login_enc", Text, nullable=False),
    Column("password_enc", Text, nullable=False),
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
    _migrate(engine)
    return engine


def _migrate(engine):
    """既にあるデータベースに、後から増えた列を足す"""
    cols = {c["name"] for c in inspect(engine).get_columns("offers")}
    if "site_id" not in cols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE offers ADD COLUMN site_id INTEGER REFERENCES sites(id) ON DELETE SET NULL"))
    ucols = {c["name"] for c in inspect(engine).get_columns("users")}
    if "blind_enabled" not in ucols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE users ADD COLUMN blind_enabled BOOLEAN NOT NULL DEFAULT TRUE"))
    if "confirmed_balance" not in ucols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE users ADD COLUMN confirmed_balance INTEGER NOT NULL DEFAULT 0"))
    cols = {c["name"] for c in inspect(engine).get_columns("offers")}
    with engine.begin() as conn:
        if "mode" not in cols:
            conn.execute(text("ALTER TABLE offers ADD COLUMN mode VARCHAR(16) NOT NULL DEFAULT 'redirect'"))
        if "qr_selector" not in cols:
            conn.execute(text("ALTER TABLE offers ADD COLUMN qr_selector TEXT NOT NULL DEFAULT ''"))
        if "qr_image" not in cols:
            conn.execute(text("ALTER TABLE offers ADD COLUMN qr_image TEXT NOT NULL DEFAULT ''"))
        if "qr_image_enabled" not in cols:
            conn.execute(text("ALTER TABLE offers ADD COLUMN qr_image_enabled BOOLEAN NOT NULL DEFAULT FALSE"))
        if "status" not in cols:
            conn.execute(text("ALTER TABLE offers ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT 'todo'"))
    cols = {c["name"] for c in inspect(engine).get_columns("sites")}
    if "logged_out_selector" not in cols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE sites ADD COLUMN logged_out_selector TEXT NOT NULL DEFAULT ''"))
    if "login_open_selector" not in cols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE sites ADD COLUMN login_open_selector TEXT NOT NULL DEFAULT ''"))
