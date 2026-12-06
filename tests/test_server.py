"""共有サーバーのテスト（ログイン・権限・案件・割り振り）"""
import os

import pytest
from fastapi.testclient import TestClient

from server import db
from server.app import create_app, create_user
from server.security import hash_password, verify_password

OFFER = {"name": "案件A", "reward": "1,000pt", "description": "説明", "conditions": "条件",
         "url": "https://example.co.jp/a", "selector": "#get-btn"}


@pytest.fixture
def engine(tmp_path):
    # TEST_DATABASE_URL を設定すると PostgreSQL でも同じテストを流せる（Render と同じ種類のDB）
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        db.metadata.drop_all(db.make_engine(url))
    e = db.make_engine(url or f"sqlite:///{tmp_path / 'test.db'}")
    with e.begin() as conn:
        create_user(conn, "admin", "adminpass1", "管理者", "admin")
    return e


@pytest.fixture
def client(engine):
    return TestClient(create_app(engine))


def login(client, username, password):
    r = client.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


@pytest.fixture
def admin(client):
    return login(client, "admin", "adminpass1")


def make_user(client, admin, username="taro", password="taropass1", role="user"):
    r = client.post("/api/admin/users", headers=admin,
                    json={"username": username, "password": password, "display_name": "太郎", "role": role})
    assert r.status_code == 201, r.text
    return r.json()


def make_offer(client, admin, **kw):
    r = client.post("/api/admin/offers", headers=admin, json={**OFFER, **kw})
    assert r.status_code == 201, r.text
    return r.json()


# ---------- パスワード ----------
def test_password_is_hashed_and_verified():
    h = hash_password("secret123")
    assert "secret123" not in h and h.startswith("scrypt$")
    assert verify_password("secret123", h)
    assert not verify_password("secret124", h)
    assert not verify_password("secret123", "garbage")
    assert hash_password("secret123") != h  # ソルトが毎回違う


def test_password_not_stored_in_plain_text(client, admin, engine):
    make_user(client, admin)
    with engine.connect() as conn:
        for row in conn.execute(db.users.select()):
            assert "taropass1" not in row.password_hash


# ---------- ログイン ----------
def test_login_wrong_password(client):
    r = client.post("/api/login", json={"username": "admin", "password": "nope"})
    assert r.status_code == 401


def test_login_unknown_user(client):
    r = client.post("/api/login", json={"username": "ghost", "password": "whatever1"})
    assert r.status_code == 401


def test_me_requires_login(client):
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Bearer bad"}).status_code == 401


def test_logout_invalidates_token(client, admin):
    assert client.get("/api/me", headers=admin).status_code == 200
    client.post("/api/logout", headers=admin)
    assert client.get("/api/me", headers=admin).status_code == 401


def test_lockout_after_repeated_failures(client):
    for _ in range(5):
        client.post("/api/login", json={"username": "admin", "password": "wrong"})
    # 正しいパスワードでもしばらくは入れない
    r = client.post("/api/login", json={"username": "admin", "password": "adminpass1"})
    assert r.status_code == 429


def test_no_self_registration_endpoint(client):
    for path in ("/api/register", "/api/signup", "/api/users"):
        assert client.post(path, json={"username": "x", "password": "yyyyyyyy"}).status_code in (404, 405)


def test_bootstrap_admin_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", "boss")
    monkeypatch.setenv("ADMIN_PASSWORD", "bosspass1")
    c = TestClient(create_app(db.make_engine(f"sqlite:///{tmp_path / 'b.db'}")))
    r = c.post("/api/login", json={"username": "boss", "password": "bosspass1"})
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"


# ---------- 権限 ----------
ADMIN_ENDPOINTS = [
    ("get", "/api/admin/offers", None),
    ("post", "/api/admin/offers", OFFER),
    ("put", "/api/admin/offers/1", OFFER),
    ("delete", "/api/admin/offers/1", None),
    ("get", "/api/admin/users", None),
    ("post", "/api/admin/users", {"username": "evil", "password": "evilpass1"}),
    ("patch", "/api/admin/users/1", {"role": "user"}),
    ("get", "/api/admin/users/1/offers", None),
    ("put", "/api/admin/users/2/offers", {"offer_ids": []}),
]


@pytest.mark.parametrize("method, path, body", ADMIN_ENDPOINTS)
def test_regular_user_cannot_use_admin_api(client, admin, method, path, body):
    make_offer(client, admin)
    make_user(client, admin)
    user = login(client, "taro", "taropass1")
    kwargs = {"json": body} if body is not None else {}
    assert getattr(client, method)(path, headers=user, **kwargs).status_code == 403
    assert getattr(client, method)(path, **kwargs).status_code == 401  # 未ログイン


def test_user_sees_only_assigned_offers(client, admin):
    a = make_offer(client, admin, name="A")
    b = make_offer(client, admin, name="B")
    taro = make_user(client, admin)
    hanako = make_user(client, admin, "hanako", "hanakopass1")
    client.put(f"/api/admin/users/{taro['id']}/offers", headers=admin, json={"offer_ids": [a["id"]]})
    client.put(f"/api/admin/users/{hanako['id']}/offers", headers=admin, json={"offer_ids": [a["id"], b["id"]]})

    t = login(client, "taro", "taropass1")
    assert [o["name"] for o in client.get("/api/my/offers", headers=t).json()] == ["A"]
    assert client.get(f"/api/my/offers/{a['id']}", headers=t).json()["reward"] == "1,000pt"
    assert client.get(f"/api/my/offers/{b['id']}", headers=t).status_code == 404

    h = login(client, "hanako", "hanakopass1")
    assert [o["name"] for o in client.get("/api/my/offers", headers=h).json()] == ["A", "B"]


# ---------- 管理者の操作 ----------
def test_offer_crud(client, admin):
    o = make_offer(client, admin)
    assert o["name"] == "案件A" and o["conditions"] == "条件"
    r = client.put(f"/api/admin/offers/{o['id']}", headers=admin, json={**OFFER, "reward": "2,000pt"})
    assert r.json()["reward"] == "2,000pt"
    assert client.delete(f"/api/admin/offers/{o['id']}", headers=admin).status_code == 200
    assert client.get("/api/admin/offers", headers=admin).json() == []
    assert client.put(f"/api/admin/offers/{o['id']}", headers=admin, json=OFFER).status_code == 404


def test_offer_requires_url_and_selector(client, admin):
    r = client.post("/api/admin/offers", headers=admin, json={**OFFER, "selector": ""})
    assert r.status_code == 422


def test_deleting_offer_removes_assignment(client, admin):
    o = make_offer(client, admin)
    u = make_user(client, admin)
    client.put(f"/api/admin/users/{u['id']}/offers", headers=admin, json={"offer_ids": [o["id"]]})
    client.delete(f"/api/admin/offers/{o['id']}", headers=admin)
    assert client.get(f"/api/admin/users/{u['id']}/offers", headers=admin).json() == {"offer_ids": []}


def test_assign_unknown_offer_rejected(client, admin):
    u = make_user(client, admin)
    r = client.put(f"/api/admin/users/{u['id']}/offers", headers=admin, json={"offer_ids": [999]})
    assert r.status_code == 400


def test_duplicate_username_rejected(client, admin):
    make_user(client, admin)
    r = client.post("/api/admin/users", headers=admin, json={"username": "taro", "password": "otherpass1"})
    assert r.status_code == 409


@pytest.mark.parametrize("username, password", [("ab", "longenough1"), ("日本語", "longenough1"), ("okname", "short")])
def test_invalid_new_user_rejected(client, admin, username, password):
    r = client.post("/api/admin/users", headers=admin, json={"username": username, "password": password})
    assert r.status_code == 400


def test_disabled_user_cannot_login_and_is_logged_out(client, admin):
    u = make_user(client, admin)
    t = login(client, "taro", "taropass1")
    client.patch(f"/api/admin/users/{u['id']}", headers=admin, json={"active": False})
    assert client.get("/api/my/offers", headers=t).status_code == 401
    r = client.post("/api/login", json={"username": "taro", "password": "taropass1"})
    assert r.status_code == 401
    client.patch(f"/api/admin/users/{u['id']}", headers=admin, json={"active": True})
    login(client, "taro", "taropass1")


def test_password_reset_by_admin(client, admin):
    u = make_user(client, admin)
    client.patch(f"/api/admin/users/{u['id']}", headers=admin, json={"password": "newpass123"})
    assert client.post("/api/login", json={"username": "taro", "password": "taropass1"}).status_code == 401
    login(client, "taro", "newpass123")


def test_cannot_remove_last_admin(client, admin):
    me = client.get("/api/me", headers=admin).json()
    assert client.patch(f"/api/admin/users/{me['id']}", headers=admin, json={"active": False}).status_code == 400
    assert client.patch(f"/api/admin/users/{me['id']}", headers=admin, json={"role": "user"}).status_code == 400
    # 2人目の管理者がいれば外せる
    make_user(client, admin, "admin2", "admin2pass", role="admin")
    assert client.patch(f"/api/admin/users/{me['id']}", headers=admin, json={"role": "user"}).status_code == 200


def test_database_url_conversion(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@host/db")
    assert db.database_url() == "postgresql+psycopg://u:p@host/db"
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host/db")
    assert db.database_url() == "postgresql+psycopg://u:p@host/db"


def test_render_without_database_url_refuses_to_start(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RENDER", "true")
    with pytest.raises(RuntimeError):
        db.database_url()


# ---------- ポイントサイトのログイン情報 ----------
SITE = {"name": "モッピー", "login_url": "https://ssl.example.jp/login", "username_selector": "#mail",
        "password_selector": "#pass", "submit_selector": "#submit", "logged_out_selector": ".login-link"}


def make_site(client, admin):
    r = client.post("/api/admin/sites", headers=admin, json=SITE)
    assert r.status_code == 201, r.text
    return r.json()


def test_site_login_for_assigned_user(client, admin, engine):
    site = make_site(client, admin)
    o = make_offer(client, admin, site_id=site["id"])
    other = make_offer(client, admin, name="別")
    u = make_user(client, admin)
    client.put(f"/api/admin/users/{u['id']}/offers", headers=admin, json={"offer_ids": [o["id"], other["id"]]})
    t = login(client, "taro", "taropass1")

    # まだログイン情報が無い
    assert client.get(f"/api/my/offers/{o['id']}/login", headers=t).status_code == 404
    # 全員共通 → 本人用 の順に優先
    client.put(f"/api/admin/sites/{site['id']}/credentials/0", headers=admin,
               json={"login_id": "shared@example.jp", "password": "sharedpw"})
    assert client.get(f"/api/my/offers/{o['id']}/login", headers=t).json()["login_id"] == "shared@example.jp"
    client.put(f"/api/admin/sites/{site['id']}/credentials/{u['id']}", headers=admin,
               json={"login_id": "taro@example.jp", "password": "taro-point-pw"})
    info = client.get(f"/api/my/offers/{o['id']}/login", headers=t).json()
    assert info["login_id"] == "taro@example.jp" and info["password"] == "taro-point-pw"
    assert info["login_url"] == SITE["login_url"] and info["password_selector"] == "#pass"
    # 案件一覧には未ログインの目印が付く（サイト未設定の案件は空）
    marks = {o["name"]: o["logged_out_selector"] for o in client.get("/api/my/offers", headers=t).json()}
    assert marks == {"案件A": ".login-link", "別": ""}

    # サイト未設定の案件には無い
    assert client.get(f"/api/my/offers/{other['id']}/login", headers=t).status_code == 404

    # DB には暗号化されて保存される
    with engine.connect() as conn:
        dump = " ".join(str(v) for r in conn.execute(db.site_credentials.select()) for v in r)
        dump += " ".join(str(v) for r in conn.execute(db.sites.select()) for v in r)
    assert "taro-point-pw" not in dump and "sharedpw" not in dump and "taro@example.jp" not in dump

    # 管理者の一覧にパスワードは出ない
    creds = client.get(f"/api/admin/sites/{site['id']}/credentials", headers=admin).json()
    assert creds == [{"user_id": 0, "login_id": "shared@example.jp"},
                     {"user_id": u["id"], "login_id": "taro@example.jp"}]


def test_site_login_not_for_unassigned_offer(client, admin):
    site = make_site(client, admin)
    o = make_offer(client, admin, site_id=site["id"])
    make_user(client, admin)
    client.put(f"/api/admin/sites/{site['id']}/credentials/0", headers=admin,
               json={"login_id": "shared", "password": "pw"})
    t = login(client, "taro", "taropass1")
    assert client.get(f"/api/my/offers/{o['id']}/login", headers=t).status_code == 404


@pytest.mark.parametrize("method, path, body", [
    ("get", "/api/admin/sites", None),
    ("post", "/api/admin/sites", SITE),
    ("get", "/api/admin/sites/1/credentials", None),
    ("put", "/api/admin/sites/1/credentials/2", {"login_id": "x", "password": "y"}),
    ("delete", "/api/admin/sites/1", None),
])
def test_regular_user_cannot_manage_sites(client, admin, method, path, body):
    make_site(client, admin)
    make_user(client, admin)
    t = login(client, "taro", "taropass1")
    kwargs = {"json": body} if body is not None else {}
    assert getattr(client, method)(path, headers=t, **kwargs).status_code == 403


def test_delete_site_unlinks_offers(client, admin):
    site = make_site(client, admin)
    o = make_offer(client, admin, site_id=site["id"])
    client.delete(f"/api/admin/sites/{site['id']}", headers=admin)
    assert client.get("/api/admin/offers", headers=admin).json()[0]["site_id"] is None
    assert client.post("/api/admin/offers", headers=admin, json={**OFFER, "site_id": site["id"]}).status_code == 400
    assert o["site_id"] == site["id"]


def test_migration_adds_site_id_to_old_offers_table(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE offers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, reward TEXT NOT NULL,"
                " description TEXT NOT NULL, conditions TEXT NOT NULL, url TEXT NOT NULL,"
                " selector TEXT NOT NULL, created_at TIMESTAMP)")
    con.execute("CREATE TABLE sites (id INTEGER PRIMARY KEY, name TEXT NOT NULL, login_url TEXT NOT NULL,"
                " username_selector TEXT NOT NULL, password_selector TEXT NOT NULL, submit_selector TEXT NOT NULL,"
                " shared_login_enc TEXT, shared_password_enc TEXT)")
    con.execute("INSERT INTO sites (name, login_url, username_selector, password_selector, submit_selector)"
                " VALUES ('旧サイト', 'https://a.jp/login', '', '', '')")
    con.execute("INSERT INTO offers (name, reward, description, conditions, url, selector)"
                " VALUES ('旧', '', '', '', 'https://a.jp/', '#b')")
    con.commit()
    con.close()
    e = db.make_engine(f"sqlite:///{path}")
    with e.connect() as conn:
        assert conn.execute(db.offers.select()).first().site_id is None
        assert conn.execute(db.sites.select()).first().logged_out_selector == ""


def test_qr_mode_offer(client, admin):
    o = make_offer(client, admin, mode="qr", qr_selector="#qr")
    assert o["mode"] == "qr" and o["qr_selector"] == "#qr"
    assert make_offer(client, admin)["mode"] == "redirect"  # 省略時は従来の「ブラウザで開く」
    r = client.post("/api/admin/offers", headers=admin, json={**OFFER, "mode": "other"})
    assert r.status_code == 422


def test_popup_login_site(client, admin):
    r = client.post("/api/admin/sites", headers=admin,
                    json={"name": "Freecash", "login_url": "", "login_open_selector": "#open-login"})
    assert r.status_code == 201, r.text
    assert r.json()["login_url"] == "" and r.json()["login_open_selector"] == "#open-login"


def test_blind_toggle_per_user(client, admin):
    u = make_user(client, admin)
    assert u["blind_enabled"] is True
    r = client.patch(f"/api/admin/users/{u['id']}", headers=admin, json={"blind_enabled": False})
    assert r.status_code == 200 and r.json()["blind_enabled"] is False
    me = client.get("/api/me", headers=login(client, "taro", "taropass1")).json()
    assert me["blind_enabled"] is False
    listed = {x["username"]: x for x in client.get("/api/admin/users", headers=admin).json()}
    assert listed["taro"]["blind_enabled"] is False and listed["admin"]["blind_enabled"] is True


def test_migration_adds_blind_enabled_to_old_users_table(tmp_path):
    import sqlite3
    path = tmp_path / "old_users.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE,"
                " password_hash TEXT NOT NULL, display_name TEXT NOT NULL, role TEXT NOT NULL,"
                " active BOOLEAN NOT NULL, created_at TIMESTAMP)")
    con.execute("INSERT INTO users (username, password_hash, display_name, role, active)"
                " VALUES ('old', 'x', '', 'user', 1)")
    con.commit()
    con.close()
    e = db.make_engine(f"sqlite:///{path}")
    with e.connect() as conn:
        assert conn.execute(db.users.select()).first().blind_enabled is True


PNG_1PX = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
           "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def test_qr_image_fallback(client, admin):
    o = make_offer(client, admin, mode="qr")
    assert o["qr_image"] == "" and o["qr_image_enabled"] is False
    body = {**{k: o[k] for k in ("name", "url", "selector", "mode")}, "qr_image": PNG_1PX, "qr_image_enabled": True}
    r = client.put(f"/api/admin/offers/{o['id']}", headers=admin, json=body)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["qr_image"] == PNG_1PX and got["qr_image_enabled"] is True
    # 画像なしでオンにはできない・画像以外は拒否
    assert client.put(f"/api/admin/offers/{o['id']}", headers=admin,
                      json={**body, "qr_image": ""}).status_code == 422
    assert client.put(f"/api/admin/offers/{o['id']}", headers=admin,
                      json={**body, "qr_image": "javascript:alert(1)"}).status_code == 422
    u = make_user(client, admin)
    client.put(f"/api/admin/users/{u['id']}/offers", headers=admin, json={"offer_ids": [o["id"]]})
    mine = client.get("/api/my/offers", headers=login(client, "taro", "taropass1")).json()
    assert mine[0]["qr_image_enabled"] is True and mine[0]["qr_image"] == PNG_1PX


def test_auto_assign_evenly_skipping_test_user_and_flagged_offers(client, admin):
    taro = make_user(client, admin, "taro")
    hanako = make_user(client, admin, "hanako", "hanakopass1")
    make_user(client, admin, "test", "testpass1")
    make_user(client, admin, "boss", "bosspass1", role="admin")
    pre = make_offer(client, admin, name="既に割り振り済み")
    client.put(f"/api/admin/users/{taro['id']}/offers", headers=admin, json={"offer_ids": [pre["id"]]})
    todo = [make_offer(client, admin, name=f"新{i}")["id"] for i in range(5)]
    doing = make_offer(client, admin, name="進行中", status="in_progress")
    done = make_offer(client, admin, name="完了", status="done")
    assert doing["status"] == "in_progress"
    r = client.post("/api/admin/auto-assign", headers=admin)
    assert r.status_code == 200, r.text
    got = r.json()["assigned"]
    assert sorted(a["offer_id"] for a in got) == todo
    users_got = {a["user_id"] for a in got}
    assert users_got == {taro["id"], hanako["id"]}  # test・管理者には割り振らない
    n_taro = len(client.get(f"/api/admin/users/{taro['id']}/offers", headers=admin).json()["offer_ids"])
    n_hanako = len(client.get(f"/api/admin/users/{hanako['id']}/offers", headers=admin).json()["offer_ids"])
    assert (n_taro, n_hanako) == (3, 3)  # 既存の1件も含めて均等
    for oid in (doing["id"], done["id"]):
        assert all(a["offer_id"] != oid for a in got)
    # もう一度実行しても、未割り振りが無ければ何もしない
    assert client.post("/api/admin/auto-assign", headers=admin).json()["assigned"] == []
    # 一般ユーザーは実行できない
    assert client.post("/api/admin/auto-assign", headers=login(client, "taro", "taropass1")).status_code == 403


def test_confirmed_balance_per_user(client, admin):
    u = make_user(client, admin)
    assert u["confirmed_balance"] == 0
    r = client.patch(f"/api/admin/users/{u['id']}", headers=admin, json={"confirmed_balance": 12345})
    assert r.status_code == 200 and r.json()["confirmed_balance"] == 12345
    assert client.get("/api/me", headers=login(client, "taro", "taropass1")).json()["confirmed_balance"] == 12345
    assert client.patch(f"/api/admin/users/{u['id']}", headers=admin,
                        json={"confirmed_balance": -1}).status_code == 422
