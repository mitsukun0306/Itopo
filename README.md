# いとPO（ポイントサイト案件まとめアプリ）

PySide6 製のデスクトップアプリです。案件ページの獲得ボタン以外を隠し、提携先へは標準ブラウザで移動します。ボタンの自動クリックは行いません。

## 準備（初回だけ・Windows の PowerShell）

```powershell
cd Itopo
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

`Activate.ps1` が実行できないと言われたら、先に `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` を実行してください。

## 起動

```powershell
python main.py
```

案件は同じフォルダの `offers.json` に保存されます。

## テスト

### 1. 自動テスト（数秒）

ドメイン判定と案件の保存・読み込みを確認します。

```powershell
pytest
```

### 2. アプリを動かして自動確認（約20秒）

アプリが実際に起動し、`testpages/` のテストページで以下を自動で確かめます。最後に `8/8 件成功` と出れば OK です。

- 後から表示されるボタンも切り抜かれる
- 提携先は標準ブラウザで開く（このテストでは実際には開かず、開こうとしたURLを記録します）
- 別の案件に切り替えても外部ブラウザが開かない
- 同じサイトのサブドメインへの移動はアプリ内のまま
- `target="_blank"` のリンクでもアプリの画面が壊れない

```powershell
python tools/smoke_test.py
```

いつもの Cookie を汚さないよう、一時フォルダを使って起動します。

### 3. 手で確認する

PowerShell を2つ開きます。

1つ目（テストページを配信。終わったら Ctrl+C）:

```powershell
cd testpages
python -m http.server 8765
```

2つ目（テスト用の案件リストでアプリを起動）:

```powershell
cd testpages
python ..\main.py
```

左のリストに「テスト1〜4」が出るので、順に開いてボタンを押します。「提携先サイト（テスト）」が Chrome や Edge で開けば成功、アプリ内に出たら失敗です。テスト3だけは、押してもアプリ内で次のページに移るのが正解です。
