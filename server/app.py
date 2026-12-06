"""いとPO 共有サーバー（FastAPI）。

- ログインするとトークンを返し、以降のリクエストは Authorization: Bearer <トークン> で本人確認する
- 一般ユーザーは「自分に割り振られた案件」だけ見られる
- 案件・ユーザー・割り振りの変更は管理者だけ（/api/admin/... はすべてサーバー側で管理者か確認する）
- 新規登録の窓口は無い。最初の管理者は環境変数 ADMIN_USERNAME / ADMIN_PASSWORD か
  `python -m server.manage create-admin` で作る
"""
from __future__ import annotations

import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from . import db
from .crypto import decrypt, encrypt
from .security import MIN_PASSWORD_LENGTH, hash_password, new_token, token_digest, verify_password

SESSION_HOURS = 24
MAX_FAILURES = 5          # 同じユーザー名でこの回数続けて失敗すると…
LOCK_SECONDS = 5 * 60     # …この秒数ログインできなくなる
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{3,64}$")


# ---------- 入出力の形 ----------
class LoginIn(BaseModel):
    username: str
    password: str


class OfferIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    reward: str = Field(default="", max_length=100)
    description: str = ""
    conditions: str = ""
    url: str = Field(min_length=1)
    selector: str = Field(min_length=1)
    site_id: int | None = None
    mode: str = Field(default="redirect", pattern="^(redirect|qr)$")
    qr_selector: str = ""
    # 代替表示用のQR画像（data:image/png;base64,... など。最大およそ2MB）
    qr_image: str = Field(default="", max_length=3_000_000,
                          pattern=r"^(|data:image/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+)$")
    qr_image_enabled: bool = False
    status: str = Field(default="todo", pattern="^(todo|in_progress|done)$")

    @model_validator(mode="after")
    def _image_required(self):
        if self.qr_image_enabled and not self.qr_image:
            raise ValueError("QR画像を表示するには画像を登録してください")
        return self


class SiteIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    login_url: str = ""  # 空ならポップアップ型（今のページでログインボタンを押して開く）
    username_selector: str = ""
    password_selector: str = ""
    submit_selector: str = ""
    logged_out_selector: str = ""
    login_open_selector: str = ""


class CredentialIn(BaseModel):
    login_id: str = Field(min_length=1)
    password: str = Field(min_length=1)


class UserCreate(BaseModel):
    username: str
    password: str
    display_name: str = ""
    role: str = "user"


class UserUpdate(BaseModel):
    display_name: str | None = None
    role: str | None = None
    active: bool | None = None
    password: str | None = None
    blind_enabled: bool | None = None
    confirmed_balance: int | None = Field(default=None, ge=0, le=2_000_000_000)


class AssignIn(BaseModel):
    offer_ids: list[int]


def _user_out(row) -> dict:
    return {"id": row.id, "username": row.username, "display_name": row.display_name,
            "role": row.role, "active": bool(row.active), "blind_enabled": bool(row.blind_enabled),
            "confirmed_balance": row.confirmed_balance}


def _offer_out(row) -> dict:
    return {"id": row.id, "name": row.name, "reward": row.reward, "description": row.description,
            "conditions": row.conditions, "url": row.url, "selector": row.selector,
            "site_id": row.site_id, "mode": row.mode, "qr_selector": row.qr_selector,
            "qr_image": row.qr_image, "qr_image_enabled": bool(row.qr_image_enabled),
            "status": row.status,
            # 未ログインの目印（アプリが案件ページで使う）。サイト未設定なら空
            "logged_out_selector": getattr(row, "logged_out_selector", None) or ""}


def _site_out(row) -> dict:
    return {"id": row.id, "name": row.name, "login_url": row.login_url,
            "username_selector": row.username_selector, "password_selector": row.password_selector,
            "submit_selector": row.submit_selector, "logged_out_selector": row.logged_out_selector,
            "login_open_selector": row.login_open_selector,
            "has_shared_login": row.shared_login_enc is not None}


def _check_password(pw: str):
    if len(pw) < MIN_PASSWORD_LENGTH:
        raise HTTPException(400, f"パスワードは{MIN_PASSWORD_LENGTH}文字以上にしてください")


def _check_role(role: str):
    if role not in ("admin", "user"):
        raise HTTPException(400, "role は admin か user です")


def create_user(conn, username: str, password: str, display_name: str = "", role: str = "user") -> int:
    if not USERNAME_RE.match(username):
        raise HTTPException(400, "ユーザー名は半角英数字と _ . - の3〜64文字にしてください")
    _check_password(password)
    _check_role(role)
    try:
        res = conn.execute(insert(db.users).values(
            username=username, display_name=display_name or username,
            password_hash=hash_password(password), role=role, active=True))
    except IntegrityError:
        raise HTTPException(409, "そのユーザー名は既に使われています")
    return res.inserted_primary_key[0]


def _bootstrap_admin(engine):
    username = os.environ.get("ADMIN_USERNAME", "").strip()
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not (username and password):
        return
    with engine.begin() as conn:
        if conn.execute(select(func.count()).select_from(db.users)).scalar() == 0:
            create_user(conn, username, password, "管理者", "admin")


def create_app(engine=None) -> FastAPI:
    engine = engine or db.make_engine()
    _bootstrap_admin(engine)
    app = FastAPI(title="いとPO サーバー", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine = engine
    failures: dict[str, tuple[int, float]] = {}
    lock = threading.Lock()

    def conn_dep():
        with engine.begin() as conn:
            yield conn

    def current_user(authorization: str = Header(default=""), conn=Depends(conn_dep)):
        if not authorization.startswith("Bearer "):
            raise HTTPException(401, "ログインしてください")
        row = conn.execute(
            select(db.users, db.sessions.c.expires_at)
            .join(db.sessions, db.sessions.c.user_id == db.users.c.id)
            .where(db.sessions.c.token_hash == token_digest(authorization[7:]))
        ).first()
        if row is None or not row.active or _aware(row.expires_at) < _now():
            raise HTTPException(401, "ログインの有効期限が切れました。もう一度ログインしてください")
        return row

    def admin_user(user=Depends(current_user)):
        if user.role != "admin":
            raise HTTPException(403, "管理者だけが使える機能です")
        return user

    # ---------- ログイン ----------
    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/api/login")
    def login(body: LoginIn, conn=Depends(conn_dep)):
        key = body.username.lower()
        with lock:
            count, until = failures.get(key, (0, 0.0))
            if until > time.time():
                raise HTTPException(429, "失敗が続いたため、しばらく待ってからログインしてください")
        row = conn.execute(select(db.users).where(db.users.c.username == body.username)).first()
        ok = row is not None and verify_password(body.password, row.password_hash) and row.active
        if not ok:
            with lock:
                count += 1
                failures[key] = (0, time.time() + LOCK_SECONDS) if count >= MAX_FAILURES else (count, 0.0)
            raise HTTPException(401, "ユーザー名かパスワードが違います")
        with lock:
            failures.pop(key, None)
        token = new_token()
        conn.execute(delete(db.sessions).where(db.sessions.c.expires_at < _now()))
        conn.execute(insert(db.sessions).values(
            token_hash=token_digest(token), user_id=row.id,
            expires_at=_now() + timedelta(hours=SESSION_HOURS)))
        return {"token": token, "user": _user_out(row)}

    @app.post("/api/logout")
    def logout(authorization: str = Header(default=""), conn=Depends(conn_dep)):
        if authorization.startswith("Bearer "):
            conn.execute(delete(db.sessions).where(
                db.sessions.c.token_hash == token_digest(authorization[7:])))
        return {"ok": True}

    @app.get("/api/me")
    def me(user=Depends(current_user)):
        return _user_out(user)

    # ---------- 一般ユーザー（自分の案件だけ） ----------
    def _offers_select():
        return (select(db.offers, db.sites.c.logged_out_selector)
                .outerjoin(db.sites, db.sites.c.id == db.offers.c.site_id))

    def _my_offers_query(user):
        return (_offers_select()
                .join(db.assignments, db.assignments.c.offer_id == db.offers.c.id)
                .where(db.assignments.c.user_id == user.id)
                .order_by(db.offers.c.id))

    @app.get("/api/my/offers")
    def my_offers(user=Depends(current_user), conn=Depends(conn_dep)):
        return [_offer_out(r) for r in conn.execute(_my_offers_query(user))]

    @app.get("/api/my/offers/{offer_id}")
    def my_offer(offer_id: int, user=Depends(current_user), conn=Depends(conn_dep)):
        row = conn.execute(_my_offers_query(user).where(db.offers.c.id == offer_id)).first()
        if row is None:
            raise HTTPException(404, "案件が見つかりません")
        return _offer_out(row)

    @app.get("/api/my/offers/{offer_id}/login")
    def my_offer_login(offer_id: int, user=Depends(current_user), conn=Depends(conn_dep)):
        """割り振られた案件のポイントサイトに自動ログインするための情報（本人の分か全員共通の分）"""
        offer = conn.execute(_my_offers_query(user).where(db.offers.c.id == offer_id)).first()
        if offer is None or offer.site_id is None:
            # ユーザーの画面にそのまま出る文言（「ポイントサイト」という言葉は使わない）
            raise HTTPException(404, "この案件は自動ログインの設定がないため、自動ログインできません"
                                     "（管理者に設定を依頼してください）")
        site = conn.execute(select(db.sites).where(db.sites.c.id == offer.site_id)).first()
        cred = conn.execute(select(db.site_credentials).where(
            db.site_credentials.c.site_id == site.id, db.site_credentials.c.user_id == user.id)).first()
        if cred is not None:
            login_enc, password_enc = cred.login_enc, cred.password_enc
        elif site.shared_login_enc is not None:
            login_enc, password_enc = site.shared_login_enc, site.shared_password_enc
        else:
            raise HTTPException(404, "ログイン情報が登録されていないため、自動ログインできません"
                                     "（管理者に登録を依頼してください）")
        return {**_site_out(site), "login_id": decrypt(login_enc), "password": decrypt(password_enc)}

    # ---------- 管理者: 案件 ----------
    @app.get("/api/admin/offers")
    def admin_list_offers(_=Depends(admin_user), conn=Depends(conn_dep)):
        return [_offer_out(r) for r in conn.execute(_offers_select().order_by(db.offers.c.id))]

    @app.post("/api/admin/offers", status_code=201)
    def admin_create_offer(body: OfferIn, _=Depends(admin_user), conn=Depends(conn_dep)):
        _check_site(conn, body.site_id)
        new_id = conn.execute(insert(db.offers).values(**body.model_dump())).inserted_primary_key[0]
        return _offer_out(conn.execute(_offers_select().where(db.offers.c.id == new_id)).first())

    @app.put("/api/admin/offers/{offer_id}")
    def admin_update_offer(offer_id: int, body: OfferIn, _=Depends(admin_user), conn=Depends(conn_dep)):
        _check_site(conn, body.site_id)
        res = conn.execute(update(db.offers).where(db.offers.c.id == offer_id).values(**body.model_dump()))
        if res.rowcount == 0:
            raise HTTPException(404, "案件が見つかりません")
        return _offer_out(conn.execute(_offers_select().where(db.offers.c.id == offer_id)).first())

    @app.delete("/api/admin/offers/{offer_id}")
    def admin_delete_offer(offer_id: int, _=Depends(admin_user), conn=Depends(conn_dep)):
        conn.execute(delete(db.assignments).where(db.assignments.c.offer_id == offer_id))
        if conn.execute(delete(db.offers).where(db.offers.c.id == offer_id)).rowcount == 0:
            raise HTTPException(404, "案件が見つかりません")
        return {"ok": True}

    # ---------- 管理者: ポイントサイトとログイン情報 ----------
    def _check_site(conn, site_id):
        if site_id is not None and conn.execute(
                select(db.sites.c.id).where(db.sites.c.id == site_id)).first() is None:
            raise HTTPException(400, "存在しないポイントサイトです")

    def _get_site(conn, site_id):
        row = conn.execute(select(db.sites).where(db.sites.c.id == site_id)).first()
        if row is None:
            raise HTTPException(404, "ポイントサイトが見つかりません")
        return row

    @app.get("/api/admin/sites")
    def admin_list_sites(_=Depends(admin_user), conn=Depends(conn_dep)):
        return [_site_out(r) for r in conn.execute(select(db.sites).order_by(db.sites.c.id))]

    @app.post("/api/admin/sites", status_code=201)
    def admin_create_site(body: SiteIn, _=Depends(admin_user), conn=Depends(conn_dep)):
        new_id = conn.execute(insert(db.sites).values(**body.model_dump())).inserted_primary_key[0]
        return _site_out(_get_site(conn, new_id))

    @app.put("/api/admin/sites/{site_id}")
    def admin_update_site(site_id: int, body: SiteIn, _=Depends(admin_user), conn=Depends(conn_dep)):
        _get_site(conn, site_id)
        conn.execute(update(db.sites).where(db.sites.c.id == site_id).values(**body.model_dump()))
        return _site_out(_get_site(conn, site_id))

    @app.delete("/api/admin/sites/{site_id}")
    def admin_delete_site(site_id: int, _=Depends(admin_user), conn=Depends(conn_dep)):
        _get_site(conn, site_id)
        conn.execute(update(db.offers).where(db.offers.c.site_id == site_id).values(site_id=None))
        conn.execute(delete(db.site_credentials).where(db.site_credentials.c.site_id == site_id))
        conn.execute(delete(db.sites).where(db.sites.c.id == site_id))
        return {"ok": True}

    @app.get("/api/admin/sites/{site_id}/credentials")
    def admin_list_credentials(site_id: int, _=Depends(admin_user), conn=Depends(conn_dep)):
        """登録済みのログインID（パスワードは返さない）。user_id 0 は全員共通"""
        site = _get_site(conn, site_id)
        out = []
        if site.shared_login_enc is not None:
            out.append({"user_id": 0, "login_id": decrypt(site.shared_login_enc)})
        for r in conn.execute(select(db.site_credentials).where(db.site_credentials.c.site_id == site_id)
                              .order_by(db.site_credentials.c.user_id)):
            out.append({"user_id": r.user_id, "login_id": decrypt(r.login_enc)})
        return out

    @app.put("/api/admin/sites/{site_id}/credentials/{user_id}")
    def admin_set_credential(site_id: int, user_id: int, body: CredentialIn,
                             _=Depends(admin_user), conn=Depends(conn_dep)):
        _get_site(conn, site_id)
        login_enc, password_enc = encrypt(body.login_id), encrypt(body.password)
        if user_id == 0:
            conn.execute(update(db.sites).where(db.sites.c.id == site_id).values(
                shared_login_enc=login_enc, shared_password_enc=password_enc))
        else:
            _require_user(conn, user_id)
            conn.execute(delete(db.site_credentials).where(
                db.site_credentials.c.site_id == site_id, db.site_credentials.c.user_id == user_id))
            conn.execute(insert(db.site_credentials).values(
                site_id=site_id, user_id=user_id, login_enc=login_enc, password_enc=password_enc))
        return {"ok": True}

    @app.delete("/api/admin/sites/{site_id}/credentials/{user_id}")
    def admin_delete_credential(site_id: int, user_id: int, _=Depends(admin_user), conn=Depends(conn_dep)):
        _get_site(conn, site_id)
        if user_id == 0:
            conn.execute(update(db.sites).where(db.sites.c.id == site_id).values(
                shared_login_enc=None, shared_password_enc=None))
        else:
            conn.execute(delete(db.site_credentials).where(
                db.site_credentials.c.site_id == site_id, db.site_credentials.c.user_id == user_id))
        return {"ok": True}

    # ---------- 管理者: ユーザー ----------
    @app.get("/api/admin/users")
    def admin_list_users(_=Depends(admin_user), conn=Depends(conn_dep)):
        return [_user_out(r) for r in conn.execute(select(db.users).order_by(db.users.c.id))]

    @app.post("/api/admin/users", status_code=201)
    def admin_create_user(body: UserCreate, _=Depends(admin_user), conn=Depends(conn_dep)):
        new_id = create_user(conn, body.username.strip(), body.password, body.display_name.strip(), body.role)
        return _user_out(conn.execute(select(db.users).where(db.users.c.id == new_id)).first())

    @app.patch("/api/admin/users/{user_id}")
    def admin_update_user(user_id: int, body: UserUpdate, _=Depends(admin_user), conn=Depends(conn_dep)):
        row = conn.execute(select(db.users).where(db.users.c.id == user_id)).first()
        if row is None:
            raise HTTPException(404, "ユーザーが見つかりません")
        values = {}
        if body.display_name is not None:
            values["display_name"] = body.display_name.strip() or row.username
        if body.role is not None:
            _check_role(body.role)
            values["role"] = body.role
        if body.active is not None:
            values["active"] = body.active
        if body.blind_enabled is not None:
            values["blind_enabled"] = body.blind_enabled
        if body.confirmed_balance is not None:
            values["confirmed_balance"] = body.confirmed_balance
        if body.password:
            _check_password(body.password)
            values["password_hash"] = hash_password(body.password)
        # 有効な管理者が1人もいなくなる変更は拒否する（誰も管理できなくなるため）
        loses_admin = row.role == "admin" and row.active and (
            values.get("role", "admin") != "admin" or values.get("active", True) is False)
        if loses_admin:
            others = conn.execute(select(func.count()).select_from(db.users).where(
                db.users.c.role == "admin", db.users.c.active.is_(True), db.users.c.id != user_id)).scalar()
            if others == 0:
                raise HTTPException(400, "有効な管理者が1人もいなくなるため変更できません")
        if values:
            conn.execute(update(db.users).where(db.users.c.id == user_id).values(**values))
        # 無効化・権限変更・パスワード変更のときは、そのユーザーのログインを切る
        if {"active", "role", "password_hash"} & values.keys():
            conn.execute(delete(db.sessions).where(db.sessions.c.user_id == user_id))
        return _user_out(conn.execute(select(db.users).where(db.users.c.id == user_id)).first())

    # ---------- 管理者: 割り振り ----------
    def _require_user(conn, user_id):
        if conn.execute(select(db.users.c.id).where(db.users.c.id == user_id)).first() is None:
            raise HTTPException(404, "ユーザーが見つかりません")

    @app.get("/api/admin/users/{user_id}/offers")
    def admin_get_assignments(user_id: int, _=Depends(admin_user), conn=Depends(conn_dep)):
        _require_user(conn, user_id)
        rows = conn.execute(select(db.assignments.c.offer_id).where(db.assignments.c.user_id == user_id))
        return {"offer_ids": sorted(r.offer_id for r in rows)}

    @app.put("/api/admin/users/{user_id}/offers")
    def admin_set_assignments(user_id: int, body: AssignIn, _=Depends(admin_user), conn=Depends(conn_dep)):
        _require_user(conn, user_id)
        ids = sorted(set(body.offer_ids))
        if ids:
            found = {r.id for r in conn.execute(select(db.offers.c.id).where(db.offers.c.id.in_(ids)))}
            if found != set(ids):
                raise HTTPException(400, "存在しない案件が含まれています")
        conn.execute(delete(db.assignments).where(db.assignments.c.user_id == user_id))
        if ids:
            conn.execute(insert(db.assignments), [{"user_id": user_id, "offer_id": i} for i in ids])
        return {"offer_ids": ids}

    @app.post("/api/admin/auto-assign")
    def admin_auto_assign(_=Depends(admin_user), conn=Depends(conn_dep)):
        """まだ誰にも割り振っていない案件を、ユーザーに均等に割り振る。
        - 対象の案件: 割り振りなし、かつ状態が「未着手」（進行中・完了は除く）
        - 対象のユーザー: 有効な一般ユーザー（ユーザー名「test」は除く）
        - 今の割り振り件数が少ない人から順に1件ずつ渡すので、件数がそろう"""
        assigned_ids = select(db.assignments.c.offer_id)
        offer_ids = [r.id for r in conn.execute(
            select(db.offers.c.id).where(db.offers.c.status == "todo", db.offers.c.id.not_in(assigned_ids))
            .order_by(db.offers.c.id))]
        users = [r for r in conn.execute(select(db.users).where(
            db.users.c.role == "user", db.users.c.active.is_(True)).order_by(db.users.c.id))
            if r.username.strip().lower() != AUTO_ASSIGN_EXCLUDED_USER]
        if not users:
            return {"assigned": [], "skipped": len(offer_ids), "message": "割り振れるユーザーがいません"}
        counts = {u.id: 0 for u in users}
        for r in conn.execute(select(db.assignments.c.user_id, func.count().label("n"))
                              .group_by(db.assignments.c.user_id)):
            if r.user_id in counts:
                counts[r.user_id] = r.n
        result = []
        for oid in offer_ids:
            uid = min(counts, key=lambda k: (counts[k], k))
            counts[uid] += 1
            result.append({"offer_id": oid, "user_id": uid})
        if result:
            conn.execute(insert(db.assignments), result)
        return {"assigned": result, "skipped": 0, "message": ""}

    return app


AUTO_ASSIGN_EXCLUDED_USER = "test"  # テスト用アカウントは自動割り振りの対象外


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    # SQLite はタイムゾーンを保存しないので UTC とみなす
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
