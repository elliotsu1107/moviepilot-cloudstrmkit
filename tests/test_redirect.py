"""302 播放链路测试：签名、状态码、响应头与冷却 Retry-After。"""

from __future__ import annotations

import time
from pathlib import Path

from starlette.requests import Request

from cloudstrmkit.index import IndexEntry, StrmIndex
from cloudstrmkit.redirect import PlayService
from cloudstrmkit.strm import StrmContentBuilder
from cloudstrmkit.u115 import U115RateLimited


class _U115:
    def __init__(self, error=None) -> None:
        self._error = error
        self.last_cached = False

    def get_download_url(self, pickcode: str, user_agent: str) -> str:
        if self._error is not None:
            raise self._error
        return "http://115.test/path?token=1"


def _request(user_agent: str = "trim_player") -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/plugin/CloudStrmKit/play/e1/1/sig",
            "headers": [
                (b"user-agent", user_agent.encode()),
                (b"x-forwarded-for", b"10.0.0.9"),
            ],
            "client": ("10.0.0.9", 1234),
            "query_string": b"",
            "server": ("mp.local", 3001),
            "scheme": "http",
        }
    )


def _service(tmp_path: Path, error=None):
    index = StrmIndex(tmp_path)
    entry = IndexEntry(
        id="e1",
        pan_storage="115网盘",
        pan_path="/movie/demo.mkv",
        pickcode="p1",
        strm_path=str(tmp_path / "demo.strm"),
    )
    index.upsert(entry)
    builder = StrmContentBuilder("http://mp.local:3001", "secret", "CloudStrmKit")
    service = PlayService(
        index,
        builder,
        _U115(error),  # type: ignore[arg-type]
        log_path=tmp_path / "play_logs.json",
    )
    return service, builder, entry


def test_success_returns_302_with_safe_headers(tmp_path: Path) -> None:
    service, builder, entry = _service(tmp_path)
    expires = int(time.time()) + 3600
    sig = builder.sign(entry.id, expires)

    response = service.handle(_request(), entry.id, expires, sig)

    assert response.status_code == 302
    assert response.headers["location"].startswith("http://115.test/")
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert "content-disposition" not in response.headers
    assert (tmp_path / "play_logs.json").exists()


def test_invalid_signature_returns_403(tmp_path: Path) -> None:
    service, _, entry = _service(tmp_path)

    response = service.handle(_request(), entry.id, int(time.time()) + 3600, "bad")

    assert response.status_code == 403


def test_missing_entry_returns_404(tmp_path: Path) -> None:
    service, builder, _ = _service(tmp_path)
    expires = int(time.time()) + 3600

    response = service.handle(_request(), "missing", expires, builder.sign("missing", expires))

    assert response.status_code == 404


def test_rate_limited_returns_503_with_remaining_retry_after(tmp_path: Path) -> None:
    service, builder, entry = _service(
        tmp_path, error=U115RateLimited("冷却中", retry_after=77, code=770004)
    )
    expires = int(time.time()) + 3600
    sig = builder.sign(entry.id, expires)

    response = service.handle(_request(), entry.id, expires, sig)

    assert response.status_code == 503
    assert response.headers["retry-after"] == "77"
