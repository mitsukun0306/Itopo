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
    id: int | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "Offer":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})

    def to_payload(self) -> dict:
        d = asdict(self)
        d.pop("id")
        return d


@dataclass
class User:
    id: int
    username: str
    display_name: str
    role: str
    active: bool = True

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

    def get_assignments(self, user_id: int) -> list[int]:
        return self._request("GET", f"/api/admin/users/{user_id}/offers")["offer_ids"]

    def set_assignments(self, user_id: int, offer_ids: list[int]) -> list[int]:
        return self._request("PUT", f"/api/admin/users/{user_id}/offers", {"offer_ids": offer_ids})["offer_ids"]
