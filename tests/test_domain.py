import pytest

from main import registrable_domain


@pytest.mark.parametrize("host, expected", [
    ("www.example.com", "example.com"),
    ("example.com", "example.com"),
    ("a.b.example.com", "example.com"),
    ("www.example.co.jp", "example.co.jp"),
    ("pointmall.example.co.jp", "example.co.jp"),
    ("example.co.jp", "example.co.jp"),
    ("www.moppy.jp", "moppy.jp"),
    ("WWW.Example.COM.", "example.com"),   # 大文字・末尾のドット
    ("localhost", "localhost"),
    ("192.168.0.1", "192.168.0.1"),
    ("www.site.localhost", "site.localhost"),
])
def test_registrable_domain(host, expected):
    assert registrable_domain(host) == expected


def test_subdomains_are_same_site():
    assert registrable_domain("www.example.co.jp") == registrable_domain("point.example.co.jp")


def test_different_sites_are_different():
    assert registrable_domain("www.example.co.jp") != registrable_domain("www.other.co.jp")
    # co.jp だけで同じ扱いにならないこと
    assert registrable_domain("a.co.jp") != registrable_domain("b.co.jp")
