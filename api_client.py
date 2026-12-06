"""アプリから共有サーバーを呼び出す部分。

画面側はこのクラスだけを使い、サーバーの URL の形などは知らなくてよいようにしています。
管理者だけの操作はサーバー側でも確認されるので、一般ユーザーがここを書き換えても使えません。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields

import httpx

TIMEOUT = 90.0  # Render の無料枠はサーバーが休止中だと起動に1分ほどかかる


@dataclass
class Offer:
    name: str
    url: str
    selector: str
    reward: str = ""
    description: str = ""
    conditions: str = ""
    site_id: int | None = None  # どのポイントサイトの案件か（自動ログインに使う）
    mode: str = "redirect"  # "redirect"（標準ブラウザで開く） / "qr"（押すと出るQRコードをスマホで読む）
    qr_selector: str = ""  # QRコード型で、QRコードの要素のセレクタ（空なら自動で探す）
    qr_image: str = ""  # 代替表示用に管理者が登録したQR画像（data URL）
    qr_image_enabled: bool = False  # オンならページを読み込まず qr_image をそのまま見せる
    status: str = "todo"  # "todo"（未着手） / "in_progress"（進行中） / "done"（完了）
    logged_out_selector: str = ""  # サイトの「未ログインの目印」（サーバーが付ける。保存はしない）
    id: int | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "Offer":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})

    def to_payload(self) -> dict:
        d = asdict(self)
        d.pop("id")
        d.pop("logged_out_selector")
        return d


@dataclass
class Site:
    """ポイントサイトのログイン画面の設定"""
    name: str
    login_url: str
    username_selector: str = ""  # 空なら自動で探す
    password_selector: str = ""
    submit_selector: str = ""
    logged_out_selector: str = ""  # 未ログインのときだけある要素（空なら獲得ボタンが出ないことで判断）
    login_open_selector: str = ""  # ポップアップ型のログインを開くボタン（login_url が空のとき。空なら文字で探す）
    has_shared_login: bool = False
    id: int | None = None

    def to_payload(self) -> dict:
        d = asdict(self)
        d.pop("id")
        d.pop("has_shared_login")
        return d


@dataclass
class User:
    id: int
    username: str
    display_name: str
    role: str
    active: bool = True
    blind_enabled: bool = True  # 読み込み中などにボタン部分を目隠しで覆うか（管理者がユーザーごとに設定）
    confirmed_balance: int = 0  # 確定済残高（管理者が設定）

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


class ApiError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class ApiClient:
    def __init__(self, base_url: str, transport: httpx.BaseTransport | None = None):
        self.base_url = base_url.strip().rstrip("/")
        self.token: str | None = None
        self.user: User | None = None
        self._http = httpx.Client(base_url=self.base_url, timeout=TIMEOUT, transport=transport)

    # ---------- 共通 ----------
    def _request(self, method: str, path: str, json=None):
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            r = self._http.request(method, path, json=json, headers=headers)
        except httpx.TimeoutException:
            raise ApiError("サーバーの応答がありません。少し待ってからもう一度お試しください。")
        except httpx.HTTPError:
            raise ApiError("サーバーに接続できません。サーバーURLとインターネット接続を確認してください。")
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = None
            if not isinstance(detail, str):
                detail = "入力内容を確認してください。" if r.status_code == 422 else f"エラーが発生しました（{r.status_code}）"
            raise ApiError(detail, r.status_code)
        return r.json()

    def close(self):
        self._http.close()

    # ---------- ログイン ----------
    def login(self, username: str, password: str) -> User:
        data = self._request("POST", "/api/login", {"username": username, "password": password})
        self.token = data["token"]
        self.user = User(**data["user"])
        return self.user

    def logout(self):
        if self.token:
            try:
                self._request("POST", "/api/logout")
            except ApiError:
                pass
        self.token = None
        self.user = None

    # ---------- 一般ユーザー ----------
    def my_offers(self) -> list[Offer]:
        return [Offer.from_dict(d) for d in self._request("GET", "/api/my/offers")]

    # ---------- 管理者 ----------
    def list_offers(self) -> list[Offer]:
        return [Offer.from_dict(d) for d in self._request("GET", "/api/admin/offers")]

    def create_offer(self, offer: Offer) -> Offer:
        return Offer.from_dict(self._request("POST", "/api/admin/offers", offer.to_payload()))

    def update_offer(self, offer: Offer) -> Offer:
        return Offer.from_dict(self._request("PUT", f"/api/admin/offers/{offer.id}", offer.to_payload()))

    def delete_offer(self, offer_id: int) -> bool:
        self._request("DELETE", f"/api/admin/offers/{offer_id}")
        return True

    def list_users(self) -> list[User]:
        return [User(**d) for d in self._request("GET", "/api/admin/users")]

    def create_user(self, username: str, password: str, display_name: str = "", role: str = "user") -> User:
        return User(**self._request("POST", "/api/admin/users", {
            "username": username, "password": password, "display_name": display_name, "role": role}))

    def update_user(self, user_id: int, **changes) -> User:
        return User(**self._request("PATCH", f"/api/admin/users/{user_id}", changes))

    def me(self) -> User:
        self.user = User(**self._request("GET", "/api/me"))
        return self.user

    def auto_assign(self) -> dict:
        """未割り振りの案件を均等に自動で割り振る。{"assigned": [{"offer_id", "user_id"}...], "message": ...}"""
        return self._request("POST", "/api/admin/auto-assign")

    def get_assignments(self, user_id: int) -> list[int]:
        return self._request("GET", f"/api/admin/users/{user_id}/offers")["offer_ids"]

    def set_assignments(self, user_id: int, offer_ids: list[int]) -> list[int]:
        return self._request("PUT", f"/api/admin/users/{user_id}/offers", {"offer_ids": offer_ids})["offer_ids"]

    # ---------- ポイントサイト ----------
    def offer_login(self, offer_id: int) -> dict | str:
        """自動ログインに使う情報（ログインURL・入力欄・ID・パスワード）。使えないときは理由の文字列"""
        try:
            return self._request("GET", f"/api/my/offers/{offer_id}/login")
        except ApiError as e:
            if e.status == 404:
                return str(e)
            raise

    def list_sites(self) -> list[Site]:
        return [Site(**d) for d in self._request("GET", "/api/admin/sites")]

    def create_site(self, site: Site) -> Site:
        return Site(**self._request("POST", "/api/admin/sites", site.to_payload()))

    def update_site(self, site: Site) -> Site:
        return Site(**self._request("PUT", f"/api/admin/sites/{site.id}", site.to_payload()))

    def delete_site(self, site_id: int) -> bool:
        self._request("DELETE", f"/api/admin/sites/{site_id}")
        return True

    def list_credentials(self, site_id: int) -> dict[int, str]:
        """{ユーザーID: ログインID}。0 は全員共通"""
        return {d["user_id"]: d["login_id"] for d in self._request("GET", f"/api/admin/sites/{site_id}/credentials")}

    def set_credential(self, site_id: int, user_id: int, login_id: str, password: str) -> bool:
        self._request("PUT", f"/api/admin/sites/{site_id}/credentials/{user_id}",
                      {"login_id": login_id, "password": password})
        return True

    def delete_credential(self, site_id: int, user_id: int) -> bool:
        self._request("DELETE", f"/api/admin/sites/{site_id}/credentials/{user_id}")
        return True
