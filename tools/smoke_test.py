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

results: list[tuple[str, bool, str]] = []
steps: list = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))


def run_next():
    if not steps:
        finish()
        return
    delay, fn = steps.pop(0)
    QTimer.singleShot(delay, fn)


def step(delay=0):
    def deco(fn):
        steps.append((delay, fn))
        return fn
    return deco


def state(cb):
    def done(r):
        try:
            cb(json.loads(r) if r else {})
        except Exception as e:  # noqa: BLE001
            check("ページ状態の取得", False, repr(e))
        run_next()
    try:
        dv.page.runJavaScript(STATE_JS, 0, done)
    except RuntimeError as e:  # ページが破棄されている
        check("ページ状態の取得", False, repr(e))
        run_next()


def masked(s):
    return s.get("button") == "visible" and s.get("noise") == "hidden"


# --- テスト1: 後から表示されるボタンが切り抜かれる / 外部ブラウザで開く ---
@step()
def _():
    dv.load_offer(offers[0]); run_next()

@step(4000)
def _():
    state(lambda s: check("テスト1: 後から出るボタンが切り抜かれる", masked(s), str(s)))

@step()
def _():
    opened.clear(); dv.page.runJavaScript(CLICK_JS); run_next()

@step(1500)
def _():
    check("テスト1: 提携先は標準ブラウザで開く", opened == [PARTNER], str(opened)); run_next()

# --- テスト4: 別ドメインの案件に切り替えてもアプリ内で開く ---
@step()
def _():
    opened.clear(); dv.load_offer(offers[3]); run_next()

@step(2500)
def _():
    def cb(s):
        check("テスト4: 案件の切り替えで外部ブラウザが開かない", not opened, str(opened))
        check("テスト4: 切り替え先がアプリ内で切り抜かれる",
              masked(s) and s.get("url", "").endswith("/other.html"), str(s))
    state(cb)

# --- テスト3: 同じサイトのサブドメインへの移動はアプリ内のまま ---
@step()
def _():
    dv.load_offer(offers[2]); run_next()

@step(2500)
def _():
    opened.clear(); dv.page.runJavaScript(CLICK_JS); run_next()

@step(2500)
def _():
    def cb(s):
        check("テスト3: サブドメインへの移動はアプリ内", not opened and "www.site.localhost" in s.get("url", ""),
              f"{s} opened={opened}")
        check("テスト3: 移動先でも切り抜かれる", masked(s), str(s))
    state(cb)

# --- テスト2: target=_blank は標準ブラウザで開き、アプリの画面は残る ---
@step()
def _():
    dv.load_offer(offers[1]); run_next()

@step(2500)
def _():
    opened.clear(); dv.page.runJavaScript(CLICK_JS); run_next()

@step(2500)
def _():
    check("テスト2: 別タブリンクは標準ブラウザで開く", opened == [PARTNER], str(opened))
    state(lambda s: check("テスト2: アプリの画面が壊れない", masked(s), str(s)))


def finish():
    print()
    for name, ok, detail in results:
        print(("[OK]   " if ok else "[FAIL] ") + name + ("" if ok else f"  ({detail})"))
    failed = sum(1 for _, ok, _ in results if not ok)
    print(f"\n{len(results) - failed}/{len(results)} 件成功")
    server.shutdown()
    app.exit(1 if failed else 0)


QTimer.singleShot(60000, lambda: (print("タイムアウトしました"), app.exit(2)))
run_next()
sys.exit(app.exec())
