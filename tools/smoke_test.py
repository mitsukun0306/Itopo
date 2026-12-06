"""アプリを実際に起動して、testpages/ のテストページで動作を自動確認するスクリプト。

使い方（リポジトリ直下で）:  python tools/smoke_test.py

- testpages/ をローカルサーバー (http://localhost:8765) で配信します
- いとPO サーバーも一時データベースで起動し、テスト用の管理者・ユーザー・案件を登録します
- 本物の Cookie 等を汚さないよう、一時フォルダをホームとして使います
- 外部ブラウザは実際には開かず、「開こうとしたURL」を記録して確認します
- ボタンのクリックはこのテスト内でのみ JavaScript で行います（アプリ本体は自動クリックしません）
"""
import functools
import http.server
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

# Windows の英語環境（GitHub のビルド機など）でも日本語の結果を表示できるようにする
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parent.parent
PAGES = ROOT / "testpages"
PORT = 8765
sys.path.insert(0, str(ROOT))

# 本物のプロフィール (~/.point-client) を使わないようにホームを差し替える
_tmp_home = tempfile.mkdtemp(prefix="itopo-smoke-")
os.environ["HOME"] = os.environ["USERPROFILE"] = _tmp_home

from PySide6.QtCore import QSettings, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import main  # noqa: E402
import uvicorn  # noqa: E402
from api_client import ApiClient  # noqa: E402
from server import db  # noqa: E402
from server.app import create_app, create_user  # noqa: E402

opened: list[str] = []
main.QDesktopServices.openUrl = staticmethod(lambda url: opened.append(url.toString()) or True)

handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(PAGES))
handler.log_message = lambda *a, **k: None


class DualStackServer(http.server.ThreadingHTTPServer):
    """IPv4 と IPv6 の両方で待ち受けるサーバー。

    Windows では site.localhost が先に ::1 (IPv6) へ接続しようとし、
    IPv4 だけで待ち受けていると1回の接続に約2秒かかってテストが間に合わなくなる。
    """
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


try:
    server = DualStackServer(("::", PORT), handler)
except OSError:  # IPv6 が使えない環境
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), handler)
threading.Thread(target=server.serve_forever, daemon=True).start()

# --- いとPO サーバーを一時DBで起動し、テスト用のアカウントと案件を登録する ---
engine = db.make_engine(f"sqlite:///{Path(_tmp_home) / 'smoke.db'}")
with engine.begin() as conn:
    create_user(conn, "admin", "adminpass1", "管理者", "admin")
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    API_PORT = s.getsockname()[1]
api_server = uvicorn.Server(uvicorn.Config(create_app(engine), host="127.0.0.1", port=API_PORT, log_level="warning"))
threading.Thread(target=api_server.run, daemon=True).start()
while not api_server.started:
    time.sleep(0.05)
API_URL = f"http://127.0.0.1:{API_PORT}"

seed = ApiClient(API_URL)
seed.login("admin", "adminpass1")
test_offers = []
for o in main.load_offers_json(PAGES / "offers.json"):
    o.reward = "500pt"
    o.description = "スモークテスト用の案件です。"
    test_offers.append(seed.create_offer(o))
hidden = seed.create_offer(main.Offer(name="割り振っていない案件", url="http://127.0.0.1:8765/other.html",
                                      selector="#get-btn"))
taro = seed.create_user("taro", "taropass1", "太郎")
# テスト6: ポイントサイトの自動ログイン（入力欄は自動で探させるのでセレクタは空）
site = seed.create_site(main.Site(name="テスト用ポイントサイト", login_url="http://site.localhost:8765/login.html",
                                  logged_out_selector="a[href*='login']"))
seed.set_credential(site.id, taro.id, "taro@example.jp", "point-pass")
test_offers.append(seed.create_offer(main.Offer(
    name="テスト6: ログインが必要な案件", url="http://site.localhost:8765/members.html",
    selector="#get-btn", site_id=site.id)))
# テスト8: QRコード型（QRのセレクタは空にして自動で探させる）
test_offers.append(seed.create_offer(main.Offer(
    name="テスト8: QRコード型の案件", url="http://site.localhost:8765/qr.html", selector="#get-btn", mode="qr")))
# テスト9: ログイン画面にロボット確認があるサイト / テスト10: ページの前に Cloudflare の確認画面が出るサイト
site2 = seed.create_site(main.Site(name="ロボット確認つきサイト", login_url="http://site.localhost:8765/captcha-login.html",
                                   logged_out_selector="a[href*='login']"))
seed.set_credential(site2.id, taro.id, "taro@example.jp", "point-pass")
test_offers.append(seed.create_offer(main.Offer(
    name="テスト9: ロボット確認つきログイン", url="http://site.localhost:8765/members2.html", selector="#get-btn",
    site_id=site2.id)))
test_offers.append(seed.create_offer(main.Offer(
    name="テスト10: Cloudflare の確認画面", url="http://site.localhost:8765/challenge.html", selector="#get-btn")))
# テスト11: ログインがポップアップで開くサイト（ログイン画面のURLなし・開くボタンは「ログイン」の文字で探させる）
site3 = seed.create_site(main.Site(name="ポップアップ型サイト", login_url="", logged_out_selector="#open-login"))
seed.set_credential(site3.id, taro.id, "taro@example.jp", "point-pass")
test_offers.append(seed.create_offer(main.Offer(
    name="テスト11: ポップアップ型ログイン", url="http://site.localhost:8765/members3.html", selector="#get-btn",
    site_id=site3.id)))
# テスト14: ログイン後に確認コード（メールで届くワンタイムパスワード）を求めるサイト
site4 = seed.create_site(main.Site(name="確認コードつきサイト", login_url="http://site.localhost:8765/otp-login.html",
                                   logged_out_selector="a[href*='login']"))
seed.set_credential(site4.id, taro.id, "taro@example.jp", "point-pass")
test_offers.append(seed.create_offer(main.Offer(
    name="テスト14: 確認コードつきログイン", url="http://site.localhost:8765/members4.html", selector="#get-btn",
    site_id=site4.id)))
# テスト15: ログイン画面の前に Cloudflare の確認画面、ログイン欄に shadow DOM の Turnstile があるサイト
site5 = seed.create_site(main.Site(name="Cloudflare つきサイト", login_url="http://site.localhost:8765/cf-login.html",
                                   logged_out_selector="a[href*='login']"))
seed.set_credential(site5.id, taro.id, "taro@example.jp", "point-pass")
test_offers.append(seed.create_offer(main.Offer(
    name="テスト15: Cloudflare つきログイン", url="http://site.localhost:8765/members5.html", selector="#get-btn",
    site_id=site5.id)))
seed.set_assignments(taro.id, [o.id for o in test_offers])

app = QApplication(sys.argv)
settings = QSettings(str(Path(_tmp_home) / "settings.ini"), QSettings.IniFormat)
results: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))


# --- ログイン画面 ---
dlg = main.LoginDialog(settings)
dlg.server_edit.setText(API_URL)
dlg.username_edit.setText("taro")
dlg.password_edit.setText("wrongpass")
check("ログイン: 間違ったパスワードでは入れない", not dlg.try_login() and dlg.client is None, dlg.message.text())
dlg.password_edit.setText("taropass1")
check("ログイン: 管理者が作ったアカウントで入れる", dlg.try_login() and dlg.client.user.username == "taro",
      dlg.message.text())
client = dlg.client

# --- 管理者画面 ---
admin_client = ApiClient(API_URL)
admin_client.login("admin", "adminpass1")
admin_win = main.AdminWindow(admin_client)
check("管理者画面: 案件・ユーザー・割り振り・ポイントサイトのタブがある",
      [admin_win.tabs.tabText(i) for i in range(admin_win.tabs.count())] == ["案件", "ユーザー", "割り振り", "ポイントサイト"])
check("管理者画面: 登録された案件がすべて一覧に出る", admin_win.offer_table.rowCount() == 13,
      str(admin_win.offer_table.rowCount()))
hdrs = [admin_win.user_table.horizontalHeaderItem(i).text() for i in range(admin_win.user_table.columnCount())]
check("管理者画面: ユーザーごとの目隠しオン/オフが見える", "目隠し" in hdrs, str(hdrs))
check("管理者画面: ユーザーごとの確定済残高が見える", "確定済残高" in hdrs, str(hdrs))
ohdrs = [admin_win.offer_table.horizontalHeaderItem(i).text() for i in range(admin_win.offer_table.columnCount())]
check("管理者画面: 案件の状態（未着手・進行中・完了）が見える", "状態" in ohdrs, str(ohdrs))
check("管理者画面: 自動割り振りのボタンがある", "自動割り振り" in admin_win.auto_assign_btn.text(), "")
admin_win.close()

# --- 一般ユーザー画面 ---
win = main.UserWindow(client)
win.show()
names = [win.list_widget.item(i).data(main.Qt.UserRole).name for i in range(win.list_widget.count())]
check("ユーザー画面: 割り振られた案件だけがリストに出る",
      names == [o.name for o in test_offers] and hidden.name not in names, str(names))
check("ユーザー画面: 確定済残高が表示される", "確定済残高: 0" in win.balance_label.text(), win.balance_label.text())
labels = [b.text() for b in win.findChildren(main.QPushButton)]
check("ユーザー画面: 追加・編集・削除などの管理機能が無い",
      not any(w in t for t in labels for w in ("追加", "編集", "削除", "割り振")), str(labels))
try:
    client.list_users()
    check("サーバー: 一般ユーザーの管理操作を拒否する", False, "拒否されなかった")
except main.ApiError as e:
    check("サーバー: 一般ユーザーの管理操作を拒否する", e.status == 403, str(e))

win.list_widget.setCurrentRow(0)
check("ユーザー画面: 案件詳細に名前・報酬・説明が出る",
      win.detail.name_label.text() == test_offers[0].name and "500pt" in win.detail.reward_label.text()
      and win.detail.description_label.text() == "スモークテスト用の案件です。",
      f"{win.detail.name_label.text()} / {win.detail.reward_label.text()}")

dv = win.detail.web
offers = win.offers
PARTNER = f"http://127.0.0.1:{PORT}/partner.html"

STATE_JS = """JSON.stringify((function(){
  var b = document.getElementById('get-btn'), n = document.querySelector('.noise');
  return {url: location.href,
          button: b ? getComputedStyle(b).visibility : null,
          noise: n ? getComputedStyle(n).visibility : null};
})())"""
CLICK_JS = "document.getElementById('get-btn').click()"
POLL_MS = 300
TIMEOUT_MS = 10000  # 1項目あたりの待ち時間の上限

steps: list = []


def run_next():
    if steps:
        QTimer.singleShot(0, steps.pop(0))
    else:
        finish()


def step(fn):
    steps.append(fn)
    return fn


def wait_state(cond, cb, waited=0):
    """ページの状態が cond を満たすまで（最大 TIMEOUT_MS）待ってから cb(state) を呼ぶ"""
    def done(r):
        try:
            s = json.loads(r) if r else {}
        except ValueError:
            s = {}
        if cond(s) or waited >= TIMEOUT_MS:
            cb(s)
            run_next()
        else:
            QTimer.singleShot(POLL_MS, lambda: wait_state(cond, cb, waited + POLL_MS))
    try:
        dv.page.runJavaScript(STATE_JS, 0, done)
    except RuntimeError as e:  # ページが破棄されている
        check("ページ状態の取得", False, repr(e))
        run_next()


def wait_opened(cb, waited=0):
    """外部ブラウザで開こうとするまで（最大 TIMEOUT_MS）待つ"""
    if opened or waited >= TIMEOUT_MS:
        cb()
        run_next()
    else:
        QTimer.singleShot(POLL_MS, lambda: wait_opened(cb, waited + POLL_MS))


def masked(s):
    return s.get("button") == "visible" and s.get("noise") == "hidden"


def at(page):
    return lambda s: s.get("url", "").endswith(page) and masked(s)


def click():
    opened.clear()
    dv.page.runJavaScript(CLICK_JS)


# --- テスト1: 後から表示されるボタンが切り抜かれる / 外部ブラウザで開く ---
@step
def _():
    win.show_offer(offers[0])
    wait_state(at("/late.html"), lambda s: check("テスト1: 後から出るボタンが切り抜かれる", at("/late.html")(s), str(s)))

@step
def _():
    click()
    wait_opened(lambda: check("テスト1: 提携先は標準ブラウザで開く", opened == [PARTNER], str(opened)))

# --- テスト4: 別ドメインの案件に切り替えてもアプリ内で開く ---
@step
def _():
    opened.clear()
    win.show_offer(offers[3])
    def cb(s):
        check("テスト4: 案件の切り替えで外部ブラウザが開かない", not opened, str(opened))
        check("テスト4: 切り替え先がアプリ内で切り抜かれる", at("/other.html")(s), str(s))
    wait_state(at("/other.html"), cb)

# --- テスト3: 同じサイトのサブドメインへの移動はアプリ内のまま ---
@step
def _():
    win.show_offer(offers[2])
    wait_state(at("/subdomain.html"), lambda s: None)

@step
def _():
    click()
    ok = lambda s: "www.site.localhost" in s.get("url", "") and masked(s)  # noqa: E731
    def cb(s):
        check("テスト3: サブドメインへの移動はアプリ内",
              not opened and "www.site.localhost" in s.get("url", ""), f"{s} opened={opened}")
        check("テスト3: 移動先でも切り抜かれる", ok(s), str(s))
    wait_state(lambda s: ok(s) or bool(opened), cb)

# --- テスト2: target=_blank は標準ブラウザで開き、アプリの画面は残る ---
@step
def _():
    win.show_offer(offers[1])
    wait_state(at("/blank.html"), lambda s: None)

@step
def _():
    click()
    wait_opened(lambda: check("テスト2: 別タブリンクは標準ブラウザで開く", opened == [PARTNER], str(opened)))

@step
def _():
    wait_state(at("/blank.html"), lambda s: check("テスト2: アプリの画面が壊れない", at("/blank.html")(s), str(s)))


# --- テスト5: ボタンが見つからない（未ログイン）ときは隠したまま案内し、ログイン用に全体表示できる ---
def wait_until(cond, cb, waited=0):
    if cond() or waited >= TIMEOUT_MS:
        cb()
        run_next()
    else:
        QTimer.singleShot(POLL_MS, lambda: wait_until(cond, cb, waited + POLL_MS))


@step
def _():
    dv.wait_ms = 2000  # テストを早く終えるため待ち時間を短くする
    win.show_offer(offers[4])
    def cb():
        check("テスト5: ボタンが無いと「ログインする」案内が出る",
              dv.state == "notfound" and win.detail.status_button.isVisible(), dv.state)
        check("テスト5: 自動ログインできない理由（設定なし）が出る",
              "自動ログインの設定がない" in win.detail.status_label.text(), win.detail.status_label.text())
    wait_until(lambda: dv.state == "notfound", cb)

@step
def _():
    wait_state(lambda s: s.get("noise") == "hidden",
               lambda s: check("テスト5: 見つからない間もページは隠れたまま", s.get("noise") == "hidden", str(s)))

@step
def _():
    win.detail.status_button.click()  # 「ログインする」
    wait_state(lambda s: s.get("noise") == "visible",
               lambda s: check("テスト5: ログイン用にページ全体を表示できる",
                               s.get("noise") == "visible" and dv.state == "fullpage", f"{s} {dv.state}"))

@step
def _():
    win.detail.status_button.click()  # 「案件ページに戻る」
    def cb():
        check("テスト5: 「案件ページに戻る」で再び切り抜きモードになる", dv.state == "notfound", dv.state)
    wait_until(lambda: dv.state == "notfound", cb)


# --- テスト6: 未ログインなら登録済みの情報で自動ログインし、案件ページに戻って切り抜く ---
states: list[str] = []
blind_seen: list[tuple[str, bool]] = []
dv.state_changed.connect(states.append)
dv.state_changed.connect(lambda st: blind_seen.append((st, dv.blind.isVisible())))

@step
def _():
    opened.clear()
    states.clear()
    blind_seen.clear()
    dv.wait_ms = 60000  # 「未ログインの目印」があれば待たずにすぐ判断できること
    win.show_offer(offers[5])
    def cb():
        check("テスト6: 未ログインならログイン画面で自動ログインする", "logging_in" in states, str(states))
        check("テスト6: ログイン後に案件ページへ戻ってボタンが出る", dv.state == "found", str(states))
        check("テスト6: ボタンが出るまでは目隠しで遷移が見えない",
              all(v for st, v in blind_seen if st != "found") and blind_seen[-1] == ("found", False),
              str(blind_seen))
    wait_until(lambda: dv.state in ("found", "login_failed", "notfound"), cb)

@step
def _():
    def cb(s):
        check("テスト6: 戻った案件ページが切り抜かれている", at("/members.html")(s), str(s))
        check("テスト6: 獲得ボタンは自動で押されない", not opened, str(opened))
    wait_state(at("/members.html"), cb)


# --- テスト7: ボタンを押すと、ポイントサイト内のクリック計測はアプリ内のログイン状態のまま通り、
#              広告主だけが標準ブラウザで開く。その後アプリは案件ページに戻る ---
@step
def _():
    click()
    wait_opened(lambda: check("テスト7: クリック計測はログイン状態のまま行われる（標準ブラウザへはその先だけ）",
                              opened == [PARTNER + "?via=loggedin"], str(opened)))

@step
def _():
    wait_state(at("/members.html"),
               lambda s: check("テスト7: ボタンを押した後は案件ページ（切り抜き）に戻る", at("/members.html")(s), str(s)))


# --- テスト8: QRコード型。ボタンだけ表示 → ユーザーが押したら出るQRコードだけを表示する ---
QR_STATE_JS = """JSON.stringify((function(){
  function vis(sel){ var e = document.querySelector(sel); return e ? getComputedStyle(e).visibility : null; }
  return {button: vis('#get-btn'), label: vis('#get-btn .label'), logo: vis('img.logo'),
          noise: vis('.noise'), modal_text: vis('#modal .noise'), qr: vis('#qr-code'), qr_rect: vis('#qr-code rect')};
})())"""


def wait_qr_state(cond, cb, waited=0):
    def done(r):
        try:
            st = json.loads(r) if r else {}
        except ValueError:
            st = {}
        if cond(st) or waited >= TIMEOUT_MS:
            cb(st)
            run_next()
        else:
            QTimer.singleShot(POLL_MS, lambda: wait_qr_state(cond, cb, waited + POLL_MS))
    dv.page.runJavaScript(QR_STATE_JS, 0, done)


@step
def _():
    opened.clear()
    win.show_offer(offers[6])
    wait_until(lambda: dv.state == "found",
               lambda: check("テスト8: QR型でもまずボタンだけが切り抜かれる", dv.state == "found", dv.state))

@step
def _():
    def cb(st):
        check("テスト8: ボタンの文字（中の要素）も表示される", st.get("label") == "visible", str(st))
        check("テスト8: 押す前は他の画像や文章は隠れている",
              st.get("logo") == "hidden" and st.get("noise") == "hidden", str(st))
        check("テスト8: 「ボタンを押すとQRコード」の案内が出る", "QRコード" in win.detail.status_label.text(),
              win.detail.status_label.text())
    wait_qr_state(lambda st: st.get("label") == "visible", cb)

@step
def _():
    click()  # ユーザーが「プレイして稼ぐ」を押す（アプリ本体は押さない）
    def cb():
        check("テスト8: 押すとQRコードの表示に切り替わる", dv.state == "qr", dv.state)
    wait_until(lambda: dv.state == "qr", cb)

@step
def _():
    def cb(st):
        check("テスト8: QRコードだけが表示される（ボタン・説明文・ロゴは隠れる）",
              st.get("qr") == "visible" and st.get("qr_rect") == "visible" and st.get("button") == "hidden"
              and st.get("modal_text") == "hidden" and st.get("logo") == "hidden", str(st))
        check("テスト8: 標準ブラウザは開かない", not opened, str(opened))
    wait_qr_state(lambda st: st.get("qr") == "visible", cb)

@step
def _():
    win.detail.status_button.click()  # 「最初に戻る」
    wait_until(lambda: dv.state == "found",
               lambda: check("テスト8: 「最初に戻る」でボタンの画面に戻る", dv.state == "found", dv.state))


# --- テスト9: 自動ログイン中にロボット確認が出たら、その部分だけを表示し、確認後に自動で送信する ---
CAPTCHA_STATE_JS = """JSON.stringify((function(){
  function vis(sel){ var e = document.querySelector(sel); return e ? getComputedStyle(e).visibility : null; }
  return {url: location.href, robot: vis('#robot'), email: vis('#email'), noise: vis('.noise'),
          stage: vis('#cf-ok')};
})())"""


def wait_js(js, cond, cb, waited=0):
    def done(r):
        try:
            st = json.loads(r) if r else {}
        except ValueError:
            st = {}
        if cond(st) or waited >= TIMEOUT_MS:
            cb(st)
            run_next()
        else:
            QTimer.singleShot(POLL_MS, lambda: wait_js(js, cond, cb, waited + POLL_MS))
    dv.page.runJavaScript(js, 0, done)


@step
def _():
    states.clear()
    win.show_offer(offers[7])
    wait_until(lambda: dv.state == "captcha",
               lambda: check("テスト9: ログイン中にロボット確認が出ると、確認待ちになる", dv.state == "captcha", str(states)))

@step
def _():
    def cb(st):
        check("テスト9: ロボット確認の部分だけが表示される（ID欄や他の部分は隠れる）",
              st.get("robot") == "visible" and st.get("email") == "hidden" and st.get("noise") == "hidden"
              and not dv.blind.isVisible(), str(st))
    wait_js(CAPTCHA_STATE_JS, lambda st: st.get("robot") == "visible", cb)

@step
def _():
    dv.page.runJavaScript("document.getElementById('robot').click()")  # ユーザーが確認する
    wait_until(lambda: dv.state in ("found", "notfound", "login_failed"),
               lambda: check("テスト9: 確認後は自動で送信され、案件ページのボタンが出る", dv.state == "found", str(states)))

# --- テスト10: 案件ページの前の Cloudflare 確認画面はそのまま見せ、確認後はボタンを切り抜く ---
@step
def _():
    states.clear()
    win.show_offer(offers[8])
    wait_until(lambda: dv.state == "captcha",
               lambda: check("テスト10: 確認画面ではロボット確認を表示する", dv.state == "captcha", str(states)))

@step
def _():
    wait_js(CAPTCHA_STATE_JS, lambda st: st.get("stage") == "visible",
            lambda st: check("テスト10: 確認画面ではロボット確認の部品だけが見える（目隠しされない）",
                             st.get("stage") == "visible" and st.get("noise") == "hidden"
                             and not dv.blind.isVisible(), str(st)))

@step
def _():
    dv.page.runJavaScript("document.getElementById('cf-ok').click()")  # ユーザーが確認する
    wait_until(lambda: dv.state == "found",
               lambda: check("テスト10: 確認後のページでボタンが切り抜かれる", dv.state == "found", str(states)))


# --- テスト11: ログインがポップアップ（URLが変わらない）サイトでも、開くボタンを押して自動ログインする ---
@step
def _():
    states.clear()
    opened.clear()
    win.show_offer(offers[9])
    def cb():
        check("テスト11: ポップアップ型でも自動ログインしてボタンが出る",
              dv.state == "found" and "logging_in" in states, str(states))
        check("テスト11: 獲得ボタンは自動で押されない", not opened, str(opened))
    wait_until(lambda: dv.state in ("found", "notfound", "login_failed"), cb)


# --- テスト12: 管理者が目隠しをオフにしたユーザーには目隠しを出さない ---
@step
def _():
    states.clear()
    blind_seen.clear()
    dv.blind_enabled = False
    win.show_offer(offers[0])
    def cb():
        check("テスト12: 目隠しオフのユーザーには読み込み中も目隠しが出ない",
              dv.state == "found" and not any(v for _, v in blind_seen), str(blind_seen))
        dv.blind_enabled = True
    wait_until(lambda: dv.state in ("found", "notfound"), cb)


# --- テスト13: 代替として登録したQR画像をそのまま表示する ---
@step
def _():
    import base64
    from PySide6.QtCore import QBuffer
    img = main.QImage(29, 29, main.QImage.Format_RGB32)
    img.fill(0xFFFFFF)
    buf = QBuffer()
    buf.open(QBuffer.WriteOnly)
    img.save(buf, "PNG")
    data_url = "data:image/png;base64," + base64.b64encode(bytes(buf.data())).decode()
    dlg = main.OfferDialog(main.Offer(name="画像QR", url="http://site.localhost:8765/qr.html", selector="#get-btn", mode="qr",
                                      qr_image=data_url, qr_image_enabled=True, id=99))
    got = dlg.get_data()
    check("テスト13: 管理者画面でQR画像の表示を切り替えられる",
          got.qr_image == data_url and got.qr_image_enabled and dlg.qr_image_check.isEnabled(), str(got.qr_image_enabled))
    dlg.qr_image_check.setChecked(False)
    check("テスト13: チェックを外すと通常の表示に戻せる", not dlg.get_data().qr_image_enabled, "")
    states.clear()
    win.show_offer(got)
    d = win.detail
    def cb():
        check("テスト13: 登録したQR画像だけが表示され、ページは読み込まない",
              d.qr_image_label.isVisible() and not d.web.isVisible()
              and d.qr_image_label.pixmap() is not None and not d.qr_image_label.pixmap().isNull()
              and d.web.current_offer is None, str(states))
        check("テスト13: QRコードを読み取る案内が出る", "QRコード" in d.status_label.text(), d.status_label.text())
        win.show_offer(offers[0])
        wait_until(lambda: dv.state == "found",
                   lambda: check("テスト13: 通常の案件に切り替えるとページ表示に戻る",
                                 d.web.isVisible() and not d.qr_image_label.isVisible() and dv.state == "found",
                                 dv.state))
    QTimer.singleShot(1500, cb)


# --- テスト14: ログイン後に確認コードを求められたら、入力欄だけを表示してユーザーに入れてもらう ---
OTP_STATE_JS = """JSON.stringify((function(){
  function vis(sel){ var e = document.querySelector(sel); return e ? getComputedStyle(e).visibility : null; }
  return {otp: vis('#otp'), submit: vis('#otp-submit'), email: vis('#email'), noise: vis('.noise')};
})())"""

@step
def _():
    states.clear()
    opened.clear()
    win.show_offer(offers[10])
    def cb():
        def got(r):
            st = json.loads(r) if r else {}
            check("テスト14: 確認コードを求められると入力待ちになる", dv.state == "otp", str(states))
            check("テスト14: 確認コードの欄と送信ボタンだけが表示される",
                  st.get("otp") == "visible" and st.get("submit") == "visible" and st.get("noise") == "hidden"
                  and not dv.blind.isVisible(), str(st))
            check("テスト14: 確認コードの案内が出る", "確認コード" in win.detail.status_label.text(),
                  win.detail.status_label.text())
            # ユーザーがメールのコードを入れて送信する
            dv.page.runJavaScript("document.getElementById('otp').value='123456';"
                                  "document.getElementById('otp-submit').click()")
            wait_until(lambda: dv.state == "found",
                       lambda: check("テスト14: コード送信後は案件ページのボタンが出る",
                                     dv.state == "found" and not opened, str(states)))
        dv.page.runJavaScript(OTP_STATE_JS, 0, got)
    def wait_otp(waited=0):
        if dv.state == "otp" or waited >= TIMEOUT_MS:
            QTimer.singleShot(500, cb)
        else:
            QTimer.singleShot(POLL_MS, lambda: wait_otp(waited + POLL_MS))
    wait_otp()


# --- テスト15: ログイン中の Cloudflare 確認画面・shadow DOM の Turnstile で目隠しのまま止まらない ---
CF_STATE_JS = """JSON.stringify((function(){
  function vis(sel){ var e = document.querySelector(sel); return e ? getComputedStyle(e).visibility : null; }
  var em = document.querySelector('#email');
  return {stage: vis('#cf-ok'), ts: vis('#ts'), email: vis('#email'), noise: vis('.noise'),
          filled: em ? em.value : null};
})())"""


def wait_for_state(target, cb, waited=0):
    if dv.state == target or waited >= TIMEOUT_MS:
        QTimer.singleShot(500, cb)
    else:
        QTimer.singleShot(POLL_MS, lambda: wait_for_state(target, cb, waited + POLL_MS))


@step
def _():
    states.clear()
    opened.clear()
    win.show_offer(offers[11])
    def turnstile():
        def got(r):
            st = json.loads(r) if r else {}
            check("テスト15: ログイン欄の Turnstile（shadow DOM）だけが表示される",
                  dv.state == "captcha" and st.get("ts") == "visible" and st.get("email") == "hidden"
                  and not dv.blind.isVisible(), str((states, st)))
            check("テスト15: 確認の前にID・パスワードは自動で入力済み", st.get("filled") == "taro@example.jp", str(st))
            dv.page.runJavaScript("window.__solveTurnstile()")
            wait_until(lambda: dv.state == "found",
                       lambda: check("テスト15: 確認後はログインして案件ページのボタンが出る",
                                     dv.state == "found" and not opened, str(states)))
        dv.page.runJavaScript(CF_STATE_JS, 0, got)
    def challenge():
        def got(r):
            st = json.loads(r) if r else {}
            check("テスト15: ログイン画面の前の Cloudflare 確認画面で、確認の部品だけが見える",
                  dv.state == "captcha" and st.get("stage") == "visible" and st.get("noise") == "hidden"
                  and not dv.blind.isVisible(),
                  str((states, st)))
            dv.page.runJavaScript("document.getElementById('cf-ok').click()")
            states.clear()
            wait_for_state("captcha", turnstile)
        dv.page.runJavaScript(CF_STATE_JS, 0, got)
    wait_for_state("captcha", challenge)


# --- テスト16: 目隠しが長く続いたら止めて、「ログインする」などの操作を出す ---
@step
def _():
    old = dv.BLIND_MAX_MS
    dv.BLIND_MAX_MS = 1500
    dv.wait_ms = 60000
    states.clear()
    win.show_offer(offers[4])
    def cb():
        check("テスト16: 目隠しが続きすぎると止めて「ログインする」を出す（ページ全体は見せない）",
              dv.state == "notfound" and win.detail.status_button.isVisible(), str(states))
        dv.BLIND_MAX_MS = old
        dv.wait_ms = 2000
    wait_until(lambda: dv.state == "notfound", cb)


def finish():
    print()
    for name, ok, detail in results:
        print(("[OK]   " if ok else "[FAIL] ") + name + ("" if ok else f"  ({detail})"))
    failed = sum(1 for _, ok, _ in results if not ok)
    print(f"\n{len(results) - failed}/{len(results)} 件成功")
    server.shutdown()
    win.close()
    api_server.should_exit = True
    app.exit(1 if failed else 0)


def timeout():
    print("タイムアウトしました（ここまでの結果）")
    check("時間内に全項目を確認できた", False, "時間内に終わらなかった")
    finish()


QTimer.singleShot(180000, timeout)
run_next()
sys.exit(app.exec())
