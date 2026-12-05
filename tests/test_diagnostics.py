"""只读播放自检测试。"""

from __future__ import annotations

import types

import pytest

from cloudstrmkit.diagnostics import probe_play_test
from cloudstrmkit.u115 import U115RateLimited


class _Entry:
    def __init__(self, entry_id: str = "e1", pickcode: str = "p1") -> None:
        self.id = entry_id
        self.pan_path = "/movie/demo.mkv"
        self.pickcode = pickcode


class _Index:
    def __init__(self, entry) -> None:
        self._entry = entry
        self.writes = 0

    def get(self, entry_id: str):
        return self._entry if self._entry and self._entry.id == entry_id else None

    def upsert(self, *_args, **_kwargs):  # pragma: no cover - 用于断言“不写索引”
        self.writes += 1
        raise AssertionError("play-test 不应写索引")


class _U115:
    def __init__(self, url: str = "http://115.test/path?token=1", error=None) -> None:
        self._url = url
        self._error = error
        self.last_cached = True

    def get_download_url(self, pickcode: str, user_agent: str) -> str:
        if self._error is not None:
            raise self._error
        return self._url


def _fake_opener(status: int):
    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        status = 0

    def opener(*args, **kwargs):
        response = _Response()
        response.status = status
        return types.SimpleNamespace(open=lambda request, timeout=0: response)

    return opener


def test_play_test_ok_and_redacts_url(monkeypatch: pytest.MonkeyPatch) -> None:
    index = _Index(_Entry())
    u115 = _U115()
    monkeypatch.setattr("cloudstrmkit.diagnostics.urllib.request.build_opener", _fake_opener(206))

    result = probe_play_test(index, u115, "e1", "UA-TEST")

    assert result["ok"] is True
    assert result["host"] == "115.test"
    assert result["head_status"] == 206
    assert result["cached"] is True
    assert "token=1" not in str(result)
    assert index.writes == 0


def test_play_test_missing_entry() -> None:
    result = probe_play_test(_Index(None), _U115(), "missing")

    assert result["ok"] is False
    assert "不存在" in result["error"]


def test_play_test_rate_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    index = _Index(_Entry())
    u115 = _U115(error=U115RateLimited("冷却中", retry_after=42, code=770004))

    result = probe_play_test(index, u115, "e1")

    assert result["ok"] is False
    assert result["status"] == 503
    assert result["retry_after"] == 42


def test_play_test_fills_missing_pickcode_without_writing(monkeypatch: pytest.MonkeyPatch) -> None:
    index = _Index(_Entry(pickcode=""))
    u115 = _U115()
    u115.get_pickcode = lambda path: "resolved"  # type: ignore[attr-defined]
    monkeypatch.setattr("cloudstrmkit.diagnostics.urllib.request.build_opener", _fake_opener(200))

    result = probe_play_test(index, u115, "e1")

    assert result["ok"] is True
    assert result["pickcode_present"] is False
    assert result["pickcode_filled"] is True
    assert index.writes == 0
