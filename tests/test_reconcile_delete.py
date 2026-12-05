"""删除同步保护测试：逐条确认、异常中止、路径记录。"""

from __future__ import annotations

from pathlib import Path

from cloudstrmkit.config import CloudStrmKitConfig
from cloudstrmkit.index import IndexEntry, StrmIndex
from cloudstrmkit.reconcile import Reconciler
from cloudstrmkit.strm import PathMapper, StrmContentBuilder
from cloudstrmkit.u115 import U115Error, U115NotFound


class _FakeU115:
    def __init__(self, behavior: str) -> None:
        self.behavior = behavior
        self.calls = 0

    def get_pickcode(self, pan_path: str) -> str:
        self.calls += 1
        if self.behavior == "exists":
            return "pick1"
        if self.behavior == "missing":
            raise U115NotFound("not found")
        raise U115Error("network")


def _setup(tmp_path: Path, behavior: str, verify: bool = True):
    config = CloudStrmKitConfig(
        strm_root_local=str(tmp_path),
        delete_sync_verify=verify,
    )
    index = StrmIndex(tmp_path)
    u115 = _FakeU115(behavior)
    reconciler = Reconciler(
        config,
        PathMapper(f"/movie => {tmp_path}"),
        StrmContentBuilder("http://mp.local:3001", "secret", "CloudStrmKit"),
        u115,  # type: ignore[arg-type]
        index,
    )
    strm_path = tmp_path / "movie" / "demo.strm"
    strm_path.parent.mkdir(parents=True)
    strm_path.write_text("http://example/play/1/2/3", encoding="utf-8")
    entry = IndexEntry(
        id=StrmIndex.make_id("/movie/demo.mkv"),
        pan_storage="115网盘",
        pan_path="/movie/demo.mkv",
        pickcode="pick1",
        strm_path=str(strm_path),
    )
    index.upsert(entry)
    return reconciler, u115, index, entry, strm_path


def test_verify_skips_when_115_still_has_file(tmp_path: Path) -> None:
    reconciler, u115, index, entry, strm_path = _setup(tmp_path, "exists")

    removed, aborted, paths = reconciler._delete_candidates([entry])

    assert (removed, aborted, paths) == (0, False, [])
    assert u115.calls == 1
    assert strm_path.exists()
    assert index.get(entry.id) is not None


def test_verify_deletes_missing_file_and_records_path(tmp_path: Path) -> None:
    reconciler, _, index, entry, strm_path = _setup(tmp_path, "missing")

    removed, aborted, paths = reconciler._delete_candidates([entry])

    assert removed == 1
    assert aborted is False
    assert paths == ["/movie/demo.mkv"]
    assert not strm_path.exists()
    assert index.get(entry.id) is None


def test_verify_aborts_on_network_error(tmp_path: Path) -> None:
    reconciler, _, index, entry, strm_path = _setup(tmp_path, "error")

    removed, aborted, paths = reconciler._delete_candidates([entry])

    assert removed == 0
    assert aborted is True
    assert paths == []
    assert strm_path.exists()
    assert index.get(entry.id) is not None


def test_no_verify_deletes_without_query(tmp_path: Path) -> None:
    reconciler, u115, index, entry, strm_path = _setup(tmp_path, "error", verify=False)

    removed, aborted, paths = reconciler._delete_candidates([entry])

    assert removed == 1
    assert aborted is False
    assert u115.calls == 0
    assert not strm_path.exists()
