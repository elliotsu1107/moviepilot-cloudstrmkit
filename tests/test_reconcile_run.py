"""对账 run() 主流程测试：补漏、删除、数据源失败。"""

from __future__ import annotations

from pathlib import Path

from cloudstrmkit.config import CloudStrmKitConfig
from cloudstrmkit.index import IndexEntry, StrmIndex
from cloudstrmkit.reconcile import Reconciler
from cloudstrmkit.strm import PathMapper, StrmContentBuilder
from cloudstrmkit.u115 import U115NotFound


class _FakeU115:
    def get_pickcode(self, pan_path: str) -> str:
        raise U115NotFound("missing")


def _reconciler(tmp_path: Path, **config_kwargs) -> Reconciler:
    config = CloudStrmKitConfig(
        strm_root_local=str(tmp_path / "strm"),
        path_mappings=f"/movie => {tmp_path / 'strm' / 'movie'}\n/tv => {tmp_path / 'strm' / 'tv'}",
        library_roots="/movie\n/tv",
        **config_kwargs,
    )
    return Reconciler(
        config,
        PathMapper(config.path_mappings),
        StrmContentBuilder("http://mp.local:3001", "secret", "CloudStrmKit"),
        _FakeU115(),  # type: ignore[arg-type]
        StrmIndex(tmp_path / "data"),
    )


def test_run_scan_generates_strm(tmp_path: Path) -> None:
    reconciler = _reconciler(tmp_path, delete_sync=False)
    reconciler._scan_library = lambda: (  # type: ignore[method-assign]
        [("/movie/电影/demo.mkv", 100, "pick1")],
        True,
    )

    result = reconciler.run(mode="scan")

    assert result["success"] is True
    assert result["scanned"] == 1
    assert result["generated"] == 1
    target = tmp_path / "strm" / "movie" / "电影" / "demo.strm"
    assert target.exists()
    assert len(reconciler._index) == 1


def test_run_history_generates_strm(tmp_path: Path) -> None:
    reconciler = _reconciler(tmp_path, delete_sync=False)
    reconciler._history_targets = lambda: [  # type: ignore[method-assign]
        ("/tv/电视剧/e01.mkv", 0, "pick2")
    ]

    result = reconciler.run(mode="history")

    assert result["generated"] == 1
    assert result["mode"] == "history"
    assert (tmp_path / "strm" / "tv" / "电视剧" / "e01.strm").exists()


def test_run_scan_deletes_missing_file_when_verified(tmp_path: Path) -> None:
    reconciler = _reconciler(
        tmp_path,
        delete_sync=True,
        delete_sync_verify=True,
        delete_sync_batch_limit=20,
        delete_sync_max_ratio=1.0,
    )
    old_strm = tmp_path / "strm" / "movie" / "old" / "old.strm"
    old_strm.parent.mkdir(parents=True)
    old_strm.write_text("http://example/play/1/2/3", encoding="utf-8")
    reconciler._index.upsert(
        IndexEntry(
            id=StrmIndex.make_id("/movie/old/old.mkv"),
            pan_storage="115网盘",
            pan_path="/movie/old/old.mkv",
            pickcode="p0",
            strm_path=str(old_strm),
        )
    )
    reconciler._scan_library = lambda: (  # type: ignore[method-assign]
        [("/movie/new/new.mkv", 100, "pick1")],
        True,
    )

    result = reconciler.run(mode="scan")

    assert result["removed"] == 1
    assert result["removed_items"] == ["/movie/old/old.mkv"]
    assert not old_strm.exists()


def test_run_scan_aborts_when_scan_fails(tmp_path: Path) -> None:
    reconciler = _reconciler(tmp_path)
    reconciler._scan_library = lambda: ([], False)  # type: ignore[method-assign]

    result = reconciler.run(mode="scan")

    assert result["success"] is False
    assert "数据源不可用" in result["message"]


def test_run_history_failure_returns_error(tmp_path: Path) -> None:
    reconciler = _reconciler(tmp_path)
    reconciler._history_targets = lambda: None  # type: ignore[method-assign]

    result = reconciler.run(mode="history")

    assert result["success"] is False
    assert "整理历史读取失败" in result["message"]
