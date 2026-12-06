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

from PySide6.QtCore import QByteArray, QEventLoop, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QSpinBox, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
import shiboken6

from api_client import ApiClient, ApiError, Offer, Site, User

# 配布するときにサーバーのURLをここに書いておくと、ログイン画面に最初から入ります
DEFAULT_SERVER_URL = "https://itopo-server.onrender.com"


def load_offers_json(path: Path) -> list[Offer]:
    """以前の offers.json（name/url/selector のリスト）を読み込む。管理者画面の取り込みで使う"""
    with open(path, encoding="utf-8") as f:
        return [Offer.from_dict(d) for d in json.load(f)]


# ロボット確認（reCAPTCHA / hCaptcha / Cloudflare Turnstile）を見分ける共通部分
CAPTCHA_JS_COMMON = r"""
    const CAPTCHA_SEL = '.g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey], iframe[src*="recaptcha"], '
        + 'iframe[src*="hcaptcha.com"], iframe[src*="challenges.cloudflare.com"]';
    const CAPTCHA_TOKEN_SEL = 'textarea[name="g-recaptcha-response"], textarea[name="h-captcha-response"], '
        + 'input[name="cf-turnstile-response"]';
    function captchaEls() {
        const els = [...document.querySelectorAll(CAPTCHA_SEL)].filter(e => {
            if (e.closest('.grecaptcha-badge') || e.getAttribute('data-size') === 'invisible') return false;
            const r = e.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        });
        // Turnstile は部品を見えない場所（shadow DOM）に描くことがある（Cloudflare の確認画面も同じ）。
        // 応答用の隠し欄の近くで、部品の大きさがある要素を部品とみなす
        for (const inp of document.querySelectorAll('input[name="cf-turnstile-response"]')) {
            let box = inp.parentElement;
            for (let i = 0; box && i < 3; i++, box = box.parentElement) {
                const r = box.getBoundingClientRect();
                if (r.width > 0 && r.height >= 40 && r.height < 400) break;
            }
            if (!box || box === document.body || els.some(e => e.contains(box) || box.contains(e))) continue;
            box.setAttribute('data-captcha-target', '1');
            els.push(box);
        }
        return els;
    }
    function captchaSolved() {
        return [...document.querySelectorAll(CAPTCHA_TOKEN_SEL)].some(e => e.value);
    }
    function cfChallengePage() {   // Cloudflare の「確認しています」画面（ページ全体がロボット確認）
        return /just a moment|しばらくお待ちください/i.test(document.title)
            || !!document.querySelector('#challenge-form, #challenge-stage, '
                + 'div[id^="cf-chl"]:not([id^="cf-chl-widget"]), form[id^="cf-chl"]');
        // ※普通のページの Turnstile も id="cf-chl-widget-…" の欄を作るので、それは確認画面とみなさない
    }
    // ロボット確認の部品だけを表示する（他は隠す）。部品がまだ描かれていなければ灰色のまま待つ。
    // allowPage のときは、部品が見つからなければページ全体を見せる（止まったままにしないため）
    function cutoutCaptcha(allowPage) {
        const els = captchaEls();
        const old = document.getElementById('__cutout_style');
        if (!els.length && allowPage) { if (old) old.remove(); return 'page'; }
        if (!old || old.dataset.kind !== 'captcha') {
            if (old) old.remove();
            const style = document.createElement('style');
            style.id = '__cutout_style';
            style.dataset.kind = 'captcha';
            style.innerHTML = `
                body * { visibility: hidden !important; pointer-events: none !important; }
                html, body { background: #f0f0f0 !important; }
                .g-recaptcha, .g-recaptcha *, .h-captcha, .h-captcha *, .cf-turnstile, .cf-turnstile *,
                [data-sitekey], [data-sitekey] *, iframe[src*="recaptcha"], iframe[src*="hcaptcha.com"],
                iframe[src*="challenges.cloudflare.com"], [data-captcha-target], [data-captcha-target] *
                    { visibility: visible !important; pointer-events: auto !important; }
                .grecaptcha-badge, .grecaptcha-badge * { visibility: hidden !important; }
            `;
            (document.head || document.documentElement).appendChild(style);
        }
        if (els.length && !window.__captchaScrolled) {
            els[0].scrollIntoView({block: 'center', inline: 'center'});
            window.__captchaScrolled = true;
        }
        return els.length ? 'shown' : 'waiting';
    }
"""

# ロボット確認の部品だけを表示する（ID・パスワード欄などは隠す）
def captcha_show_js(allow_page: bool) -> str:
    return "(function() {\n" + CAPTCHA_JS_COMMON + "\n    return cutoutCaptcha(%s);\n})()" % json.dumps(allow_page)


# ロボット確認が済んだか（済んだ／消えたなら 'ready'）
CAPTCHA_CHECK_JS = r"""
(function() {
""" + CAPTCHA_JS_COMMON + r"""
    return (captchaSolved() || captchaEls().length === 0) && !cfChallengePage() ? 'ready' : 'wait';
})()
"""

# ログイン後の「確認コード（ワンタイムパスワード）」入力欄。メール等で届くコードはユーザーが入れる
OTP_JS_COMMON = r"""
    function otpVisible(el) { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; }
    function otpInputs() {
        const all = [...document.querySelectorAll('input')].filter(e =>
            otpVisible(e) && !['password', 'email', 'hidden', 'checkbox', 'radio', 'submit', 'button']
                .includes((e.type || '').toLowerCase()));
        const named = all.filter(e => e.autocomplete === 'one-time-code'
            || /otp|one.?time|2fa|two.?factor|totp|mfa|verif|auth.?code|security.?code|^code$|pin|確認コード|認証コード|ワンタイム/i
                .test([e.name, e.id, e.placeholder, e.getAttribute('aria-label') || ''].join(' ')));
        if (named.length) return named;
        const singles = all.filter(e => e.maxLength === 1);   // 1文字ずつの入力欄が並ぶタイプ
        return singles.length >= 4 ? singles : [];
    }
"""

OTP_CHECK_JS = r"""
(function() {
""" + OTP_JS_COMMON + r"""
    return otpInputs().length > 0;
})()
"""

# 確認コードの入力欄（とその送信ボタンを含むまとまり）だけを表示する
OTP_SHOW_JS = r"""
(function() {
""" + OTP_JS_COMMON + r"""
    const inputs = otpInputs();
    if (!inputs.length) return 'none';
    let box = inputs[0].form;
    if (!box) {
        box = inputs[0];
        for (let i = 0; i < 8 && box.parentElement; i++) {
            box = box.parentElement;
            if (inputs.every(e => box.contains(e)) && box.querySelector('button, input[type=submit], [role=button]')) break;
        }
    }
    document.querySelectorAll('[data-otp-target]').forEach(e => e.removeAttribute('data-otp-target'));
    box.setAttribute('data-otp-target', '1');
    const old = document.getElementById('__cutout_style');
    if (old) old.remove();
    const style = document.createElement('style');
    style.id = '__cutout_style';
    style.innerHTML = `
        body * { visibility: hidden !important; }
        body { background: #f0f0f0 !important; }
        [data-otp-target], [data-otp-target] * { visibility: visible !important; }
    `;
    (document.head || document.documentElement).appendChild(style);
    box.scrollIntoView({block: 'center', inline: 'center'});
    inputs[0].focus();
    return 'shown';
})()
"""

# ==========================================
# マスク用JavaScript (完全切り抜き＆クリック透過版)
# ==========================================
MASK_JS_TEMPLATE = r"""
(function() {
    // 設定: selector（獲得ボタン）, waitMs（待ち時間）, loggedOutSel（未ログインの目印）,
    //       mode（"redirect" か "qr"）, qrSel（QRコードのセレクタ。空なら押した後に出た画像から自動で探す）
    const CFG = %s;
    const STYLE_ID = '__cutout_style';
""" + CAPTCHA_JS_COMMON + r"""
    window.__cutoutState = 'waiting';

    // ---- 前回の切り抜き・待機処理を片付ける ----
    function clearTargets() {
        (window.__cutoutTargets || []).forEach(el => {
            el.style.removeProperty('visibility');
            el.style.removeProperty('pointer-events');
            el.removeAttribute('data-cutout-target');
        });
        window.__cutoutTargets = [];
    }
    const oldStyle = document.getElementById(STYLE_ID);
    if (oldStyle) oldStyle.remove();
    clearTargets();
    if (window.__cutoutObserver) { window.__cutoutObserver.disconnect(); window.__cutoutObserver = null; }
    clearTimeout(window.__cutoutTimer);
    if (window.__qrObserver) { window.__qrObserver.disconnect(); window.__qrObserver = null; }
    clearInterval(window.__qrTimer);

    // すべての要素を非表示にし、クリックも透過させる。切り抜く要素（とその中身）だけは表示する
    function setStyle() {
        const old = document.getElementById(STYLE_ID);
        if (old) old.remove();
        const style = document.createElement('style');
        style.id = STYLE_ID;
        style.innerHTML = `
            body * { visibility: hidden !important; pointer-events: none !important; }
            body { background: #f0f0f0 !important; }
            [data-cutout-target], [data-cutout-target] * { visibility: visible !important; pointer-events: auto !important; }
        `;
        (document.head || document.documentElement).appendChild(style);
    }

    function applyMask(target, state) {
        setStyle();
        clearTargets();
        target.setAttribute('data-cutout-target', '');
        // 対象とその親要素だけを強制的に表示＆クリック可能にする
        let el = target;
        while (el && el.tagName !== 'BODY') {
            el.style.setProperty('visibility', 'visible', 'important');
            el.style.setProperty('pointer-events', 'auto', 'important');
            window.__cutoutTargets.push(el);
            el = el.parentElement;
        }
        target.scrollIntoView({block: 'center', inline: 'center'});
        window.__cutoutState = state;
    }

    // ---- QRコード型: ボタンを押した後に出るQRコードだけを表示する ----
    function box(el) { const r = el.getBoundingClientRect(); return r; }
    function looksLikeQr(el) {
        const r = box(el);
        return r.width >= 80 && r.height >= 80 && Math.abs(r.width - r.height) <= r.width * 0.25;
    }
    function findQr(heuristic) {
        if (CFG.qrSel) {
            let q = null;
            try { q = document.querySelector(CFG.qrSel); } catch (e) {}
            if (q && box(q).width > 10 && box(q).height > 10) return q;
            return null;
        }
        if (!heuristic) return null;
        let best = null, bestScore = 0;
        for (const el of document.querySelectorAll('canvas, svg, img')) {
            if (el.hasAttribute('data-cutout-old')) continue;            // 押す前からあった画像は除く
            if (el.parentElement && el.parentElement.closest('svg')) continue;
            if (!looksLikeQr(el)) continue;
            const cls = typeof el.className === 'string' ? el.className : (el.className.baseVal || '');
            const hint = (el.id + ' ' + cls + ' ' + (el.alt || '') + ' ' + (el.src || '')).toLowerCase();
            const r = box(el);
            const score = r.width * r.height * (hint.includes('qr') ? 10 : 1);
            if (score > bestScore) { best = el; bestScore = score; }
        }
        return best;
    }
    function watchQr(heuristic) {
        const tryFind = () => {
            const q = findQr(heuristic);
            if (!q) return false;
            if (window.__qrObserver) { window.__qrObserver.disconnect(); window.__qrObserver = null; }
            clearInterval(window.__qrTimer);
            applyMask(q, 'qr');
            return true;
        };
        if (tryFind()) return;
        const obs = new MutationObserver(tryFind);
        obs.observe(document.documentElement, {childList: true, subtree: true, attributes: true,
                                               attributeFilter: ['class', 'style', 'src', 'hidden']});
        window.__qrObserver = obs;
        let n = 0;
        window.__qrTimer = setInterval(() => {   // canvas に後から描かれる場合などのために定期的にも探す
            if (tryFind() || ++n > 120) { clearInterval(window.__qrTimer); }
        }, 500);
    }

    function onButton(btn) {
        applyMask(btn, 'found');
        if (CFG.mode !== 'qr') return;
        // 押す前から画面に出ている画像は QR の候補から外す（ロゴやアイコンを誤って選ばないため）
        document.querySelectorAll('canvas, svg, img').forEach(e => {
            const r = box(e);
            if (r.width > 0 && r.height > 0) e.setAttribute('data-cutout-old', '');
        });
        if (CFG.qrSel) watchQr(false);
        // ユーザーがボタンを押したら QR を探し始める（アプリはボタンを押さない）
        btn.addEventListener('click', () => watchQr(true), {capture: true, once: true});
    }

    // ---- 未ログインの目印（ログインリンクなど）。ボタンより優先して判断する ----
    function hasLoggedOutMarker() {   // 画面に出ている（非表示でない）目印だけを数える
        if (!CFG.loggedOutSel) return false;
        try {
            return [...document.querySelectorAll(CFG.loggedOutSel)].some(e => e.getClientRects().length > 0);
        } catch (e) { return false; }
    }
    function markLoggedOut() {
        if (window.__cutoutObserver) { window.__cutoutObserver.disconnect(); window.__cutoutObserver = null; }
        clearTimeout(window.__cutoutTimer);
        if (window.__qrObserver) { window.__qrObserver.disconnect(); window.__qrObserver = null; }
        clearInterval(window.__qrTimer);
        clearTargets();
        setStyle();   // ボタンが見えていても隠す
        window.__cutoutState = 'notfound';
    }
    // ボタンを切り抜いた後でも、目印が後から出てきたら未ログインとする（未ログインでもボタンが出るサイト向け）
    function watchMarkerAfterFound() {
        if (!CFG.loggedOutSel) return;
        const obs = new MutationObserver(() => { if (hasLoggedOutMarker()) { obs.disconnect(); markLoggedOut(); } });
        obs.observe(document.documentElement, {childList: true, subtree: true});
        setTimeout(() => obs.disconnect(), 6000);
    }

    // ---- Cloudflare などの「ロボット確認」画面（ページ全体）ならそのまま見せてユーザーに確認してもらう ----
    function showChallenge() {
        clearTimeout(window.__cutoutTimer);   // 確認中は「見つからない」にしない
        window.__cutoutState = 'captcha';
        // 確認の部品だけを切り抜く（ページ全体は見せない。部品が描かれるまでは灰色で待つ）
        cutoutCaptcha(false);
        clearInterval(window.__captchaTimer);
        window.__captchaTimer = setInterval(() => {
            if (!cfChallengePage()) { clearInterval(window.__captchaTimer); return; }
            cutoutCaptcha(false);
        }, 500);
    }

    // ---- 獲得ボタンを探す ----
    if (cfChallengePage()) {
        showChallenge();
        const obs = new MutationObserver(() => { if (!cfChallengePage()) obs.disconnect(); });
        obs.observe(document.documentElement, {childList: true, subtree: true});
        return;   // 確認が済むとページが切り替わり、もう一度ここから始まる
    }
    if (hasLoggedOutMarker()) { markLoggedOut(); return; }
    if (CFG.mode === 'qr' && CFG.qrSel && findQr(false)) { watchQr(false); return; }  // 既にQRの画面
    const found = document.querySelector(CFG.selector);
    if (found) { onButton(found); watchMarkerAfterFound(); return; }

    setStyle();  // ボタンを待っている間も全体を隠しておく
    if (CFG.mode === 'qr' && CFG.qrSel) watchQr(false);
    function loggedOut() {
        if (hasLoggedOutMarker()) { markLoggedOut(); return true; }
        return false;
    }
    const observer = new MutationObserver(() => {
        if (window.__cutoutState === 'qr') { observer.disconnect(); return; }
        const t = document.querySelector(CFG.selector);
        if (loggedOut()) return;
        if (t) {
            observer.disconnect();
            window.__cutoutObserver = null;
            clearTimeout(window.__cutoutTimer);
            onButton(t);
            watchMarkerAfterFound();
        }
    });
    observer.observe(document.documentElement, {childList: true, subtree: true});
    window.__cutoutObserver = observer;
    window.__cutoutTimer = setTimeout(() => {
        observer.disconnect();
        window.__cutoutObserver = null;
        if (window.__cutoutState === 'waiting') window.__cutoutState = 'notfound';  // ページは隠したまま
    }, CFG.waitMs);
    loggedOut();
})();
"""

UNMASK_JS = """
(function() {
    if (window.__cutoutObserver) {
        window.__cutoutObserver.disconnect();
        window.__cutoutObserver = null;
    }
    clearTimeout(window.__cutoutTimer);
    if (window.__qrObserver) { window.__qrObserver.disconnect(); window.__qrObserver = null; }
    clearInterval(window.__qrTimer);
    clearInterval(window.__captchaTimer);
    const style = document.getElementById('__cutout_style');
    if (style) style.remove();
    window.__cutoutState = 'off';
    if (window.__cutoutTargets) {
        window.__cutoutTargets.forEach(el => {
            el.style.removeProperty('visibility');
            el.style.removeProperty('pointer-events');
            el.removeAttribute('data-cutout-target');
        });
        window.__cutoutTargets = [];
    }
})();
"""

# ポイントサイトのログイン画面で ID とパスワードを入れて送信する（獲得ボタンは押さない）
LOGIN_FILL_JS_TEMPLATE = r"""
(function() {
    const USER_SEL = %s, PASS_SEL = %s, SUBMIT_SEL = %s, LOGIN_ID = %s, PASSWORD = %s, SKIP_CAPTCHA = %s,
          OPEN_SEL = %s, CAN_OPEN = %s;
""" + CAPTCHA_JS_COMMON + r"""
    function visible(el) { return el && (el.offsetParent !== null || el.getClientRects().length > 0); }
    function find(sel, fallbacks) {
        if (sel) return document.querySelector(sel);
        for (const f of fallbacks) {
            for (const el of document.querySelectorAll(f)) { if (visible(el)) return el; }
        }
        return null;
    }
    // ログイン画面の前に Cloudflare の確認画面が出た: ユーザーに確認してもらう
    if (cfChallengePage()) return 'captcha';
    const pass = find(PASS_SEL, ['input[type=password]']);
    const user = find(USER_SEL, [
        'input[type=email]', 'input[autocomplete=username]', 'input[name*=mail i]', 'input[id*=mail i]',
        'input[name*=login i]', 'input[name*=user i]', 'input[type=text]', 'input:not([type])']);
    if (!pass || !user) {
        // ポップアップ型: ログイン画面を開くボタン（「ログイン」など）を押して入力欄を出す（獲得ボタンではない）
        if (CAN_OPEN) {
            let opener = null;
            if (OPEN_SEL) { try { opener = document.querySelector(OPEN_SEL); } catch (e) {} }
            if (!opener) {
                const words = /^(ログイン|ログインする|サインイン|log ?in|sign ?in)$/i;
                opener = [...document.querySelectorAll('a, button, [role=button]')]
                    .find(el => visible(el) && words.test((el.textContent || '').trim()));
            }
            if (opener) { opener.click(); return 'opened'; }
        }
        return 'nofield';
    }
    // React などでも値が反映されるよう、ネイティブの setter で入れてイベントを出す
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    for (const [el, v] of [[user, LOGIN_ID], [pass, PASSWORD]]) {
        el.focus();
        setter.call(el, v);
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
    }
    // ロボット確認があれば、送信せずにユーザーに確認してもらう（アプリは確認を代行しない）
    if (!SKIP_CAPTCHA && captchaEls().length > 0 && !captchaSolved()) return 'captcha';
    const style = document.getElementById('__cutout_style');
    if (style) style.remove();
    const form = pass.form;
    let btn = SUBMIT_SEL ? document.querySelector(SUBMIT_SEL) : null;
    if (!btn && form) btn = form.querySelector('button[type=submit], input[type=submit], button:not([type])');
    if (btn) btn.click();
    else if (form) { form.requestSubmit ? form.requestSubmit() : form.submit(); }
    else return 'nosubmit';
    return 'submitted';
})()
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

QR_IMAGE_MAX_BYTES = 2 * 1024 * 1024
_IMAGE_TYPES = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".gif": "gif", ".webp": "webp"}


OFFER_STATUS = {"todo": "未着手", "in_progress": "進行中", "done": "完了"}


def image_file_to_data_url(path: str) -> str:
    """管理者が選んだQR画像ファイルを、サーバーに保存できる data URL にする"""
    import base64
    ext = os.path.splitext(path)[1].lower()
    if ext not in _IMAGE_TYPES:
        raise ValueError("PNG・JPEG・GIF・WebP の画像を選んでください。")
    with open(path, "rb") as f:
        data = f.read()
    if len(data) > QR_IMAGE_MAX_BYTES:
        raise ValueError("画像が大きすぎます（2MBまで）。")
    if QImage.fromData(data).isNull():
        raise ValueError("画像として読み込めませんでした。")
    return f"data:image/{_IMAGE_TYPES[ext]};base64," + base64.b64encode(data).decode("ascii")


def pixmap_from_data_url(data_url: str) -> "QPixmap | None":
    if not data_url or ";base64," not in data_url:
        return None
    pix = QPixmap()
    if not pix.loadFromData(QByteArray.fromBase64(data_url.split(";base64,", 1)[1].encode("ascii"))):
        return None
    return pix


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
    """案件のサイト内はアプリ内で表示し、別のサイトへ移るときだけ標準ブラウザで開くページ。

    ポイントサイト内の遷移（獲得ボタンのクリック計測など）はアプリ内のログイン状態のまま行い、
    広告主や ASP など別サイトへ移る時点で標準ブラウザへ渡す。
    """
    external_opened = Signal(QUrl)  # 標準ブラウザで開いたとき
    popup_inside = Signal(QUrl)  # ユーザーがリンクを押した／新しいタブのリンクをアプリ内で開いたとき

    def __init__(self, profile, parent=None):
        super().__init__(profile, parent)
        self.initial_domain = ""  # 案件URLの登録ドメイン（load_offer でセット）
        self.extra_domains: set[str] = set()  # 自動ログイン中だけ許すログイン画面のドメイン

    def is_inside(self, url: QUrl) -> bool:
        """アプリ内（ログイン状態のまま）で開いてよい URL か"""
        domain = registrable_domain(url.host())
        return domain == self.initial_domain or domain in self.extra_domains

    def open_external(self, url: QUrl):
        QDesktopServices.openUrl(url)
        self.external_opened.emit(url)

    def acceptNavigationRequest(self, url: QUrl, nav_type, is_main_frame):
        if is_main_frame and nav_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            self.popup_inside.emit(url)  # ユーザーがリンク（ボタン）を押した
        # iframe（広告など）の読み込みは対象外。http(s) 以外（about:blank 等）もそのまま通す
        if is_main_frame and self.initial_domain and url.scheme() in ("http", "https"):
            # 案件のサイトと異なるサイトへ遷移しようとした場合（提携先への移動など）
            if not self.is_inside(url):
                # WebView内での遷移をキャンセルし、OSの標準ブラウザで開く
                self.open_external(url)
                return False  # 遷移を拒否

        return super().acceptNavigationRequest(url, nav_type, is_main_frame)

    def createWindow(self, _type):
        # target="_blank" などで新しいウィンドウが要求された場合
        return _PopupPage(self.profile(), self)


class _PopupPage(QWebEnginePage):
    """target="_blank" などの新しいウィンドウの行き先を振り分ける一時ページ。

    - ポイントサイト内の URL（クリック計測用のURLなど）は、ログイン状態を保つため元のページで開く
      （その先で別サイトへ移るときに標準ブラウザへ渡る）
    - 別サイトの URL はそのまま標準ブラウザで開く
    """

    def __init__(self, profile, opener: ExternalBrowserPage):
        super().__init__(profile, opener)
        self.opener = opener

    def acceptNavigationRequest(self, url: QUrl, nav_type, is_main_frame):
        if url.scheme() in ("http", "https"):
            if self.opener.initial_domain and self.opener.is_inside(url):
                self.opener.popup_inside.emit(url)
                self.opener.load(url)
            else:
                self.opener.open_external(url)
            self.deleteLater()
            return False
        return super().acceptNavigationRequest(url, nav_type, is_main_frame)

# ==========================================
# Webビューア（詳細画面）
# ==========================================
class DetailWebView(QWidget):
    """案件ページを読み込み、獲得ボタンだけを切り抜いて見せる WebView。

    ボタンが一定時間見つからないとき（ポイントサイトに未ログインなど）は、ページを隠したまま、
    - login_provider が登録情報を返せば、ログイン画面へ移動して自動でログインし、案件ページに戻る
    - それでも見つからなければ state_changed("notfound") を出す。show_full_page() で手動ログイン用に全体を見せられる
    獲得ボタン自体は押さない（押すのはユーザー）。
    """
    state_changed = Signal(str)  # "loading" / "found" / "qr" / "captcha" / "notfound" / "logging_in" / "login_failed" / "fullpage" / "otp"
    POLL_MS = 300
    LOGIN_FIELD_WAIT_MS = 10000   # ログイン画面の入力欄が出るのを待つ時間
    LOGIN_SUBMIT_WAIT_MS = 15000  # 送信後の画面移動を待つ時間（移動しないサイト向け）

    def __init__(self, profile, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.view = QWebEngineView()
        # カスタムページをセット
        self.page = ExternalBrowserPage(profile, self.view)
        self.view.setPage(self.page)
        layout.addWidget(self.view)

        # ボタンが切り抜けるまでページの上に重ねる目隠し（読み込みやログインの様子を見せない）
        self.blind = QFrame(self)
        self.blind.setObjectName("blind")
        self.blind.setStyleSheet("#blind { background: #f0f0f0; } #blind QLabel { color: #444; font-size: 15px; }")
        blind_lay = QVBoxLayout(self.blind)
        blind_lay.addStretch()
        self.blind_label = QLabel(alignment=Qt.AlignCenter)
        self.blind_label.setWordWrap(True)
        blind_lay.addWidget(self.blind_label)
        self.blind_progress = QProgressBar()
        self.blind_progress.setRange(0, 0)  # 終わりの分からない処理用の動き続けるバー
        self.blind_progress.setTextVisible(False)
        self.blind_progress.setFixedWidth(280)
        blind_lay.addWidget(self.blind_progress, 0, Qt.AlignCenter)
        blind_lay.addStretch()
        self.blind_enabled = True  # 管理者がユーザーごとにオフにできる
        # 目隠しが長く続いたら（ロボット確認などで止まっている）、ページ全体を見せて操作できるようにする
        self._blind_watchdog = QTimer(self)
        self._blind_watchdog.setSingleShot(True)
        self._blind_watchdog.timeout.connect(self._on_blind_too_long)
        self._update_blind("")

        self.wait_ms = 15000  # ボタンが後から出るのを待つ時間
        self.login_provider = None  # offer -> 自動ログイン情報 dict か None
        self.current_offer: Offer | None = None
        self.current_selector = ""
        self.state = ""
        self.full_page = False  # ログイン用に全体表示中か
        self._login_tried = False
        self._found_polls = 0
        self._clicked = False
        self.notfound_reason = ""
        self._login_info: dict | None = None
        self._login_phase = ""  # "" / "fill"（入力欄待ち） / "submitted"（送信後）
        self._login_waited = 0
        self._poll = QTimer(self)
        self._poll.setInterval(self.POLL_MS)
        self._poll.timeout.connect(self._check_state)
        self._login_timer = QTimer(self)
        self._login_timer.setSingleShot(True)
        self._login_timer.timeout.connect(self._finish_login)
        self._captcha_timer = QTimer(self)
        self._captcha_timer.setInterval(1000)
        self._captcha_timer.timeout.connect(self._check_captcha)
        self._otp_timer = QTimer(self)
        self._otp_timer.setInterval(1000)
        self._otp_timer.timeout.connect(self._check_otp)
        self._otp_waited = 0
        self._post_captcha = False
        self._skip_captcha = False
        self._opener_clicked = False
        self._captcha_waited = 0
        # 標準ブラウザへ渡したあとは、少しして案件ページ（切り抜き）に戻す
        self._return_timer = QTimer(self)
        self._return_timer.setSingleShot(True)
        self._return_timer.timeout.connect(self.reload_offer)
        self.page.external_opened.connect(self._on_external_opened)
        self.page.popup_inside.connect(self._on_clicked)
        self.view.loadStarted.connect(self._on_load_started)
        self.view.loadFinished.connect(self._on_load_finished)

    _BLIND_TEXT = {
        "logging_in": "自動でログインしています…",
        "notfound": "獲得ボタンを表示できませんでした",
        "login_failed": "獲得ボタンを表示できませんでした",
    }

    def _update_blind(self, state: str):
        """切り抜きが終わるまで（found）と、ボタンが出なかったときはページを目隠しする"""
        if not self.blind_enabled or state in ("found", "fullpage", "qr", "captcha", "otp"):
            self._blind_watchdog.stop()
            self.blind.hide()
            return
        if state in ("notfound", "login_failed"):
            self._blind_watchdog.stop()  # 止まった状態（「ログインする」で全体を見られる）
        else:
            self._blind_watchdog.start(self.BLIND_MAX_MS)
        self.blind_label.setText(self._BLIND_TEXT.get(state, "獲得ボタンを準備しています…"))
        self.blind_progress.setVisible(state not in ("notfound", "login_failed"))
        self.blind.setGeometry(self.view.geometry())
        self.blind.show()
        self.blind.raise_()

    BLIND_MAX_MS = 60000

    def _on_blind_too_long(self):
        """進まないまま目隠しが続いたら、止めて「ログインする」などの操作を出す（ページ全体は勝手に見せない）"""
        if self.blind.isVisible() and self.state in ("loading", "logging_in"):
            tried = self._login_tried and self._login_info
            self._cancel_login()
            self._poll.stop()
            self.view.stop()
            self._set_state("login_failed" if tried else "notfound")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.blind.setGeometry(self.view.geometry())

    def _set_state(self, state: str):
        if state != self.state:
            self.state = state
            self._update_blind(state)
            self.state_changed.emit(state)

    def load_offer(self, offer: Offer):
        self._login_tried = False
        self._login_info = None
        self.notfound_reason = ""
        self._load(offer)

    def _on_external_opened(self, _url):
        self._on_clicked()
        if not self._login_phase and not self.full_page:
            self._return_timer.start(1500)

    def _on_clicked(self, *_):
        """ユーザーがボタンを押して先へ進んだ（以降のページでは自動ログインしない）"""
        if not self._login_phase:
            self._clicked = True

    def _load(self, offer: Offer):
        self._return_timer.stop()
        self._clicked = False
        self.current_offer = offer
        self.current_selector = offer.selector
        self.full_page = False
        self._cancel_login()
        # 前の案件のURLが残っていても影響しないよう、新しい案件URLから直接決める
        self.page.initial_domain = registrable_domain(QUrl(offer.url).host())
        self._set_state("loading")
        self.view.load(QUrl(offer.url))

    def unload(self):
        """案件ページを閉じる（QR画像の代替表示に切り替えるとき）"""
        self._return_timer.stop()
        self._cancel_login()
        self._poll.stop()
        self.current_offer = None
        self.full_page = False
        self.view.stop()
        self.view.setUrl(QUrl("about:blank"))
        self._set_state("loading")

    def show_full_page(self):
        """ポイントサイトにログインするため、切り抜きをやめてページ全体を見せる"""
        self._cancel_login()
        self.full_page = True
        self._poll.stop()
        self.page.runJavaScript(UNMASK_JS)
        self._set_state("fullpage")

    def reload_offer(self):
        if self.current_offer is not None:
            self._load(self.current_offer)  # 自動ログインは繰り返さない

    def _on_load_started(self):
        if self._login_phase:
            self._set_state("logging_in")
        else:
            self._set_state("fullpage" if self.full_page else "loading")

    def _on_load_finished(self, ok):
        if self._login_phase == "fill":
            self._login_waited = 0
            self._try_fill()
            return
        if self._login_phase == "captcha":
            # ロボット確認の後に画面が移った。ログイン画面ならまだ入力・送信していないので続きを行う。
            # 入力欄が無ければ（サイトが自分で送信した）送信後として扱う
            self._captcha_timer.stop()
            self._login_phase = "fill"
            self._post_captcha = True
            self._login_waited = 0
            self._set_state("logging_in")
            self._try_fill()
            return
        if self._login_phase in ("submitted", "otp"):
            # 送信後（またはロボット確認の後にサイトが自分で送信した）の画面に移った
            self._captcha_timer.stop()
            self._otp_timer.stop()
            self._login_phase = "submitted"
            # 確認コードの入力を求められていないか少し見てから、案件ページに戻る
            self._login_timer.stop()
            self._after_submit_check(0)
            return
        if self.full_page or not self.current_selector:
            return
        if ok:
            self._found_polls = 0
            o = self.current_offer
            cfg = {"selector": self.current_selector, "waitMs": self.wait_ms,
                   "loggedOutSel": o.logged_out_selector if o else "",
                   "mode": o.mode if o else "redirect", "qrSel": o.qr_selector if o else ""}
            js = MASK_JS_TEMPLATE % json.dumps(cfg)
            self.page.runJavaScript(js)
            self._poll.start()
        else:
            self._not_found()

    def _check_state(self):
        if not shiboken6.isValid(self.page):  # 画面を閉じた後
            self._poll.stop()
            return

        def got(state):
            if self.full_page or self._login_phase:
                return
            if state == "captcha":
                self._set_state("captcha")  # 確認が済むとページが切り替わる。見張りは続ける
            elif state == "qr":
                self._poll.stop()
                self._set_state("qr")
            elif state == "found":
                o = self.current_offer
                keep = o is not None and (
                    o.mode == "qr"  # QRコード型はボタンが押されてQRが出るまで見張り続ける
                    or (o.logged_out_selector and self._found_polls < 25))  # 後から出る「未ログインの目印」を待つ
                self._found_polls += 1
                if not keep:
                    self._poll.stop()
                self._set_state("found")
            elif state == "notfound":
                self._poll.stop()
                self._not_found()
        self.page.runJavaScript("window.__cutoutState || ''", 0, got)

    # ---------- 自動ログイン ----------
    def _not_found(self):
        # 自動ログインは、案件ページを開いてボタンを押す前にボタンが無いときだけ行う。
        # 未ログインだと案件ページからトップ等へ転送されるサイトもあるので、URL の一致までは求めない。
        # （ボタンを押した後の途中のページでは行わない）
        if (not self._login_tried and self.login_provider and self.current_offer is not None
                and not self._clicked):
            self._login_tried = True
            self._login_info = None
            info = self.login_provider(self.current_offer)
            if isinstance(info, dict):
                self._start_login(info)
                return
            self.notfound_reason = info or ""  # 自動ログインできない理由（設定不足など）
            self._set_state("notfound")
            return
        self._set_state("login_failed" if self._login_tried and self._login_info else "notfound")

    def _start_login(self, info: dict):
        self._login_info = info
        self._post_captcha = False
        self._skip_captcha = False
        self._opener_clicked = False
        self._login_phase = "fill"
        self._set_state("logging_in")
        if not info.get("login_url"):
            # ポップアップ型: 今のページのまま、ログインボタンを押して入力欄を出す
            self.page.runJavaScript(UNMASK_JS)
            self._login_waited = 0
            self._try_fill()
            return
        login_url = QUrl(info["login_url"])
        self.page.extra_domains = {registrable_domain(login_url.host())}
        self.view.load(login_url)

    def _try_fill(self):
        if self._login_phase != "fill":
            return
        i = self._login_info
        js = LOGIN_FILL_JS_TEMPLATE % tuple(json.dumps(v) for v in (
            i.get("username_selector", ""), i.get("password_selector", ""), i.get("submit_selector", ""),
            i["login_id"], i["password"], self._skip_captcha,
            i.get("login_open_selector", ""), not self._opener_clicked))

        def done(result):
            if self._login_phase != "fill":
                return
            if result == "opened":
                self._opener_clicked = True  # ログインのポップアップが出るのを待つ
                self._login_waited = 0
                QTimer.singleShot(800, self._try_fill)
            elif result == "captcha":
                self._start_captcha()
            elif result == "nofield" and self._post_captcha and self._login_waited >= 3000:
                self._login_phase = "submitted"  # ロボット確認の後にサイトが自分で送信した
                self._after_submit_check(0)
            elif result == "submitted":
                self._login_phase = "submitted"
                self._login_timer.start(self.LOGIN_SUBMIT_WAIT_MS)
                QTimer.singleShot(1500, self._check_login_form_gone)
            elif self._login_waited < self.LOGIN_FIELD_WAIT_MS:
                self._login_waited += 500
                QTimer.singleShot(500, self._try_fill)
            else:
                self._finish_login()  # 入力欄が見つからない
        self.page.runJavaScript(js, 0, done)

    def _check_login_form_gone(self):
        """ポップアップ型など画面が移らないログイン: パスワード欄が消えたらログインできたとみなして戻る"""
        if self._login_phase != "submitted" or not shiboken6.isValid(self.page):
            return
        js = """(function(){ const p = document.querySelector('input[type=password]');
                 return !!(p && (p.offsetParent !== null || p.getClientRects().length > 0)); })()"""

        def got(still_there):
            if self._login_phase != "submitted":
                return
            if still_there:
                QTimer.singleShot(1000, self._check_login_form_gone)
            else:
                self._after_submit_check(0)
        self.page.runJavaScript(js, 0, got)

    # ---------- 確認コード（ワンタイムパスワード） ----------
    OTP_WAIT_MS = 300000  # ユーザーがメール等の確認コードを入れるのを待つ時間

    def _after_submit_check(self, tries: int):
        """送信後の画面で確認コードの入力欄が出ていれば、そこだけ見せてユーザーに入れてもらう"""
        if self._login_phase != "submitted" or not shiboken6.isValid(self.page):
            return

        def got(has_otp):
            if self._login_phase != "submitted":
                return
            if has_otp:
                self._start_otp()
            elif tries < 6:
                QTimer.singleShot(500, lambda: self._after_submit_check(tries + 1))
            else:
                self._finish_login()
        self.page.runJavaScript(OTP_CHECK_JS, 0, got)

    def _start_otp(self):
        self._login_timer.stop()
        self._login_phase = "otp"
        self._otp_waited = 0
        self.page.runJavaScript(OTP_SHOW_JS)
        self._set_state("otp")
        self._otp_timer.start()

    def _check_otp(self):
        if self._login_phase != "otp" or not shiboken6.isValid(self.page):
            self._otp_timer.stop()
            return
        self._otp_waited += self._otp_timer.interval()
        if self._otp_waited > self.OTP_WAIT_MS:
            self._otp_timer.stop()
            self._finish_login()
            return

        def got(has_otp):
            if self._login_phase != "otp":
                return
            if has_otp:
                self.page.runJavaScript(OTP_SHOW_JS)  # 画面が描き直されても入力欄だけを見せ続ける
            else:
                # 入力欄が消えた（コードを送信した）。次の画面を確かめてから案件ページに戻る
                self._otp_timer.stop()
                self._login_phase = "submitted"
                self._set_state("logging_in")
                QTimer.singleShot(1500, lambda: self._after_submit_check(0))
        self.page.runJavaScript(OTP_CHECK_JS, 0, got)

    # ---------- ロボット確認 ----------
    CAPTCHA_WAIT_MS = 180000  # ユーザーがロボット確認をするのを待つ時間

    def _start_captcha(self):
        """ID・パスワードを入れた状態で、ロボット確認の部品だけを見せてユーザーに確認してもらう"""
        self._login_phase = "captcha"
        self._captcha_waited = 0
        self.page.runJavaScript(captcha_show_js(False))
        self._set_state("captcha")
        self._captcha_timer.start()

    def _check_captcha(self):
        if self._login_phase != "captcha" or not shiboken6.isValid(self.page):
            self._captcha_timer.stop()
            return
        self._captcha_waited += self._captcha_timer.interval()
        if self._captcha_waited > self.CAPTCHA_WAIT_MS:
            self._captcha_timer.stop()
            self._finish_login()
            return

        def got(result):
            if result != "ready" and self._login_phase == "captcha":
                # 部品が描き直されても切り抜きを保つ（ページ全体は見せない）
                self.page.runJavaScript(captcha_show_js(False))
            if result == "ready" and self._login_phase == "captcha":
                self._captcha_timer.stop()
                self._skip_captcha = True  # 確認済みなので送信する
                self._login_phase = "fill"
                self._set_state("logging_in")
                self._login_waited = 0
                self._try_fill()
        self.page.runJavaScript(CAPTCHA_CHECK_JS, 0, got)

    def _finish_login(self):
        if not self._login_phase:
            return
        self._captcha_timer.stop()
        self._otp_timer.stop()
        self._login_phase = ""
        self._login_timer.stop()
        self.page.extra_domains = set()
        if self.current_offer is not None:
            offer = self.current_offer
            self.current_selector = offer.selector
            self.page.initial_domain = registrable_domain(QUrl(offer.url).host())
            self._set_state("loading")
            self.view.load(QUrl(offer.url))

    def _cancel_login(self):
        self._captcha_timer.stop()
        self._otp_timer.stop()
        self._login_phase = ""
        self._login_timer.stop()
        self.page.extra_domains = set()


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
        # 「QtWebEngine」と名乗ると Cloudflare などのロボット確認が通らず繰り返すことがあるので、通常の Chrome として名乗る
        profile.setHttpUserAgent(re.sub(r"\s*QtWebEngine/\S+", "", profile.httpUserAgent()))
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
        # 代替表示: 管理者が登録したQR画像をそのまま見せる（このときはページを読み込まない）
        self.qr_image_label = QLabel(alignment=Qt.AlignCenter)
        self.qr_image_label.setStyleSheet("background: white;")
        self.qr_image_label.hide()
        lay.addWidget(self.qr_image_label, 1)
        self._qr_pixmap: QPixmap | None = None
        self._on_state("loading")

    _MESSAGES = {
        "loading": ("color: #666;", "獲得ボタンを探しています…（見つからないときは最大15秒で未ログインと判断します）", ""),
        "found": ("color: #666;",
                  "下のボタンを押すと、いつものブラウザ（Chrome や Edge など）で広告主のページが開きます。", ""),
        "notfound": ("color: #a04000; background: #fff4e5; padding: 6px; border-radius: 4px;",
                     "獲得ボタンが見つかりませんでした。ログインしていない可能性があります"
                     "（ログインしていても出ない場合は、案件の設定を管理者に確認してください）。",
                     "ログインする"),
        "captcha": ("color: #1f4e79; background: #e8f1fb; padding: 6px; border-radius: 4px;",
                    "ロボットではないことの確認をしてください。確認が終わると自動で続きます。", ""),
        "qr": ("color: #1f6e3a; background: #e9f7ee; padding: 6px; border-radius: 4px;",
               "スマホのカメラで下のQRコードを読み取ってください。アプリのダウンロードと条件の達成後にポイントが付きます。",
               "最初に戻る"),
        "logging_in": ("color: #1f4e79; background: #e8f1fb; padding: 6px; border-radius: 4px;",
                       "自動でログインしています…", ""),
        "otp": ("color: #1f4e79; background: #e8f1fb; padding: 6px; border-radius: 4px;",
                "メールなどに届いた確認コードを下の欄に入力して送信してください。送信すると自動で続きます。", ""),
        "login_failed": ("color: #a04000; background: #fff4e5; padding: 6px; border-radius: 4px;",
                         "自動ログインできませんでした（ID・パスワードの誤りや画像認証の可能性があります）。"
                         "手動でログインするか、管理者にログイン情報の確認を依頼してください。",
                         "ログインする"),
        "fullpage": ("color: #1f4e79; background: #e8f1fb; padding: 6px; border-radius: 4px;",
                     "ページ全体を表示しています。ログインしたら「案件ページに戻る」を押してください。",
                     "案件ページに戻る"),
    }

    def _on_state(self, state: str):
        if self.qr_image_label.isVisible() or self._qr_pixmap is not None:
            return  # QR画像を表示中はページの状態を出さない
        style, text, button = self._MESSAGES.get(state, self._MESSAGES["loading"])
        offer = self.web.current_offer
        if state == "found" and offer is not None and offer.mode == "qr":
            text = "下のボタンを押すとQRコードが表示されます。スマホで読み取ってください。"
        if state == "notfound" and self.web.notfound_reason:
            text = "獲得ボタンが見つからないため、未ログインと判断しました。" + self.web.notfound_reason
        self.status_label.setStyleSheet(style)
        self.status_label.setText(text)
        self.status_button.setText(button)
        self.status_button.setVisible(bool(button))

    def _on_status_button(self):
        if self.web.state in ("fullpage", "qr"):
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
        pix = pixmap_from_data_url(offer.qr_image) if offer.qr_image_enabled else None
        if pix is not None:
            self.web.unload()
            self.web.hide()
            self._qr_pixmap = pix
            self.qr_image_label.show()
            self._fit_qr_image()
            self.status_label.setStyleSheet(self._MESSAGES["qr"][0])
            self.status_label.setText(self._MESSAGES["qr"][1])
            self.status_button.hide()
            return
        self._qr_pixmap = None
        self.qr_image_label.hide()
        self.web.show()
        self.web.load_offer(offer)

    def _fit_qr_image(self):
        if self._qr_pixmap is None:
            return
        side = max(64, min(self.qr_image_label.width(), self.qr_image_label.height(), 420) - 16)
        pix = self._qr_pixmap
        if pix.width() > side or pix.height() > side or pix.width() < 200:
            # 小さすぎる画像は読み取りやすいようドットのまま拡大する
            mode = Qt.FastTransformation if pix.width() < 200 else Qt.SmoothTransformation
            pix = pix.scaled(side, side, Qt.KeepAspectRatio, mode)
        self.qr_image_label.setPixmap(pix)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_qr_image()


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
        header = self.header(f"{client.user.display_name} さん")
        self.balance_label = QLabel()
        header.layout().insertWidget(1, self.balance_label)
        self._show_balance()
        root.addWidget(header)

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
        self.detail.web.login_provider = self._login_info
        self.detail.web.blind_enabled = client.user.blind_enabled
        self.detail.web._update_blind(self.detail.web.state)
        self.stack.addWidget(self.detail)

        splitter.addWidget(sidebar)
        splitter.addWidget(self.stack)
        splitter.setSizes([280, 920])
        root.addWidget(splitter, 1)
        self.setCentralWidget(central)
        self.refresh()

    def _show_balance(self):
        self.balance_label.setText(f"　確定済残高: {self.client.user.confirmed_balance:,}")

    def refresh(self):
        try:
            busy_call(self, self.client.me)  # 管理者が変えた残高を反映する
            self._show_balance()
        except ApiError:
            pass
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

    def _login_info(self, offer: Offer) -> dict | str:
        """管理者が登録したポイントサイトのログイン情報をサーバーから受け取る（保存はしない）。
        使えないときは理由の文字列を返す"""
        if offer.id is None:
            return ""
        try:
            return busy_call(None, self.client.offer_login, offer.id)
        except ApiError as e:
            return str(e)


# ==========================================
# 管理者画面
# ==========================================
class OfferDialog(QDialog):
    def __init__(self, offer: Offer | None = None, parent=None, sites: list[Site] | None = None):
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
        self.site_combo = QComboBox()
        self.site_combo.addItem("（なし）", None)
        for site in sites or []:
            self.site_combo.addItem(site.name, site.id)
            if offer and offer.site_id == site.id:
                self.site_combo.setCurrentIndex(self.site_combo.count() - 1)
        form.addRow("ポイントサイト（自動ログイン）:", self.site_combo)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("ブラウザで開く（ボタンを押すと標準ブラウザへ）", "redirect")
        self.mode_combo.addItem("QRコード（ボタンを押すと出るQRをスマホで読む。例: Freecash）", "qr")
        if offer and offer.mode == "qr":
            self.mode_combo.setCurrentIndex(1)
        self.qr_edit = QLineEdit(offer.qr_selector if offer else "")
        self.qr_edit.setPlaceholderText("空欄なら、ボタンを押した後に出た四角い画像を自動で探します")
        self.mode_combo.currentIndexChanged.connect(
            lambda _: self.qr_edit.setEnabled(self.mode_combo.currentData() == "qr"))
        self.qr_edit.setEnabled(self.mode_combo.currentData() == "qr")
        form.addRow("案件の種類:", self.mode_combo)
        self.status_combo = QComboBox()
        for key, label in OFFER_STATUS.items():
            self.status_combo.addItem(label, key)
            if offer and offer.status == key:
                self.status_combo.setCurrentIndex(self.status_combo.count() - 1)
        form.addRow("状態:", self.status_combo)
        form.addRow("QRコードのセレクタ:", self.qr_edit)
        # 代替: 登録したQR画像をそのまま表示（サイトを読み込まない）
        self._qr_image = offer.qr_image if offer else ""
        img_row = QHBoxLayout()
        self.qr_preview = QLabel()
        self.qr_preview.setFixedSize(96, 96)
        self.qr_preview.setAlignment(Qt.AlignCenter)
        self.qr_preview.setStyleSheet("border: 1px solid #ccc; color: #888;")
        choose_btn = QPushButton("画像を選ぶ…")
        choose_btn.clicked.connect(self._choose_qr_image)
        clear_btn = QPushButton("画像を外す")
        clear_btn.clicked.connect(lambda: self._set_qr_image(""))
        img_row.addWidget(self.qr_preview)
        img_row.addWidget(choose_btn)
        img_row.addWidget(clear_btn)
        img_row.addStretch(1)
        form.addRow("QR画像（代替）:", img_row)
        self.qr_image_check = QCheckBox("登録したQR画像をそのまま表示する（案件ページは読み込まない）")
        self.qr_image_check.setChecked(bool(offer and offer.qr_image_enabled))
        form.addRow("", self.qr_image_check)
        self._set_qr_image(self._qr_image)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _set_qr_image(self, data_url: str):
        self._qr_image = data_url
        pix = pixmap_from_data_url(data_url)
        if pix is None:
            self.qr_preview.setPixmap(QPixmap())
            self.qr_preview.setText("なし")
        else:
            self.qr_preview.setPixmap(pix.scaled(94, 94, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.qr_image_check.setEnabled(pix is not None)
        if pix is None:
            self.qr_image_check.setChecked(False)

    def _choose_qr_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "QR画像を選ぶ", "", "画像 (*.png *.jpg *.jpeg *.gif *.webp)")
        if not path:
            return
        try:
            data_url = image_file_to_data_url(path)
        except ValueError as e:
            QMessageBox.warning(self, "画像を使えません", str(e))
            return
        self._set_qr_image(data_url)
        self.qr_image_check.setChecked(True)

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
            site_id=self.site_combo.currentData(),
            mode=self.mode_combo.currentData(),
            qr_selector=self.qr_edit.text().strip() if self.mode_combo.currentData() == "qr" else "",
            qr_image=self._qr_image,
            qr_image_enabled=self.qr_image_check.isChecked() and bool(self._qr_image),
            status=self.status_combo.currentData(),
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
        self.blind_check = QCheckBox("目隠しを使う（読み込み中・ログイン中の画面を隠す）")
        self.blind_check.setChecked(user.blind_enabled if user else True)
        form.addRow("ユーザー名:", self.username_edit)
        form.addRow("表示名:", self.display_edit)
        form.addRow("権限:", self.role_combo)
        form.addRow("パスワード:", self.password_edit)
        form.addRow("", self.blind_check)
        self.balance_spin = QSpinBox()
        self.balance_spin.setRange(0, 2_000_000_000)
        self.balance_spin.setGroupSeparatorShown(True)
        self.balance_spin.setValue(user.confirmed_balance if user else 0)
        form.addRow("確定済残高:", self.balance_spin)
        if user:
            form.addRow("", self.active_check)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class SiteDialog(QDialog):
    """ポイントサイトのログイン画面の設定"""

    def __init__(self, site: Site | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ポイントサイトの編集" if site else "ポイントサイトの追加")
        self.setMinimumWidth(560)
        self._id = site.id if site else None
        form = QFormLayout(self)
        self.name_edit = QLineEdit(site.name if site else "")
        self.name_edit.setPlaceholderText("例: モッピー")
        self.login_url_edit = QLineEdit(site.login_url if site else "")
        self.login_url_edit.setPlaceholderText("ログイン画面のURL（ポップアップでURLが変わらないサイトは空欄）")
        auto = "空欄なら自動で探します"
        self.user_sel_edit = QLineEdit(site.username_selector if site else "")
        self.user_sel_edit.setPlaceholderText(auto)
        self.pass_sel_edit = QLineEdit(site.password_selector if site else "")
        self.pass_sel_edit.setPlaceholderText(auto)
        self.submit_sel_edit = QLineEdit(site.submit_selector if site else "")
        self.submit_sel_edit.setPlaceholderText(auto)
        self.open_sel_edit = QLineEdit(site.login_open_selector if site else "")
        self.open_sel_edit.setPlaceholderText("ログインがポップアップで開くサイト用。空欄なら「ログイン」の文字のボタンを探します")
        self.logged_out_edit = QLineEdit(site.logged_out_selector if site else "")
        self.logged_out_edit.setPlaceholderText("例: a[href*='login']（空欄なら獲得ボタンが15秒出ないときに判断）")
        form.addRow("サイト名 *:", self.name_edit)
        form.addRow("ログイン画面のURL:", self.login_url_edit)
        form.addRow("ID欄のセレクタ:", self.user_sel_edit)
        form.addRow("パスワード欄のセレクタ:", self.pass_sel_edit)
        form.addRow("ログインを開くボタンのセレクタ:", self.open_sel_edit)
        form.addRow("ログインボタンのセレクタ:", self.submit_sel_edit)
        form.addRow("未ログインの目印のセレクタ:", self.logged_out_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _check(self):
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "入力不足", "* の項目は必ず入力してください。")
            return
        self.accept()

    def get_data(self) -> Site:
        return Site(id=self._id, name=self.name_edit.text().strip(),
                    login_url=self.login_url_edit.text().strip(),
                    username_selector=self.user_sel_edit.text().strip(),
                    password_selector=self.pass_sel_edit.text().strip(),
                    submit_selector=self.submit_sel_edit.text().strip(),
                    logged_out_selector=self.logged_out_edit.text().strip(),
                    login_open_selector=self.open_sel_edit.text().strip())


class CredentialDialog(QDialog):
    """ポイントサイトのログインID・パスワードを入れる"""

    def __init__(self, title: str, login_id: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        form = QFormLayout(self)
        self.login_edit = QLineEdit(login_id)
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        form.addRow("ログインID（メールアドレスなど）:", self.login_edit)
        form.addRow("パスワード:", self.password_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _check(self):
        if not (self.login_edit.text().strip() and self.password_edit.text()):
            QMessageBox.warning(self, "入力不足", "ログインIDとパスワードを入力してください。")
            return
        self.accept()


class CredentialsDialog(QDialog):
    """1つのポイントサイトについて、ユーザーごと（または全員共通）のログイン情報を管理する"""

    def __init__(self, window: "AdminWindow", site: Site):
        super().__init__(window)
        self.window_ = window
        self.site = site
        self.setWindowTitle(f"ログイン情報: {site.name}")
        self.resize(560, 420)
        lay = QVBoxLayout(self)
        note = QLabel("ユーザー別の登録が無い人は「全員共通」を使います。パスワードはサーバーで暗号化して保存され、"
                      "この画面には表示されません。")
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addLayout(window._buttons(("登録・変更", self.set_selected), ("削除", self.delete_selected)))
        self.table = _table(["対象", "ログインID"])
        self.table.doubleClicked.connect(self.set_selected)
        lay.addWidget(self.table)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        lay.addWidget(close)
        self.rows: list[tuple[int, str]] = [(0, "全員共通")] + [
            (u.id, f"{u.display_name}（{u.username}）") for u in window.users if not u.is_admin]
        self.reload()

    def reload(self):
        creds = self.window_.api(self.window_.client.list_credentials, self.site.id)
        if creds is None:
            return
        self.creds = creds
        self.table.setRowCount(len(self.rows))
        for r, (uid, label) in enumerate(self.rows):
            self.table.setItem(r, 0, QTableWidgetItem(label))
            self.table.setItem(r, 1, QTableWidgetItem(creds.get(uid, "（未登録）")))

    def _row(self):
        r = self.table.currentRow()
        return self.rows[r] if 0 <= r < len(self.rows) else None

    def set_selected(self, *_):
        row = self._row()
        if row is None:
            return
        dlg = CredentialDialog(f"{self.site.name}: {row[1]}", self.creds.get(row[0], ""), self)
        if dlg.exec() == QDialog.Accepted and self.window_.api(
                self.window_.client.set_credential, self.site.id, row[0],
                dlg.login_edit.text().strip(), dlg.password_edit.text()):
            self.reload()

    def delete_selected(self):
        row = self._row()
        if row is None or row[0] not in self.creds:
            return
        if self.window_.api(self.window_.client.delete_credential, self.site.id, row[0]):
            self.reload()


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
        self.sites: list[Site] = []

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.header(f"管理者: {client.user.display_name}"))
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_offers_tab(), "案件")
        self.tabs.addTab(self._build_users_tab(), "ユーザー")
        self.tabs.addTab(self._build_assign_tab(), "割り振り")
        self.tabs.addTab(self._build_sites_tab(), "ポイントサイト")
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
        self.offer_table = _table(["ID", "案件名", "報酬", "種類", "状態", "URL"])
        self.offer_table.doubleClicked.connect(self.edit_offer)
        lay.addWidget(self.offer_table)
        return w

    def _build_users_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addLayout(self._buttons(("＋ ユーザーを追加", self.add_user), ("編集", self.edit_user)))
        self.user_table = _table(["ID", "ユーザー名", "表示名", "権限", "状態", "目隠し", "確定済残高"])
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
        self.auto_assign_btn = QPushButton("自動割り振り（未割り振りの案件を均等に）")
        self.auto_assign_btn.setToolTip(
            "誰にも割り振っていない「未着手」の案件を、一般ユーザーに均等に割り振ります。\n"
            "進行中・完了の案件と、ユーザー名「test」は対象外です。")
        self.auto_assign_btn.clicked.connect(self.auto_assign)
        left.addWidget(self.auto_assign_btn)
        lay.addLayout(left, 1)
        lay.addLayout(right, 2)
        return w

    def _build_sites_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        note = QLabel("ポイントサイトのログイン画面と、ユーザーごとのログイン情報を登録します。"
                      "案件の編集画面でポイントサイトを選ぶと、ユーザーが未ログインのときに自動でログインします。")
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addLayout(self._buttons(
            ("＋ ポイントサイトを追加", self.add_site), ("編集", self.edit_site), ("削除", self.delete_site),
            ("ログイン情報", self.edit_credentials)))
        self.site_table = _table(["ID", "サイト名", "ログイン画面のURL", "全員共通のログイン"])
        self.site_table.doubleClicked.connect(self.edit_site)
        lay.addWidget(self.site_table)
        return w

    # ---------- 一覧の更新 ----------
    def reload(self):
        offers = self.api(self.client.list_offers)
        users = self.api(self.client.list_users)
        sites = self.api(self.client.list_sites)
        if offers is None or users is None or sites is None:
            return
        self.offers, self.users, self.sites = offers, users, sites

        self.site_table.setRowCount(len(sites))
        for r, site in enumerate(sites):
            for c, v in enumerate([str(site.id), site.name, site.login_url or "（ポップアップ）",
                                   "登録済み" if site.has_shared_login else ""]):
                self.site_table.setItem(r, c, QTableWidgetItem(v))

        self.offer_table.setRowCount(len(offers))
        for r, o in enumerate(offers):
            for c, v in enumerate([str(o.id), o.name, o.reward, ("QR画像（代替）" if o.qr_image_enabled else "QRコード" if o.mode == "qr" else "ブラウザ"),
                                   OFFER_STATUS.get(o.status, o.status), o.url]):
                self.offer_table.setItem(r, c, QTableWidgetItem(v))

        self.user_table.setRowCount(len(users))
        for r, u in enumerate(users):
            vals = [str(u.id), u.username, u.display_name,
                    "管理者" if u.is_admin else "一般", "有効" if u.active else "無効",
                    "オン" if u.blind_enabled else "オフ", f"{u.confirmed_balance:,}"]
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
        dlg = OfferDialog(parent=self, sites=self.sites)
        if dlg.exec() == QDialog.Accepted and self.api(self.client.create_offer, dlg.get_data()):
            self.reload()

    def edit_offer(self, *_):
        offer = self._selected(self.offer_table, self.offers)
        if offer is None:
            return
        dlg = OfferDialog(offer, self, self.sites)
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

    # ---------- ポイントサイト ----------
    def add_site(self):
        dlg = SiteDialog(parent=self)
        if dlg.exec() == QDialog.Accepted and self.api(self.client.create_site, dlg.get_data()):
            self.reload()

    def edit_site(self, *_):
        site = self._selected(self.site_table, self.sites)
        if site is None:
            return
        dlg = SiteDialog(site, self)
        if dlg.exec() == QDialog.Accepted and self.api(self.client.update_site, dlg.get_data()):
            self.reload()

    def delete_site(self):
        site = self._selected(self.site_table, self.sites)
        if site is None:
            return
        if QMessageBox.question(self, "削除の確認",
                                f"「{site.name}」と登録済みのログイン情報を削除しますか？") != QMessageBox.Yes:
            return
        if self.api(self.client.delete_site, site.id):
            self.reload()

    def edit_credentials(self):
        site = self._selected(self.site_table, self.sites)
        if site is not None:
            CredentialsDialog(self, site).exec()
            self.reload()

    # ---------- ユーザー ----------
    def add_user(self):
        dlg = UserDialog(parent=self)
        if dlg.exec() != QDialog.Accepted:
            return
        user = self.api(self.client.create_user, dlg.username_edit.text().strip(),
                        dlg.password_edit.text(), dlg.display_edit.text().strip(),
                        dlg.role_combo.currentData())
        extra = {}
        if not dlg.blind_check.isChecked():
            extra["blind_enabled"] = False
        if dlg.balance_spin.value():
            extra["confirmed_balance"] = dlg.balance_spin.value()
        if user and extra:
            user = self.api(self.client.update_user, user.id, **extra)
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
                   "active": dlg.active_check.isChecked(),
                   "blind_enabled": dlg.blind_check.isChecked(),
                   "confirmed_balance": dlg.balance_spin.value()}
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

    def auto_assign(self):
        if QMessageBox.question(
                self, "自動割り振り",
                "誰にも割り振っていない「未着手」の案件を、一般ユーザーに均等に割り振ります。\n"
                "（進行中・完了の案件と、ユーザー名「test」は対象外）\n\n実行しますか？") != QMessageBox.Yes:
            return
        result = self.api(self.client.auto_assign)
        if result is None:
            return
        assigned = result.get("assigned", [])
        if not assigned:
            QMessageBox.information(self, "自動割り振り",
                                    result.get("message") or "割り振る案件はありませんでした（未割り振りの未着手案件なし）。")
            return
        names = {u.id: u.display_name for u in self.users}
        offers = {o.id: o.name for o in self.offers}
        per_user: dict[int, list[str]] = {}
        for a in assigned:
            per_user.setdefault(a["user_id"], []).append(offers.get(a["offer_id"], str(a["offer_id"])))
        lines = [f"{names.get(uid, uid)} さん: {len(v)} 件（{'、'.join(v)}）" for uid, v in per_user.items()]
        self.reload()
        QMessageBox.information(self, "自動割り振り", f"{len(assigned)} 件を割り振りました。\n\n" + "\n".join(lines))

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
def self_test(url: str = "") -> int:
    """配布用 exe が正しく作れたかの確認（GitHub のビルドで使う）。

    WebView で JavaScript が動くこと、url があれば HTTPS で接続できることを確かめ、成功なら 0 を返す。
    """
    app = QApplication(sys.argv)
    if url:
        import httpx
        try:
            httpx.get(url, timeout=120).raise_for_status()
        except httpx.HTTPError as e:
            print("HTTPS接続に失敗:", e, file=sys.stderr)
            return 2
    view = QWebEngineView()
    page = QWebEnginePage(QWebEngineProfile(view), view)  # 一時プロファイル（Cookie を残さない）
    view.setPage(page)
    result = {"code": 1}

    def loaded(ok):
        def js(v):
            result["code"] = 0 if ok and v == 2 else 1
            app.quit()
        page.runJavaScript("1 + 1", 0, js)

    view.loadFinished.connect(loaded)
    view.setHtml("<p>self test</p>")
    view.show()
    QTimer.singleShot(60000, app.quit)
    app.exec()
    shiboken6.delete(view)
    return result["code"]


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--self-test":
        return self_test(sys.argv[2] if len(sys.argv) >= 3 else "")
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
