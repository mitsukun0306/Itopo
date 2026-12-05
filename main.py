import sys, json
from pathlib import Path
from dataclasses import dataclass, asdict
from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, 
    QListWidget, QListWidgetItem, QPushButton, QLabel, QSplitter, 
    QDialog, QLineEdit, QFormLayout, QDialogButtonBox, QStackedWidget, QMessageBox
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
import shiboken6

# ==========================================
# データモデル
# ==========================================
@dataclass
class Offer:
    name: str
    url: str
    selector: str

DATA_FILE = Path("offers.json")

def load_offers() -> list[Offer]:
    if DATA_FILE.exists():
        with open(DATA_FILE, encoding="utf-8") as f:
            return [Offer(**d) for d in json.load(f)]
    return []

def save_offers(offers: list[Offer]):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump([asdict(o) for o in offers], f, ensure_ascii=False, indent=2)

# ==========================================
# マスク用JavaScript (完全切り抜き＆クリック透過版)
# ==========================================
MASK_JS_TEMPLATE = r"""
(function() {
    const SELECTOR = %s;
    const STYLE_ID = '__cutout_style';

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

    function applyMask(target) {
    // 1. すべての要素を非表示にし、クリックも透過させるCSS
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
    }

    // ボタンが既にあればすぐ切り抜く。無ければ後から描画されるのを待つ
    const found = document.querySelector(SELECTOR);
    if (found) { applyMask(found); return; }

    const WAIT_MS = 15000;  // これ以上待っても出なければ諦める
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
# 案件追加ダイアログ
# ==========================================
class AddOfferDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("案件の追加")
        self.resize(400, 200)
        layout = QFormLayout(self)
        
        self.name_edit = QLineEdit()
        self.url_edit = QLineEdit()
        self.selector_edit = QLineEdit()
        
        layout.addRow("案件名 (サイト名):", self.name_edit)
        layout.addRow("URL:", self.url_edit)
        layout.addRow("セレクタ (CSS):", self.selector_edit)
        
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def get_data(self) -> Offer:
        return Offer(
            name=self.name_edit.text().strip(),
            url=self.url_edit.text().strip(),
            selector=self.selector_edit.text().strip()
        )

# ==========================================
# Webビューア（詳細画面）
# ==========================================
class DetailWebView(QWidget):
    def __init__(self, profile, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        
        self.view = QWebEngineView()
        # カスタムページをセット
        self.page = ExternalBrowserPage(profile, self.view)
        self.view.setPage(self.page)
        layout.addWidget(self.view)
        
        self.current_selector = ""
        self.view.loadFinished.connect(self._on_load_finished)

    def load_offer(self, offer: Offer):
        self.current_selector = offer.selector
        # 前の案件のURLが残っていても影響しないよう、新しい案件URLから直接決める
        self.page.initial_domain = registrable_domain(QUrl(offer.url).host())
        self.view.load(QUrl(offer.url))

    def _on_load_finished(self, ok):
        if ok and self.current_selector:
            js = MASK_JS_TEMPLATE % json.dumps(self.current_selector)
            self.page.runJavaScript(js)

# ==========================================
# メインウィンドウ
# ==========================================
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ポイント案件まとめアプリ")
        self.resize(1200, 800)
        self.offers = load_offers()

        storage = Path.home() / ".point-client"
        storage.mkdir(exist_ok=True)
        self.profile = QWebEngineProfile("pointclient", self)
        self.profile.setPersistentStoragePath(str(storage))
        self.profile.setCachePath(str(storage / "cache"))
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
        )

        splitter = QSplitter(Qt.Horizontal)
        
        sidebar = QWidget()
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(5, 5, 5, 5)
        
        add_btn = QPushButton("＋ 新しい案件を追加")
        add_btn.clicked.connect(self.add_offer)
        sidebar_layout.addWidget(add_btn)
        
        self.list_widget = QListWidget()
        self.list_widget.itemClicked.connect(self.on_item_clicked)
        sidebar_layout.addWidget(self.list_widget)
        
        self.stacked_widget = QStackedWidget()
        
        welcome_widget = QLabel("左のリストから案件を選択してください。\n\n※ボタンを押すと、通常のブラウザが立ち上がります。", alignment=Qt.AlignCenter)
        welcome_widget.setStyleSheet("color: #888; font-size: 16px;")
        self.stacked_widget.addWidget(welcome_widget)
        
        self.detail_view = DetailWebView(self.profile)
        self.stacked_widget.addWidget(self.detail_view)

        splitter.addWidget(sidebar)
        splitter.addWidget(self.stacked_widget)
        splitter.setSizes([250, 950])
        
        self.setCentralWidget(splitter)
        self.refresh_list()

    def refresh_list(self):
        self.list_widget.clear()
        for offer in self.offers:
            item = QListWidgetItem(offer.name)
            item.setData(Qt.UserRole, offer)
            self.list_widget.addItem(item)

    def add_offer(self):
        dialog = AddOfferDialog(self)
        if dialog.exec() == QDialog.Accepted:
            new_offer = dialog.get_data()
            if new_offer.name and new_offer.url and new_offer.selector:
                self.offers.append(new_offer)
                save_offers(self.offers)
                self.refresh_list()
            else:
                QMessageBox.warning(self, "エラー", "すべての項目を入力してください。")

    def closeEvent(self, event):
        # プロファイルより先に WebView（とページ）を破棄する。
        # 逆順だと終了時に "Release of profile requested but WebEnginePage still not deleted" と警告が出る
        if shiboken6.isValid(self.detail_view.view):
            shiboken6.delete(self.detail_view.view)
        super().closeEvent(event)

    def on_item_clicked(self, item: QListWidgetItem):
        offer = item.data(Qt.UserRole)
        if offer:
            self.stacked_widget.setCurrentIndex(1)
            self.detail_view.load_offer(offer)

if __name__ == "__main__":
    app = QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())