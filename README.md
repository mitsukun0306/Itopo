# いとPO（ポイントサイト案件まとめアプリ）

PySide6 製のデスクトップアプリと、アカウント・案件を共有するためのサーバーでできています。

- **管理者**: 案件の登録・編集・削除、ユーザーアカウントの作成・編集・無効化、案件の割り振り
- **一般ユーザー**: 自分に割り振られた案件のリスト、案件詳細、獲得ボタンだけを切り抜いた画面（押すといつものブラウザで開く）
- ユーザー側からの新規登録はありません。アカウントは管理者が作ります
- パスワードはサーバーでハッシュ化（scrypt）して保存し、管理者だけの操作はサーバー側でも確認します
- ボタンの自動クリックは行いません

```
main.py          アプリ（ログイン・管理者画面・ユーザー画面）
api_client.py    アプリからサーバーを呼ぶ部分
server/          共有サーバー（FastAPI。Render では PostgreSQL、手元では SQLite）
render.yaml      Render の設定
```

## 準備（初回だけ・Windows の PowerShell）

```powershell
cd Itopo
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

`Activate.ps1` が実行できないと言われたら、先に `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` を実行してください。

## アプリの起動

```powershell
python main.py
```

ログイン画面で「サーバーURL」（例: `https://itopo-server.onrender.com`）、ユーザー名、パスワードを入れます。サーバーURLは次回から自動で入ります。
Render の無料枠のサーバーは15分使われないと休止し、次のログインに1分ほどかかります。

サーバーURLは `main.py` の `DEFAULT_SERVER_URL`（`https://itopo-server.onrender.com`）が最初から入っています。

## 管理者の使い方

1. 「ユーザー」タブ →「＋ ユーザーを追加」でアカウントを作る（ユーザー名とパスワードを本人に伝える）
2. 「案件」タブ →「＋ 案件を追加」で案件名・報酬・説明・獲得条件・案件ページURL・ボタンのセレクタを入れる。「プレビュー」でユーザーと同じ見た目を確認できる
3. 「割り振り」タブ → ユーザーを選び、見せる案件にチェックを入れて「割り振りを保存」

ユーザーを使えなくするには、「ユーザー」タブで編集 →「ログインできる」のチェックを外します（ログイン中でもすぐ切れます）。

## サーバー（Render）

`render.yaml` に設定があります。Render の画面で New → Blueprint からこのリポジトリを選ぶと、サーバー（無料枠）とデータベース（月6ドル）が作られます。
その際、`ADMIN_USERNAME` と `ADMIN_PASSWORD` に最初の管理者のユーザー名とパスワード（8文字以上）を入れてください。ユーザーが1人もいないときだけ使われます。

管理者のパスワードを忘れたときは、Render のサーバー画面の「Shell」で次を実行します。

```
python -m server.manage set-password ユーザー名
```

## テスト

### 1. 自動テスト（数秒）

サーバーのログイン・権限・案件・割り振り、アプリの接続部分、ドメイン判定を確認します。

```powershell
pytest
```

### 2. アプリを動かして自動確認（約20〜60秒）

一時的なサーバーとテスト用アカウントを用意し、アプリを実際に起動して確かめます。最後に `20/20 件成功` と出れば OK です。

- ログイン（間違ったパスワードでは入れない／管理者が作ったアカウントで入れる）
- 管理者画面のタブと案件一覧
- ユーザー画面には割り振られた案件だけが出て、管理機能が無い
- 一般ユーザーが管理操作をしてもサーバーが拒否する
- 案件詳細の表示、ボタンの切り抜き、提携先は標準ブラウザで開く、など

```powershell
python tools/smoke_test.py
```

### 3. 手で確認する

PowerShell を3つ開き、それぞれで `.venv\Scripts\Activate.ps1` を実行してから:

1つ目（いとPO サーバーを手元で起動。データは `server\itopo-server.db`）:

```powershell
$env:ADMIN_USERNAME="admin"; $env:ADMIN_PASSWORD="adminpass1"
python -m server
```

2つ目（テストページを配信）:

```powershell
cd testpages
python -m http.server 8765
```

3つ目（アプリ）:

```powershell
python main.py
```

サーバーURLに `http://127.0.0.1:8000`、ユーザー名 `admin`、パスワード `adminpass1` でログインし、「案件」タブの「offers.json から取り込み」で `testpages\offers.json` を選ぶとテスト1〜5が登録されます。ユーザーを作って割り振り、ログアウトしてそのユーザーで入り直すと、ユーザー画面を確認できます。
提携先は Chrome や Edge で開けば成功です（テスト3だけは、アプリ内で次のページに移るのが正解）。
