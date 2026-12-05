"""STRM 索引原子写入、损坏恢复与目录附件测试。"""

from __future__ import annotations

from pathlib import Path

from cloudstrmkit.index import AttachmentEntry, IndexEntry, StrmIndex


def _entry(tmp_path: Path, pan_path: str = "/movie/demo.mkv") -> IndexEntry:
    return IndexEntry(
        id=StrmIndex.make_id(pan_path),
        pan_storage="115网盘",
        pan_path=pan_path,
        pickcode="pick123",
        strm_path=str(tmp_path / "movie" / "demo.strm"),
        media_type="movie",
    )


def test_upsert_get_and_reload(tmp_path: Path) -> None:
    index = StrmIndex(tmp_path)
    entry = index.upsert(_entry(tmp_path))

    assert len(index) == 1
    assert index.get(entry.id) is not None
    assert index.get_by_pan_path("/movie/demo.mkv").pickcode == "pick123"

    reloaded = StrmIndex(tmp_path)
    assert len(reloaded) == 1
    assert reloaded.get(entry.id).pan_path == "/movie/demo.mkv"


def test_remove_and_empty_index_is_not_none(tmp_path: Path) -> None:
    index = StrmIndex(tmp_path)
    entry = index.upsert(_entry(tmp_path))

    assert index.remove(entry.id) is not None
    assert len(index) == 0
    # 空索引仍应被视为“已加载”，不能依赖真值判断
    assert index is not None
    assert index.all_items() == []


def test_corrupt_index_is_backed_up(tmp_path: Path) -> None:
    (tmp_path / "index.json").write_text("{not-json", encoding="utf-8")

    index = StrmIndex(tmp_path)

    assert len(index) == 0
    assert (tmp_path / "index.json.bak").exists()
    assert (tmp_path / "index.json.bak").read_text(encoding="utf-8") == "{not-json"


def test_dir_attachments_roundtrip(tmp_path: Path) -> None:
    index = StrmIndex(tmp_path)
    item = AttachmentEntry(
        pan_path="/movie/demo.nfo",
        local_path=str(tmp_path / "movie" / "demo.nfo"),
        size=10,
    )

    index.set_dir_attachments("/movie", [item])
    assert index.get_dir_attachments("/movie")[0].pan_path == "/movie/demo.nfo"

    reloaded = StrmIndex(tmp_path)
    assert reloaded.get_dir_attachments("/movie")[0].local_path.endswith("demo.nfo")


def test_stats_counts_entries_and_attachments(tmp_path: Path) -> None:
    index = StrmIndex(tmp_path)
    entry = _entry(tmp_path)
    entry.attachments = [
        AttachmentEntry(pan_path="/movie/demo.nfo", local_path=str(tmp_path / "demo.nfo"), size=1)
    ]
    index.upsert(entry)

    stats = index.stats()

    assert stats["total"] == 1
    assert stats["attachments"] == 1
