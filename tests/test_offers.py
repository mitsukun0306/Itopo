import json

import main
from main import Offer


def test_load_returns_empty_when_file_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA_FILE", tmp_path / "offers.json")
    assert main.load_offers() == []


def test_save_and_load_roundtrip(tmp_path, monkeypatch):
    path = tmp_path / "offers.json"
    monkeypatch.setattr(main, "DATA_FILE", path)
    offers = [
        Offer(name="テスト案件", url="https://example.co.jp/", selector="#get-btn"),
        Offer(name="B", url="https://example.com/", selector=".btn > a"),
    ]
    main.save_offers(offers)

    assert main.load_offers() == offers
    # 日本語がエスケープされずに保存されること
    assert "テスト案件" in path.read_text(encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8"))[0]["selector"] == "#get-btn"
