"""115 客户端单元测试：缓存键、缓存命中、错误分类与重试语义。"""

from __future__ import annotations

import pytest

from cloudstrmkit.u115 import (
    U115AuthError,
    U115Client,
    U115Error,
    U115RateLimited,
    _cache_key,
)


def test_cache_key_depends_on_pickcode_and_ua() -> None:
    assert _cache_key("p1", "UA-A") == _cache_key("p1", "UA-A")
    assert _cache_key("p1", "UA-A") != _cache_key("p1", "UA-B")
    assert _cache_key("p1", "UA-A") != _cache_key("p2", "UA-A")


def test_cache_hit_avoids_second_request() -> None:
    client = U115Client(cache_ttl=3600, qps=1000)
    calls = {"n": 0}

    def fake(pickcode: str, ua: str):
        calls["n"] += 1
        return {"f": {"url": {"url": "http://115.test/a?t=9999999999"}}}

    client._request_downurl = fake  # type: ignore[method-assign]

    url1 = client.get_download_url("p1", "UA-A")
    url2 = client.get_download_url("p1", "UA-A")

    assert url1 == url2
    assert calls["n"] == 1
    assert client.last_cached is True


def test_rate_limited_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    client = U115Client(qps=1000)
    calls = {"n": 0}

    def fake(pickcode: str, ua: str):
        calls["n"] += 1
        raise U115RateLimited("770004")

    client._request_downurl = fake  # type: ignore[method-assign]
    monkeypatch.setattr("cloudstrmkit.u115.time.sleep", lambda _s: None)

    with pytest.raises(U115RateLimited):
        client.get_download_url("p1", "UA-A")

    assert calls["n"] == 1


def test_auth_error_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    client = U115Client(qps=1000)
    calls = {"n": 0}

    def fake(pickcode: str, ua: str):
        calls["n"] += 1
        raise U115AuthError("990001")

    client._request_downurl = fake  # type: ignore[method-assign]
    monkeypatch.setattr("cloudstrmkit.u115.time.sleep", lambda _s: None)

    with pytest.raises(U115AuthError):
        client.get_download_url("p1", "UA-A")

    assert calls["n"] == 1


def test_generic_error_is_retried_once(monkeypatch: pytest.MonkeyPatch) -> None:
    client = U115Client(qps=1000)
    calls = {"n": 0}

    def fake(pickcode: str, ua: str):
        calls["n"] += 1
        raise U115Error("network")

    client._request_downurl = fake  # type: ignore[method-assign]
    monkeypatch.setattr("cloudstrmkit.u115.time.sleep", lambda _s: None)

    with pytest.raises(U115Error):
        client.get_download_url("p1", "UA-A")

    assert calls["n"] == 2
