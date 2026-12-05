"""对账器单元测试：待确认删除、扫描成功判定。"""

from __future__ import annotations

from pathlib import Path

from cloudstrmkit.config import CloudStrmKitConfig
from cloudstrmkit.index import IndexEntry, StrmIndex
from cloudstrmkit.reconcile import Reconciler
from cloudstrmkit.strm import PathMapper, StrmContentBuilder


def _reconciler(tmp_path: Path, library_roots: str = "") -> Reconciler:
    config = CloudStrmKitConfig(
        strm_root_local=str(tmp_path / "strm"),
        library_roots=library_roots,
    )
    mapper = PathMapper(f"/movie => {tmp_path / 'strm' / 'movie'}")
    builder = StrmContentBuilder("http://mp.local:3001", "secret", "CloudStrmKit")
    return Reconciler(config, mapper, builder, None, StrmIndex(tmp_path))  # type: ignore[arg-type]


def test_confirm_pending_removes_strm_and_returns_paths(tmp_path: Path) -> None:
    """回归：历史上 removed_paths 未定义会抛 NameError。"""
    reconciler = _reconciler(tmp_path)
    strm_path = tmp_path / "strm" / "movie" / "demo.strm"
    strm_path.parent.mkdir(parents=True)
    strm_path.write_text("http://example/play/1/2/3", encoding="utf-8")

    entry = IndexEntry(
        id=StrmIndex.make_id("/movie/demo.mkv"),
        pan_storage="115网盘",
        pan_path="/movie/demo.mkv",
        pickcode="pick1",
        strm_path=str(strm_path),
    )
    reconciler._index.upsert(entry)
    reconciler._pending = [
        {"id": entry.id, "pan_path": entry.pan_path, "strm_path": entry.strm_path}
    ]

    result = reconciler.confirm_pending()

    assert result["removed"] == 1
    assert result["failed"] == 0
    assert result["removed_paths"] == ["/movie/demo.mkv"]
    assert reconciler._index.get(entry.id) is None
    assert not strm_path.exists()
    assert not reconciler._pending


def test_confirm_pending_skips_missing_entry(tmp_path: Path) -> None:
    reconciler = _reconciler(tmp_path)
    reconciler._pending = [{"id": "missing", "pan_path": "/movie/x.mkv", "strm_path": "/tmp/x"}]

    result = reconciler.confirm_pending()

    assert result == {"removed": 0, "failed": 0, "removed_paths": []}


def test_scan_ok_requires_all_roots_success(tmp_path: Path) -> None:
    reconciler = _reconciler(tmp_path, library_roots="/movie\n/tv")
    reconciler._walk = lambda path, videos: str(path).endswith("movie")  # type: ignore[method-assign]

    videos, ok = reconciler._scan_library()

    assert videos == []
    assert ok is False


def test_scan_ok_true_when_all_roots_success(tmp_path: Path) -> None:
    reconciler = _reconciler(tmp_path, library_roots="/movie\n/tv")
    reconciler._walk = lambda path, videos: True  # type: ignore[method-assign]

    videos, ok = reconciler._scan_library()

    assert ok is True
