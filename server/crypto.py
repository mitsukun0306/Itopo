"""ポイントサイトのパスワードなどを暗号化して保存するための鍵。

鍵は環境変数 ITOPO_SECRET_KEY（Render ではこれを設定）。手元では server/.secret_key に自動で作ります。
鍵を失うと保存済みのログイン情報は読めなくなるので、Render の環境変数は消さないでください。
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

KEY_FILE = Path(__file__).resolve().parent / ".secret_key"


@lru_cache(maxsize=None)
def _fernet(key: str) -> Fernet:
    return Fernet(key.encode("ascii"))


def _key() -> str:
    key = os.environ.get("ITOPO_SECRET_KEY", "").strip()
    if key:
        return key
    if os.environ.get("RENDER"):
        raise RuntimeError("ITOPO_SECRET_KEY が設定されていません。Render の Environment に設定してください。")
    if not KEY_FILE.exists():
        KEY_FILE.write_text(Fernet.generate_key().decode("ascii"), encoding="ascii")
    return KEY_FILE.read_text(encoding="ascii").strip()


def encrypt(value: str) -> str:
    return _fernet(_key()).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    try:
        return _fernet(_key()).decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise RuntimeError("保存済みのログイン情報を復号できません（暗号化キーが変わった可能性があります）")
