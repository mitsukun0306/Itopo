"""アプリを実際に起動して、testpages/ のテストページで動作を自動確認するスクリプト。

使い方（リポジトリ直下で）:  python tools/smoke_test.py

- testpages/ をローカルサーバー (http://localhost:8765) で配信します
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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGES = ROOT / "testpages"
PORT = 8765
sys.path.insert(0, str(ROOT))

# 本物のプロフィール (~/.point-client) を使わないようにホームを差し替える
_tmp_home = tempfile.mkdtemp(prefix="itopo-smoke-")
os.environ["HOME"] = os.environ["USERPROFILE"] = _tmp_home

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import main  # noqa: E402

main.DATA_FILE = PAGES / "offers.json"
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

app = QApplication(sys.argv)
win = main.MainWindow()
win.show()
dv = win.detail_view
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

results: list[tuple[str, bool, str]] = []
steps: list = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))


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
    dv.load_offer(offers[0])
    wait_state(at("/late.html"), lambda s: check("テスト1: 後から出るボタンが切り抜かれる", at("/late.html")(s), str(s)))

@step
def _():
    click()
    wait_opened(lambda: check("テスト1: 提携先は標準ブラウザで開く", opened == [PARTNER], str(opened)))

# --- テスト4: 別ドメインの案件に切り替えてもアプリ内で開く ---
@step
def _():
    opened.clear()
    dv.load_offer(offers[3])
    def cb(s):
        check("テスト4: 案件の切り替えで外部ブラウザが開かない", not opened, str(opened))
        check("テスト4: 切り替え先がアプリ内で切り抜かれる", at("/other.html")(s), str(s))
    wait_state(at("/other.html"), cb)

# --- テスト3: 同じサイトのサブドメインへの移動はアプリ内のまま ---
@step
def _():
    dv.load_offer(offers[2])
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
    dv.load_offer(offers[1])
    wait_state(at("/blank.html"), lambda s: None)

@step
def _():
    click()
    wait_opened(lambda: check("テスト2: 別タブリンクは標準ブラウザで開く", opened == [PARTNER], str(opened)))

@step
def _():
    wait_state(at("/blank.html"), lambda s: check("テスト2: アプリの画面が壊れない", at("/blank.html")(s), str(s)))


def finish():
    print()
    for name, ok, detail in results:
        print(("[OK]   " if ok else "[FAIL] ") + name + ("" if ok else f"  ({detail})"))
    failed = sum(1 for _, ok, _ in results if not ok)
    print(f"\n{len(results) - failed}/{len(results)} 件成功")
    server.shutdown()
    win.close()
    app.exit(1 if failed else 0)


QTimer.singleShot(120000, lambda: (print("タイムアウトしました"), app.exit(2)))
run_next()
sys.exit(app.exec())
