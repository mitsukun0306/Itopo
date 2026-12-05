"""いとPO（ポイントサイト案件まとめアプリ）

起動するとログイン画面が出ます。管理者は案件・ユーザー・割り振りを管理し、
一般ユーザーは自分に割り振られた案件の詳細と、獲得ボタンだけを切り抜いた画面を使えます。
ボタンの自動クリックは行いません。
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QEventLoop, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
import shiboken6

from api_client import ApiClient, ApiError, Offer, User

# 配布するときにサーバーのURLをここに書いておくと、ログイン画面に最初から入ります
DEFAULT_SERVER_URL = "https://itopo-server.onrender.com"


def load_offers_json(path: Path) -> list[Offer]:
    """以前の offers.json（name/url/selector のリスト）を読み込む。管理者画面の取り込みで使う"""
    with open(path, encoding="utf-8") as f:
        return [Offer.from_dict(d) for d in json.load(f)]


# ==========================================
# マスク用JavaScript (完全切り抜き＆クリック透過版)
# ==========================================
MASK_JS_TEMPLATE = r"""
(function() {
    const SELECTOR = %s;
    const WAIT_MS = %d;  // これ以上待ってもボタンが出なければ「見つからない」とする
    const STYLE_ID = '__cutout_style';
    window.__cutoutState = 'waiting';

    // クリーンアップ
    const oldStyle = document.getElementById(STYLE_ID);
    if (oldStyle) oldStyle.remove();
    if (window.__cutoutTargets) {
        window.__cutoutTargets.forEach(el => {
            el.style.removeProperty('visibility');
            el.style.removeProperty('pointer-events');
        });
        window.__cutoutTargets = [];
    }

    // 前回の待機処理が残っていれば止める
    if (window.__cutoutObserver) {
        window.__cutoutObserver.disconnect();
        window.__cutoutObserver = null;
    }
    clearTimeout(window.__cutoutTimer);

    // すべての要素を非表示にし、クリックも透過させるCSS（ボタンを待っている間も全体を隠しておく）
    function hideAll() {
        const old = document.getElementById(STYLE_ID);
        if (old) old.remove();
        const style = document.createElement('style');
        style.id = STYLE_ID;
        style.innerHTML = `
            body * { visibility: hidden !important; pointer-events: none !important; }
            body { background: #f0f0f0 !important; }
        `;
        (document.head || document.documentElement).appendChild(style);
    }

    function applyMask(target) {
    // 1. すべての要素を非表示にし、クリックも透過させるCSS
    const oldMask = document.getElementById(STYLE_ID);
    if (oldMask) oldMask.remove();
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.innerHTML = `
        body * { visibility: hidden !important; pointer-events: none !important; }
        body { background: #f0f0f0 !important; } /* 背景色（少しグレーにしてボタンを目立たせる） */
    `;
    document.head.appendChild(style);

    // 2. 対象ボタンとその親要素だけを強制的に表示＆クリック可能にする
    let el = target;
    window.__cutoutTargets = [];
    while (el && el.tagName !== 'BODY') {
        el.style.setProperty('visibility', 'visible', 'important');
        el.style.setProperty('pointer-events', 'auto', 'important');
        window.__cutoutTargets.push(el);
        el = el.parentElement;
    }
    
    // 3. ボタンを画面中央へ
    target.scrollIntoView({block: 'center', inline: 'center'});
    window.__cutoutState = 'found';
    }

    // ボタンが既にあればすぐ切り抜く。無ければ後から描画されるのを待つ
    const found = document.querySelector(SELECTOR);
    if (found) { applyMask(found); return; }

    hideAll();
    const observer = new MutationObserver(() => {
        const t = document.querySelector(SELECTOR);
        if (t) {
            observer.disconnect();
            window.__cutoutObserver = null;
            clearTimeout(window.__cutoutTimer);
            applyMask(t);
        }
    });
    observer.observe(document.documentElement, {childList: true, subtree: true});
    window.__cutoutObserver = observer;
    window.__cutoutTimer = setTimeout(() => {
        observer.disconnect();
        window.__cutoutObserver = null;
        window.__cutoutState = 'notfound';  // ページは隠したまま。アプリ側で案内を出す
    }, WAIT_MS);
})();
"""

UNMASK_JS = """
(function() {
    if (window.__cutoutObserver) {
        window.__cutoutObserver.disconnect();
        window.__cutoutObserver = null;
    }
    clearTimeout(window.__cutoutTimer);
    const style = document.getElementById('__cutout_style');
    if (style) style.remove();
    window.__cutoutState = 'off';
    if (window.__cutoutTargets) {
        window.__cutoutTargets.forEach(el => {
            el.style.removeProperty('visibility');
            el.style.removeProperty('pointer-events');
        });
        window.__cutoutTargets = [];
    }
})();
"""

# ==========================================
# ドメイン判定
# ==========================================
# 「co.jp」のように2階層で1つの区切りになる末尾
_SECOND_LEVEL_SUFFIXES = {
    "co.jp", "ne.jp", "or.jp", "ac.jp", "ad.jp", "ed.jp", "go.jp", "gr.jp", "lg.jp",
    "co.uk", "org.uk", "ac.uk", "com.au", "net.au", "org.au",
    "co.kr", "com.cn", "com.tw", "com.hk", "com.sg", "co.nz",
}

def registrable_domain(host: str) -> str:
    """サブドメインを除いたサイト単位のドメインを返す（例: www.example.co.jp → example.co.jp）"""
    host = host.lower().rstrip(".")
    labels = host.split(".")
    if len(labels) < 2 or host.replace(".", "").isdigit():
        return host  # localhost や IP アドレスはそのまま
    if len(labels) >= 3 and ".".join(labels[-2:]) in _SECOND_LEVEL_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])

# ==========================================
# 外部ブラウザ起動用のカスタムページ
# ==========================================
class ExternalBrowserPage(QWebEnginePage):
    def __init__(self, profile, parent=None):
        super().__init__(profile, parent)
        self.initial_domain = ""  # 案件URLの登録ドメイン（load_offer でセット）

    def acceptNavigationRequest(self, url: QUrl, nav_type, is_main_frame):
        # iframe（広告など）の読み込みは対象外。http(s) 以外（about:blank 等）もそのまま通す
        if is_main_frame and self.initial_domain and url.scheme() in ("http", "https"):
            # 案件のサイトと異なるサイトへ遷移しようとした場合（提携先への移動など）
            if registrable_domain(url.host()) != self.initial_domain:
                # WebView内での遷移をキャンセルし、OSの標準ブラウザで開く
                QDesktopServices.openUrl(url)
                return False  # 遷移を拒否

        return super().acceptNavigationRequest(url, nav_type, is_main_frame)

    def createWindow(self, _type):
        # target="_blank" などで新しいウィンドウが要求された場合
        return _PopupPage(self.profile(), self)


class _PopupPage(QWebEnginePage):
    """新しいウィンドウの最初の遷移先をOSの標準ブラウザで開き、自分は破棄する一時ページ"""

    def acceptNavigationRequest(self, url: QUrl, nav_type, is_main_frame):
        if url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)
            self.deleteLater()
            return False
        return super().acceptNavigationRequest(url, nav_type, is_main_frame)

# ==========================================
# Webビューア（詳細画面）
# ==========================================
class DetailWebView(QWidget):
    """案件ページを読み込み、獲得ボタンだけを切り抜いて見せる WebView。

    ボタンが一定時間見つからないとき（ポイントサイトに未ログインなど）は、ページを隠したまま
    state_changed("notfound") を出す。show_full_page() でログイン用にページ全体を見せられる。
    """
    state_changed = Signal(str)  # "loading" / "found" / "notfound" / "fullpage"
    POLL_MS = 300

    def __init__(self, profile, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.view = QWebEngineView()
        # カスタムページをセット
        self.page = ExternalBrowserPage(profile, self.view)
        self.view.setPage(self.page)
        layout.addWidget(self.view)

        self.wait_ms = 15000  # ボタンが後から出るのを待つ時間
        self.current_offer: Offer | None = None
        self.current_selector = ""
        self.state = ""
        self.full_page = False  # ログイン用に全体表示中か
        self._poll = QTimer(self)
        self._poll.setInterval(self.POLL_MS)
        self._poll.timeout.connect(self._check_state)
        self.view.loadStarted.connect(lambda: self._set_state("fullpage" if self.full_page else "loading"))
        self.view.loadFinished.connect(self._on_load_finished)

    def _set_state(self, state: str):
        if state != self.state:
            self.state = state
            self.state_changed.emit(state)

    def load_offer(self, offer: Offer):
        self.current_offer = offer
        self.current_selector = offer.selector
        self.full_page = False
        # 前の案件のURLが残っていても影響しないよう、新しい案件URLから直接決める
        self.page.initial_domain = registrable_domain(QUrl(offer.url).host())
        self._set_state("loading")
        self.view.load(QUrl(offer.url))

    def show_full_page(self):
        """ポイントサイトにログインするため、切り抜きをやめてページ全体を見せる"""
        self.full_page = True
        self._poll.stop()
        self.page.runJavaScript(UNMASK_JS)
        self._set_state("fullpage")

    def reload_offer(self):
        if self.current_offer is not None:
            self.load_offer(self.current_offer)

    def _on_load_finished(self, ok):
        if self.full_page or not self.current_selector:
            return
        if ok:
            js = MASK_JS_TEMPLATE % (json.dumps(self.current_selector), self.wait_ms)
            self.page.runJavaScript(js)
            self._poll.start()
        else:
            self._set_state("notfound")

    def _check_state(self):
        def got(state):
            if self.full_page:
                return
            if state in ("found", "notfound"):
                self._set_state(state)
                self._poll.stop()
        self.page.runJavaScript("window.__cutoutState || ''", 0, got)


# ==========================================
# サーバー呼び出しの補助
# ==========================================
def busy_call(widget: QWidget | None, fn, *args, **kwargs):
    """サーバー呼び出しを別スレッドで行い、その間も画面が固まらないようにする"""
    result: dict = {}

    def work():
        try:
            result["value"] = fn(*args, **kwargs)
        except BaseException as e:  # noqa: BLE001 呼び出し元で投げ直す
            result["error"] = e

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    if widget is not None:
        widget.setEnabled(False)
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        loop = QEventLoop()
        timer = QTimer()
        timer.timeout.connect(lambda: None if thread.is_alive() else loop.quit())
        timer.start(30)
        loop.exec()
        timer.stop()
    finally:
        QApplication.restoreOverrideCursor()
        if widget is not None:
            widget.setEnabled(True)
    if "error" in result:
        raise result["error"]
    return result.get("value")


class _SessionWindow(QMainWindow):
    """ログイン後の画面の共通部分（ヘッダー・ログアウト・エラー表示）"""

    def __init__(self, client: ApiClient, title: str):
        super().__init__()
        self.client = client
        self.logged_out = False
        self.setWindowTitle(f"いとPO - {title}")
        self.resize(1200, 800)

    def header(self, text: str) -> QWidget:
        bar = QWidget()
        bar.setObjectName("header")
        bar.setStyleSheet("#header { background: #2f4f7f; } #header QLabel { color: white; font-size: 14px; }")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.addWidget(QLabel(text))
        lay.addStretch()
        out = QPushButton("ログアウト")
        out.clicked.connect(self.logout)
        lay.addWidget(out)
        return bar

    def api(self, fn, *args, **kwargs):
        """サーバーを呼び、失敗したらメッセージを出して None を返す"""
        try:
            return busy_call(self, fn, *args, **kwargs)
        except ApiError as e:
            QMessageBox.warning(self, "エラー", str(e))
            if e.status == 401:  # ログイン切れ・無効化されたとき
                self.logout()
            return None

    def logout(self):
        if self.logged_out:
            return
        self.logged_out = True
        try:
            busy_call(None, self.client.logout)
        except Exception:  # noqa: BLE001 ログアウトの失敗は無視してよい
            pass
        self.close()

    def closeEvent(self, event):
        # プロファイルより先に WebView（とページ）を破棄する。
        # 逆順だと終了時に "Release of profile requested but WebEnginePage still not deleted" と警告が出る
        for view in self.findChildren(QWebEngineView):
            if shiboken6.isValid(view):
                shiboken6.delete(view)
        super().closeEvent(event)


_profiles: dict[str, QWebEngineProfile] = {}


def profile_for(client: ApiClient) -> QWebEngineProfile:
    """ログインしたユーザーごとに別の Cookie 保存場所を使う（同じPCで別の人が使っても混ざらない）"""
    host = QUrl(client.base_url).host() or "local"
    key = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{host}_{client.user.username}")
    if key not in _profiles:
        storage = Path.home() / ".point-client" / key
        storage.mkdir(parents=True, exist_ok=True)
        profile = QWebEngineProfile("itopo-" + key, QApplication.instance())
        profile.setPersistentStoragePath(str(storage))
        profile.setCachePath(str(storage / "cache"))
        profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
        )
        _profiles[key] = profile
    return _profiles[key]


# ==========================================
# ログイン画面
# ==========================================
class LoginDialog(QDialog):
    def __init__(self, settings: QSettings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.client: ApiClient | None = None
        self.setWindowTitle("いとPO - ログイン")
        self.setMinimumWidth(420)

        lay = QVBoxLayout(self)
        title = QLabel("いとPO")
        title.setStyleSheet("font-size: 22px; font-weight: bold; color: #2f4f7f;")
        title.setAlignment(Qt.AlignCenter)
        lay.addWidget(title)

        form = QFormLayout()
        self.server_edit = QLineEdit(
            os.environ.get("ITOPO_SERVER_URL")
            or str(settings.value("server_url", "") or "")
            or DEFAULT_SERVER_URL)
        self.server_edit.setPlaceholderText("https://○○○.onrender.com")
        self.username_edit = QLineEdit(str(settings.value("last_username", "") or ""))
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        form.addRow("サーバーURL:", self.server_edit)
        form.addRow("ユーザー名:", self.username_edit)
        form.addRow("パスワード:", self.password_edit)
        lay.addLayout(form)

        self.message = QLabel("")
        self.message.setWordWrap(True)
        self.message.setStyleSheet("color: #c0392b;")
        lay.addWidget(self.message)

        self.login_btn = QPushButton("ログイン")
        self.login_btn.setDefault(True)
        self.login_btn.clicked.connect(self.try_login)
        lay.addWidget(self.login_btn)

        note = QLabel("アカウントは管理者が発行します。")
        note.setStyleSheet("color: #888;")
        lay.addWidget(note)
        (self.password_edit if self.username_edit.text() else self.username_edit).setFocus()

    def try_login(self) -> bool:
        server = self.server_edit.text().strip()
        username = self.username_edit.text().strip()
        password = self.password_edit.text()
        if not (server and username and password):
            self.message.setText("サーバーURL・ユーザー名・パスワードを入力してください。")
            return False
        if not server.startswith(("http://", "https://")):
            server = "https://" + server
        self.message.setStyleSheet("color: #555;")
        self.message.setText("接続中…（サーバーが休止中だと1分ほどかかります）")
        client = ApiClient(server)
        try:
            busy_call(self, client.login, username, password)
        except ApiError as e:
            client.close()
            self.message.setStyleSheet("color: #c0392b;")
            self.message.setText(str(e))
            self.password_edit.clear()
            self.password_edit.setFocus()
            return False
        self.settings.setValue("server_url", server)
        self.settings.setValue("last_username", username)
        self.client = client
        self.accept()
        return True


# ==========================================
# 案件詳細（ユーザー画面と管理者のプレビューで共通）
# ==========================================
class OfferDetailPanel(QWidget):
    """アプリ独自の案件詳細＋獲得ボタンだけを切り抜いた WebView"""

    def __init__(self, profile, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)

        card = QFrame()
        card.setObjectName("card")
        card.setStyleSheet(
            "#card { background: white; border: 1px solid #dde3ec; border-radius: 8px; }"
            "#card QLabel { background: transparent; }")
        c = QVBoxLayout(card)
        self.name_label = QLabel()
        self.name_label.setStyleSheet("font-size: 20px; font-weight: bold;")
        self.name_label.setWordWrap(True)
        self.reward_label = QLabel()
        self.reward_label.setStyleSheet(
            "font-size: 16px; font-weight: bold; color: #e67e22;")
        self.description_label = QLabel()
        self.description_label.setWordWrap(True)
        self.conditions_title = QLabel("獲得条件")
        self.conditions_title.setStyleSheet("font-weight: bold; color: #2f4f7f; margin-top: 6px;")
        self.conditions_label = QLabel()
        self.conditions_label.setWordWrap(True)
        for w in (self.name_label, self.reward_label, self.description_label,
                  self.conditions_title, self.conditions_label):
            w.setTextInteractionFlags(Qt.TextSelectableByMouse)
            c.addWidget(w)
        lay.addWidget(card)

        # 獲得ボタンの状態に応じた案内（見つからないときはログイン用の操作も出す）
        status = QHBoxLayout()
        status.setContentsMargins(0, 8, 0, 0)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_button = QPushButton()
        self.status_button.clicked.connect(self._on_status_button)
        status.addWidget(self.status_label, 1)
        status.addWidget(self.status_button)
        lay.addLayout(status)

        self.web = DetailWebView(profile)
        self.web.state_changed.connect(self._on_state)
        lay.addWidget(self.web, 1)
        self._on_state("loading")

    _MESSAGES = {
        "loading": ("color: #666;", "読み込み中です…", ""),
        "found": ("color: #666;",
                  "下のボタンを押すと、いつものブラウザ（Chrome や Edge など）で広告主のページが開きます。", ""),
        "notfound": ("color: #a04000; background: #fff4e5; padding: 6px; border-radius: 4px;",
                     "獲得ボタンが見つかりませんでした。ポイントサイトにログインしていない可能性があります"
                     "（ログインしていても出ない場合は、案件の設定を管理者に確認してください）。",
                     "ポイントサイトにログインする"),
        "fullpage": ("color: #1f4e79; background: #e8f1fb; padding: 6px; border-radius: 4px;",
                     "ページ全体を表示しています。ポイントサイトにログインしたら「案件ページに戻る」を押してください。",
                     "案件ページに戻る"),
    }

    def _on_state(self, state: str):
        style, text, button = self._MESSAGES.get(state, self._MESSAGES["loading"])
        self.status_label.setStyleSheet(style)
        self.status_label.setText(text)
        self.status_button.setText(button)
        self.status_button.setVisible(bool(button))

    def _on_status_button(self):
        if self.web.state == "fullpage":
            self.web.reload_offer()
        else:
            self.web.show_full_page()

    def show_offer(self, offer: Offer):
        self.name_label.setText(offer.name)
        self.reward_label.setText(f"報酬: {offer.reward}" if offer.reward else "")
        self.reward_label.setVisible(bool(offer.reward))
        self.description_label.setText(offer.description)
        self.description_label.setVisible(bool(offer.description))
        self.conditions_label.setText(offer.conditions)
        self.conditions_title.setVisible(bool(offer.conditions))
        self.conditions_label.setVisible(bool(offer.conditions))
        self.web.load_offer(offer)


# ==========================================
# 一般ユーザー画面
# ==========================================
class UserWindow(_SessionWindow):
    def __init__(self, client: ApiClient):
        super().__init__(client, "案件一覧")
        self.offers: list[Offer] = []

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.header(f"{client.user.display_name} さん"))

        splitter = QSplitter(Qt.Horizontal)
        sidebar = QWidget()
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(6, 6, 6, 6)
        side.addWidget(QLabel("あなたの案件"))
        self.list_widget = QListWidget()
        self.list_widget.setWordWrap(True)
        self.list_widget.currentItemChanged.connect(self._on_current_changed)
        side.addWidget(self.list_widget)
        reload_btn = QPushButton("最新の状態に更新")
        reload_btn.clicked.connect(self.refresh)
        side.addWidget(reload_btn)

        self.stack = QStackedWidget()
        self.empty_label = QLabel("左のリストから案件を選択してください。", alignment=Qt.AlignCenter)
        self.empty_label.setStyleSheet("color: #888; font-size: 16px;")
        self.stack.addWidget(self.empty_label)
        self.detail = OfferDetailPanel(profile_for(client))
        self.stack.addWidget(self.detail)

        splitter.addWidget(sidebar)
        splitter.addWidget(self.stack)
        splitter.setSizes([280, 920])
        root.addWidget(splitter, 1)
        self.setCentralWidget(central)
        self.refresh()

    def refresh(self):
        offers = self.api(self.client.my_offers)
        if offers is None:
            return
        self.offers = offers
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for offer in offers:
            text = f"{offer.name}\n{offer.reward}" if offer.reward else offer.name
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, offer)
            self.list_widget.addItem(item)
        self.list_widget.blockSignals(False)
        self.stack.setCurrentIndex(0)
        self.empty_label.setText("左のリストから案件を選択してください。" if offers
                                 else "まだ案件が割り振られていません。")

    def _on_current_changed(self, item, _prev):
        if item is not None:
            self.show_offer(item.data(Qt.UserRole))

    def show_offer(self, offer: Offer):
        self.stack.setCurrentIndex(1)
        self.detail.show_offer(offer)


# ==========================================
# 管理者画面
# ==========================================
class OfferDialog(QDialog):
    def __init__(self, offer: Offer | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("案件の編集" if offer else "案件の追加")
        self.resize(560, 480)
        self._id = offer.id if offer else None
        form = QFormLayout(self)
        self.name_edit = QLineEdit(offer.name if offer else "")
        self.reward_edit = QLineEdit(offer.reward if offer else "")
        self.reward_edit.setPlaceholderText("例: 1,000pt")
        self.description_edit = QPlainTextEdit(offer.description if offer else "")
        self.conditions_edit = QPlainTextEdit(offer.conditions if offer else "")
        self.url_edit = QLineEdit(offer.url if offer else "")
        self.selector_edit = QLineEdit(offer.selector if offer else "")
        self.selector_edit.setPlaceholderText("例: #get-btn")
        form.addRow("案件名 *:", self.name_edit)
        form.addRow("報酬:", self.reward_edit)
        form.addRow("説明:", self.description_edit)
        form.addRow("獲得条件:", self.conditions_edit)
        form.addRow("案件ページURL *:", self.url_edit)
        form.addRow("ボタンのセレクタ (CSS) *:", self.selector_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _check(self):
        if not (self.name_edit.text().strip() and self.url_edit.text().strip()
                and self.selector_edit.text().strip()):
            QMessageBox.warning(self, "入力不足", "* の項目は必ず入力してください。")
            return
        self.accept()

    def get_data(self) -> Offer:
        return Offer(
            id=self._id,
            name=self.name_edit.text().strip(),
            reward=self.reward_edit.text().strip(),
            description=self.description_edit.toPlainText().strip(),
            conditions=self.conditions_edit.toPlainText().strip(),
            url=self.url_edit.text().strip(),
            selector=self.selector_edit.text().strip(),
        )


class UserDialog(QDialog):
    def __init__(self, user: User | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ユーザーの編集" if user else "ユーザーの追加")
        self.setMinimumWidth(420)
        form = QFormLayout(self)
        self.username_edit = QLineEdit(user.username if user else "")
        self.username_edit.setPlaceholderText("半角英数字（ログインに使う）")
        self.username_edit.setEnabled(user is None)  # ユーザー名は後から変えない
        self.display_edit = QLineEdit(user.display_name if user else "")
        self.role_combo = QComboBox()
        self.role_combo.addItem("一般ユーザー", "user")
        self.role_combo.addItem("管理者", "admin")
        if user and user.role == "admin":
            self.role_combo.setCurrentIndex(1)
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setPlaceholderText(
            "変更するときだけ入力（8文字以上）" if user else "8文字以上")
        self.active_check = QCheckBox("ログインできる（外すと無効）")
        self.active_check.setChecked(user.active if user else True)
        form.addRow("ユーザー名:", self.username_edit)
        form.addRow("表示名:", self.display_edit)
        form.addRow("権限:", self.role_combo)
        form.addRow("パスワード:", self.password_edit)
        if user:
            form.addRow("", self.active_check)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class PreviewDialog(QDialog):
    """管理者が案件をユーザーと同じ見た目で確認する画面"""

    def __init__(self, profile, offer: Offer, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"プレビュー: {offer.name}")
        self.resize(1000, 750)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.panel = OfferDetailPanel(profile)
        lay.addWidget(self.panel)
        self.panel.show_offer(offer)

    def done(self, r):
        view = self.panel.web.view
        if shiboken6.isValid(view):
            shiboken6.delete(view)
        super().done(r)


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setStretchLastSection(True)
    return t


class AdminWindow(_SessionWindow):
    def __init__(self, client: ApiClient):
        super().__init__(client, "管理者画面")
        self.offers: list[Offer] = []
        self.users: list[User] = []

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.header(f"管理者: {client.user.display_name}"))
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_offers_tab(), "案件")
        self.tabs.addTab(self._build_users_tab(), "ユーザー")
        self.tabs.addTab(self._build_assign_tab(), "割り振り")
        root.addWidget(self.tabs, 1)
        self.setCentralWidget(central)
        self.reload()

    # ---------- 画面の組み立て ----------
    def _buttons(self, *specs) -> QHBoxLayout:
        row = QHBoxLayout()
        for text, slot in specs:
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch()
        return row

    def _build_offers_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addLayout(self._buttons(
            ("＋ 案件を追加", self.add_offer), ("編集", self.edit_offer), ("削除", self.delete_offer),
            ("プレビュー", self.preview_offer), ("offers.json から取り込み", self.import_offers)))
        self.offer_table = _table(["ID", "案件名", "報酬", "URL"])
        self.offer_table.doubleClicked.connect(self.edit_offer)
        lay.addWidget(self.offer_table)
        return w

    def _build_users_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addLayout(self._buttons(("＋ ユーザーを追加", self.add_user), ("編集", self.edit_user)))
        self.user_table = _table(["ID", "ユーザー名", "表示名", "権限", "状態"])
        self.user_table.doubleClicked.connect(self.edit_user)
        lay.addWidget(self.user_table)
        return w

    def _build_assign_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        left = QVBoxLayout()
        left.addWidget(QLabel("ユーザー"))
        self.assign_users = QListWidget()
        self.assign_users.currentItemChanged.connect(self._load_assignments)
        left.addWidget(self.assign_users)
        right = QVBoxLayout()
        right.addWidget(QLabel("このユーザーに見せる案件（チェックを入れて保存）"))
        self.assign_offers = QListWidget()
        right.addWidget(self.assign_offers)
        self.assign_save = QPushButton("割り振りを保存")
        self.assign_save.clicked.connect(self.save_assignments)
        right.addWidget(self.assign_save)
        lay.addLayout(left, 1)
        lay.addLayout(right, 2)
        return w

    # ---------- 一覧の更新 ----------
    def reload(self):
        offers = self.api(self.client.list_offers)
        users = self.api(self.client.list_users)
        if offers is None or users is None:
            return
        self.offers, self.users = offers, users

        self.offer_table.setRowCount(len(offers))
        for r, o in enumerate(offers):
            for c, v in enumerate([str(o.id), o.name, o.reward, o.url]):
                self.offer_table.setItem(r, c, QTableWidgetItem(v))

        self.user_table.setRowCount(len(users))
        for r, u in enumerate(users):
            vals = [str(u.id), u.username, u.display_name,
                    "管理者" if u.is_admin else "一般", "有効" if u.active else "無効"]
            for c, v in enumerate(vals):
                self.user_table.setItem(r, c, QTableWidgetItem(v))

        current = self.assign_users.currentItem()
        current_id = current.data(Qt.UserRole).id if current else None
        self.assign_users.blockSignals(True)
        self.assign_users.clear()
        for u in users:
            if u.is_admin:
                continue
            item = QListWidgetItem(f"{u.display_name}（{u.username}）" + ("" if u.active else " ※無効"))
            item.setData(Qt.UserRole, u)
            self.assign_users.addItem(item)
            if u.id == current_id:
                self.assign_users.setCurrentItem(item)
        self.assign_users.blockSignals(False)
        self._load_assignments(self.assign_users.currentItem(), None)

    def _selected(self, table: QTableWidget, items: list):
        row = table.currentRow()
        if 0 <= row < len(items) and table.selectionModel().hasSelection():
            return items[row]
        QMessageBox.information(self, "選択してください", "一覧から1行選んでください。")
        return None

    # ---------- 案件 ----------
    def add_offer(self):
        dlg = OfferDialog(parent=self)
        if dlg.exec() == QDialog.Accepted and self.api(self.client.create_offer, dlg.get_data()):
            self.reload()

    def edit_offer(self, *_):
        offer = self._selected(self.offer_table, self.offers)
        if offer is None:
            return
        dlg = OfferDialog(offer, self)
        if dlg.exec() == QDialog.Accepted and self.api(self.client.update_offer, dlg.get_data()):
            self.reload()

    def delete_offer(self):
        offer = self._selected(self.offer_table, self.offers)
        if offer is None:
            return
        if QMessageBox.question(self, "削除の確認",
                                f"「{offer.name}」を削除しますか？\n割り振りも外れます。") != QMessageBox.Yes:
            return
        if self.api(self.client.delete_offer, offer.id):
            self.reload()

    def preview_offer(self):
        offer = self._selected(self.offer_table, self.offers)
        if offer is not None:
            PreviewDialog(profile_for(self.client), offer, self).exec()

    def import_offers(self):
        path, _ = QFileDialog.getOpenFileName(self, "offers.json を選択", "", "JSON (*.json)")
        if not path:
            return
        try:
            offers = load_offers_json(Path(path))
        except (OSError, ValueError, TypeError) as e:
            QMessageBox.warning(self, "読み込めません", str(e))
            return
        added = 0
        for o in offers:
            if self.api(self.client.create_offer, o) is None:
                break
            added += 1
        QMessageBox.information(self, "取り込み", f"{added} 件の案件を追加しました。")
        self.reload()

    # ---------- ユーザー ----------
    def add_user(self):
        dlg = UserDialog(parent=self)
        if dlg.exec() != QDialog.Accepted:
            return
        user = self.api(self.client.create_user, dlg.username_edit.text().strip(),
                        dlg.password_edit.text(), dlg.display_edit.text().strip(),
                        dlg.role_combo.currentData())
        if user:
            self.reload()

    def edit_user(self, *_):
        user = self._selected(self.user_table, self.users)
        if user is None:
            return
        dlg = UserDialog(user, self)
        if dlg.exec() != QDialog.Accepted:
            return
        changes = {"display_name": dlg.display_edit.text().strip(),
                   "role": dlg.role_combo.currentData(),
                   "active": dlg.active_check.isChecked()}
        if dlg.password_edit.text():
            changes["password"] = dlg.password_edit.text()
        if self.api(self.client.update_user, user.id, **changes):
            if user.id == self.client.user.id and (
                    changes["role"] != "admin" or not changes["active"] or "password" in changes):
                QMessageBox.information(self, "ログアウト", "自分のアカウントを変更したため、ログアウトします。もう一度ログインしてください。")
                self.logout()
                return
            self.reload()

    # ---------- 割り振り ----------
    def _load_assignments(self, item, _prev):
        self.assign_offers.clear()
        self.assign_save.setEnabled(item is not None)
        if item is None:
            return
        assigned = self.api(self.client.get_assignments, item.data(Qt.UserRole).id)
        if assigned is None:
            return
        for o in self.offers:
            it = QListWidgetItem(f"{o.name}　{o.reward}".strip())
            it.setData(Qt.UserRole, o.id)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if o.id in assigned else Qt.Unchecked)
            self.assign_offers.addItem(it)

    def save_assignments(self):
        item = self.assign_users.currentItem()
        if item is None:
            return
        ids = [self.assign_offers.item(i).data(Qt.UserRole) for i in range(self.assign_offers.count())
               if self.assign_offers.item(i).checkState() == Qt.Checked]
        if self.api(self.client.set_assignments, item.data(Qt.UserRole).id, ids) is not None:
            QMessageBox.information(self, "保存しました",
                                    f"{item.data(Qt.UserRole).display_name} さんに {len(ids)} 件を割り振りました。")


# ==========================================
# 起動
# ==========================================
def main() -> int:
    app = QApplication(sys.argv)
    settings = QSettings("Itopo", "Itopo")
    while True:
        login = LoginDialog(settings)
        if login.exec() != QDialog.Accepted:
            return 0
        client = login.client
        win = AdminWindow(client) if client.user.is_admin else UserWindow(client)
        if not win.logged_out:  # 起動直後にログインが切れていた場合は表示しない
            win.show()
            app.exec()
        logged_out = win.logged_out
        shiboken6.delete(win)
        client.close()
        if not logged_out:  # ウィンドウの × で閉じたら終了、ログアウトならログイン画面へ
            return 0


if __name__ == "__main__":
    sys.exit(main())
