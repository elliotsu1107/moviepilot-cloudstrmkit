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


def _client() -> U115Client:
    return U115Client(cache_ttl=3600, qps=1000, cooldown_seconds=60)


def test_770004_graded_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client()
    calls = {"n": 0}

    def fake(pickcode: str, ua: str):
        calls["n"] += 1
        raise U115RateLimited("访问上限", code=770004)

    client._request_downurl = fake  # type: ignore[method-assign]
    monkeypatch.setattr("cloudstrmkit.u115.time.sleep", lambda _s: None)

    expected = [60, 300, 900, 3600]
    for index, seconds in enumerate(expected):
        client._cooldown_until_mono = 0.0  # 模拟冷却到期，保留连续计数
        with pytest.raises(U115RateLimited) as excinfo:
            client.get_download_url(f"p{index}", "UA-A")
        assert excinfo.value.retry_after == seconds

    info = client.cooldown_info()
    assert info["risk_strikes"] == 4
    assert info["chain_attempts"] == 4


def test_cache_hit_survives_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client()
    client._request_downurl = lambda pickcode, ua: {  # type: ignore[method-assign]
        "f": {"url": {"url": "http://115.test/a?t=9999999999"}}
    }
    cached_url = client.get_download_url("p1", "UA-A")

    def boom(pickcode: str, ua: str):
        raise U115RateLimited("访问上限", code=770004)

    client._request_downurl = boom  # type: ignore[method-assign]
    with pytest.raises(U115RateLimited):
        client.get_download_url("p2", "UA-A")

    # 冷却期未命中的请求被拒绝，但已缓存直链仍可播放
    with pytest.raises(U115RateLimited) as excinfo:
        client.get_download_url("p3", "UA-A")
    assert excinfo.value.retry_after > 0
    assert client.get_download_url("p1", "UA-A") == cached_url
    assert client.cooldown_info()["cache_hits"] >= 1


def test_990001_auth_error_does_not_cool_down(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client()

    def fake(pickcode: str, ua: str):
        raise U115AuthError("登录失效")

    client._request_downurl = fake  # type: ignore[method-assign]

    with pytest.raises(U115AuthError):
        client.get_download_url("p1", "UA-A")

    assert client.cooldown_info()["cooldown_remaining"] == 0


def test_clear_cooldown_resets_state(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client()
    client._request_downurl = lambda pickcode, ua: (_ for _ in ()).throw(  # type: ignore[method-assign]
        U115RateLimited("访问上限", code=770004)
    )

    with pytest.raises(U115RateLimited):
        client.get_download_url("p1", "UA-A")
    assert client.cooldown_info()["risk_strikes"] == 1

    info = client.clear_cooldown()

    assert info["risk_strikes"] == 0
    assert info["cooldown_remaining"] == 0


def test_request_downurl_maps_business_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import types

    client = _client()
    monkeypatch.setattr(client, "get_token", lambda: "token")

    class _Response:
        def __init__(self, payload):
            self._payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(self._payload).encode("utf-8")

    def fake_opener(*args, **kwargs):
        return types.SimpleNamespace(open=lambda request, timeout=0: _Response({"code": 770004, "message": "上限"}))

    monkeypatch.setattr("cloudstrmkit.u115.urllib.request.build_opener", fake_opener)

    with pytest.raises(U115RateLimited) as excinfo:
        client._request_downurl("p1", "UA-A")
    assert excinfo.value.code == 770004


def test_singleflight_dedupes_concurrent_requests() -> None:
    import threading
    import time

    client = _client()
    calls = {"n": 0}

    def fake(pickcode: str, ua: str):
        calls["n"] += 1
        time.sleep(0.2)
        return {"f": {"url": {"url": "http://115.test/a?t=9999999999"}}}

    client._request_downurl = fake  # type: ignore[method-assign]
    results = []
    errors = []

    def worker() -> None:
        try:
            results.append(client.get_download_url("p1", "UA-A"))
        except Exception as err:  # noqa: BLE001
            errors.append(err)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert calls["n"] == 1
    assert len(results) == 5
    assert len(set(results)) == 1
    info = client.cooldown_info()
    assert info["chain_attempts"] == 1
    assert info["singleflight_waits"] == 4


def test_singleflight_propagates_leader_error() -> None:
    import threading
    import time

    client = _client()

    def fake(pickcode: str, ua: str):
        time.sleep(0.1)
        raise U115RateLimited("访问上限", code=770004)

    client._request_downurl = fake  # type: ignore[method-assign]
    errors = []

    def worker() -> None:
        try:
            client.get_download_url("p1", "UA-A")
        except U115RateLimited as err:
            errors.append(err)

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(errors) == 3
    assert all(err.retry_after > 0 for err in errors)


def test_singleflight_waiter_timeout() -> None:
    import threading
    import time

    client = U115Client(qps=1000, singleflight_timeout=0.05)
    client._request_downurl = lambda pickcode, ua: (  # type: ignore[method-assign]
        time.sleep(0.3) or {"f": {"url": {"url": "http://115.test/a?t=9999999999"}}}
    )
    errors = []

    def leader() -> None:
        client.get_download_url("p1", "UA-A")

    def waiter() -> None:
        try:
            client.get_download_url("p1", "UA-A")
        except U115RateLimited as err:
            errors.append(err)

    first = threading.Thread(target=leader)
    first.start()
    time.sleep(0.05)
    second = threading.Thread(target=waiter)
    second.start()
    first.join()
    second.join()

    assert len(errors) == 1
    assert "等待" in str(errors[0])
