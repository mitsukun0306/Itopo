"""アプリ側の接続部分（ApiClient）を、本物のサーバーを手元で起動して確認する"""
import socket
import threading
import time

import pytest
import uvicorn

from api_client import ApiClient, ApiError, Offer
from server import db
from server.app import create_app, create_user


@pytest.fixture
def server_url(tmp_path):
    engine = db.make_engine(f"sqlite:///{tmp_path / 'c.db'}")
    with engine.begin() as conn:
        create_user(conn, "admin", "adminpass1", "管理者", "admin")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(engine), host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(5)


def test_admin_and_user_flow(server_url):
    admin = ApiClient(server_url)
    me = admin.login("admin", "adminpass1")
    assert me.is_admin

    o1 = admin.create_offer(Offer(name="A", url="https://a.jp/", selector="#b", reward="100pt", description="説明"))
    o2 = admin.create_offer(Offer(name="B", url="https://b.jp/", selector="#b"))
    taro = admin.create_user("taro", "taropass1", "太郎")
    assert admin.set_assignments(taro.id, [o1.id]) == [o1.id]
    o1.conditions = "初回のみ"
    assert admin.update_offer(o1).conditions == "初回のみ"
    assert [u.username for u in admin.list_users()] == ["admin", "taro"]

    user = ApiClient(server_url)
    assert not user.login("taro", "taropass1").is_admin
    offers = user.my_offers()
    assert [o.name for o in offers] == ["A"] and offers[0].reward == "100pt"
    with pytest.raises(ApiError) as e:
        user.list_offers()
    assert e.value.status == 403

    admin.delete_offer(o2.id)
    assert [o.name for o in admin.list_offers()] == ["A"]
    admin.update_user(taro.id, active=False)
    with pytest.raises(ApiError) as e:
        user.my_offers()
    assert e.value.status == 401

    user.logout()
    admin.logout()
    assert admin.token is None


def test_wrong_password_message(server_url):
    c = ApiClient(server_url)
    with pytest.raises(ApiError) as e:
        c.login("admin", "wrongpass")
    assert "パスワード" in str(e.value)


def test_unreachable_server_message():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    c = ApiClient(f"http://127.0.0.1:{port}")
    with pytest.raises(ApiError) as e:
        c.login("a", "b")
    assert "接続できません" in str(e.value)


def test_site_and_login_info(server_url):
    from api_client import Site
    admin = ApiClient(server_url)
    admin.login("admin", "adminpass1")
    site = admin.create_site(Site(name="P", login_url="https://p.jp/login"))
    offer = admin.create_offer(Offer(name="A", url="https://p.jp/a", selector="#b", site_id=site.id))
    taro = admin.create_user("taro", "taropass1")
    admin.set_assignments(taro.id, [offer.id])

    user = ApiClient(server_url)
    user.login("taro", "taropass1")
    assert "ログイン情報が登録されていない" in user.offer_login(offer.id)  # 未登録
    admin.set_credential(site.id, 0, "shared@p.jp", "pw")
    assert admin.list_credentials(site.id) == {0: "shared@p.jp"}
    assert admin.list_sites()[0].has_shared_login
    info = user.offer_login(offer.id)
    assert info["login_id"] == "shared@p.jp" and info["password"] == "pw"
    assert user.my_offers()[0].site_id == site.id
    admin.delete_credential(site.id, 0)
    assert isinstance(user.offer_login(offer.id), str)
    site.submit_selector = "#go"
    assert admin.update_site(site).submit_selector == "#go"
    assert admin.delete_site(site.id)


def test_auto_assign_status_and_balance(server_url):
    admin = ApiClient(server_url)
    admin.login("admin", "adminpass1")
    taro = admin.create_user("taro", "taropass1", "太郎")
    admin.create_user("test", "testpass1", "テスト")
    a = admin.create_offer(Offer(name="A", url="https://a.jp/", selector="#b"))
    b = admin.create_offer(Offer(name="B", url="https://b.jp/", selector="#b", status="in_progress"))
    assert b.status == "in_progress"
    got = admin.auto_assign()["assigned"]
    assert got == [{"offer_id": a.id, "user_id": taro.id}]
    assert admin.update_user(taro.id, confirmed_balance=500).confirmed_balance == 500
    user = ApiClient(server_url)
    user.login("taro", "taropass1")
    assert user.me().confirmed_balance == 500
