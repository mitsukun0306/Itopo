import json

import main
from api_client import Offer


def test_offer_from_dict_ignores_unknown_keys():
    o = Offer.from_dict({"id": 3, "name": "A", "url": "https://a.jp/", "selector": "#b", "extra": 1})
    assert o == Offer(name="A", url="https://a.jp/", selector="#b", id=3)
    assert "id" not in o.to_payload()


def test_load_old_offers_json(tmp_path):
    path = tmp_path / "offers.json"
    path.write_text(json.dumps([
        {"name": "テスト案件", "url": "https://example.co.jp/", "selector": "#get-btn"},
    ], ensure_ascii=False), encoding="utf-8")
    offers = main.load_offers_json(path)
    assert offers == [Offer(name="テスト案件", url="https://example.co.jp/", selector="#get-btn")]
    assert offers[0].reward == "" and offers[0].id is None


def test_testpages_offers_json_is_loadable():
    offers = main.load_offers_json(main.Path(__file__).resolve().parent.parent / "testpages" / "offers.json")
    assert len(offers) == 5 and all(o.selector for o in offers)
