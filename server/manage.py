"""サーバーの管理用コマンド。

  python -m server.manage create-admin        管理者アカウントを作る
  python -m server.manage set-password NAME   パスワードを再設定する（管理者が自分のパスワードを忘れたとき）

接続先は環境変数 DATABASE_URL（未設定なら server/itopo-server.db）。
"""
import getpass
import sys

from fastapi import HTTPException
from sqlalchemy import delete, select, update

from . import db
from .app import create_user
from .security import MIN_PASSWORD_LENGTH, hash_password


def _ask_password() -> str:
    while True:
        pw = getpass.getpass(f"パスワード（{MIN_PASSWORD_LENGTH}文字以上・入力は表示されません）: ")
        if len(pw) < MIN_PASSWORD_LENGTH:
            print("短すぎます。")
        elif pw != getpass.getpass("もう一度: "):
            print("一致しません。")
        else:
            return pw


def main(argv: list[str]) -> int:
    engine = db.make_engine()
    if argv[:1] == ["create-admin"]:
        username = input("ユーザー名（半角英数字）: ").strip()
        password = _ask_password()
        try:
            with engine.begin() as conn:
                create_user(conn, username, password, "管理者", "admin")
        except HTTPException as e:
            print("エラー:", e.detail)
            return 1
        print(f"管理者 {username} を作成しました。")
        return 0
    if len(argv) == 2 and argv[0] == "set-password":
        with engine.begin() as conn:
            row = conn.execute(select(db.users).where(db.users.c.username == argv[1])).first()
            if row is None:
                print("そのユーザーはいません。")
                return 1
            conn.execute(update(db.users).where(db.users.c.id == row.id)
                         .values(password_hash=hash_password(_ask_password()), active=True))
            conn.execute(delete(db.sessions).where(db.sessions.c.user_id == row.id))
        print("パスワードを再設定しました。")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
