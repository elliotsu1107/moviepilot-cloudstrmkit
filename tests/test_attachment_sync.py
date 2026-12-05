"""附属文件同步与补全循环测试。"""

from __future__ import annotations

from pathlib import Path

from cloudstrmkit.attachments import AttachmentSyncer
from cloudstrmkit.config import CloudStrmKitConfig
from cloudstrmkit.index import IndexEntry, StrmIndex


class _Item:
    def __init__(self, name: str, size: int = 100, pickcode: str = "p1") -> None:
        self.name = name
        self.size = size
        self.pickcode = pickcode


def _syncer(tmp_path: Path, conflict: str = "skip") -> AttachmentSyncer:
    config = CloudStrmKitConfig(
        strm_root_local=str(tmp_path),
        copy_exts="nfo,jpg,srt",
        attachment_max_mb=1,
        attachment_conflict=conflict,
    )
    return AttachmentSyncer(config, None, StrmIndex(tmp_path))  # type: ignore[arg-type]


def test_sync_filters_by_ext_size_and_relation(tmp_path: Path) -> None:
    syncer = _syncer(tmp_path)
    local_dir = tmp_path / "movie" / "demo"
    local_dir.mkdir(parents=True)
    items = [
        _Item("demo.nfo"),
        _Item("poster.jpg"),
        _Item("other.txt"),
        _Item("demo.zh-CN.srt"),
        _Item("demo-big.jpg", size=2 * 1024 * 1024),
        _Item("demo-nopick.nfo", pickcode=""),
    ]
    syncer._list_pan_dir = lambda _d: items  # type: ignore[method-assign]
    syncer._download = lambda pickcode, target: bool(target.write_bytes(b"x") or True)  # type: ignore[method-assign]

    records = syncer.sync_for_video("/movie/demo.mkv", local_dir / "demo.mkv")

    names = sorted(Path(r.local_path).name for r in records)
    assert names == ["demo.nfo", "demo.zh-CN.srt", "poster.jpg"]


def test_sync_skip_conflict_keeps_existing_file(tmp_path: Path) -> None:
    syncer = _syncer(tmp_path, conflict="skip")
    local_dir = tmp_path / "movie"
    local_dir.mkdir()
    existing = local_dir / "demo.nfo"
    existing.write_text("old", encoding="utf-8")
    syncer._list_pan_dir = lambda _d: [_Item("demo.nfo")]  # type: ignore[method-assign]
    syncer._download = lambda pickcode, target: True  # type: ignore[method-assign]

    records = syncer.sync_for_video("/movie/demo.mkv", local_dir / "demo.mkv")

    assert len(records) == 1
    assert existing.read_text(encoding="utf-8") == "old"


def test_has_related_attachments_detects_generic_poster(tmp_path: Path) -> None:
    syncer = _syncer(tmp_path)
    local_dir = tmp_path / "movie"
    local_dir.mkdir()
    (local_dir / "poster.jpg").write_bytes(b"x")

    assert syncer._has_related_attachments(local_dir, "demo") is True
    assert syncer._has_related_attachments(tmp_path / "missing", "demo") is False


def test_backfill_stops_at_boundary_and_counts(tmp_path: Path) -> None:
    syncer = _syncer(tmp_path)
    index = syncer._index
    for name in ("a", "b"):
        local_dir = tmp_path / "strm" / name
        local_dir.mkdir(parents=True)
        index.upsert(
            IndexEntry(
                id=StrmIndex.make_id(f"/movie/{name}.mkv"),
                pan_storage="115网盘",
                pan_path=f"/movie/{name}.mkv",
                pickcode="p1",
                strm_path=str(local_dir / f"{name}.strm"),
            )
        )
    syncer.sync_for_video = lambda *a, **k: []  # type: ignore[method-assign]

    stopped = syncer.backfill(limit=10, interval=0, should_stop=lambda: True)
    assert stopped["stopped"] is True
    assert stopped["processed"] == 0

    done = syncer.backfill(limit=10, interval=0)
    assert done["stopped"] is False
    assert done["processed"] == 2
    assert done["failed"] == 0


def test_cleanup_for_video_removes_recorded_files(tmp_path: Path) -> None:
    syncer = _syncer(tmp_path)
    local_dir = tmp_path / "movie"
    local_dir.mkdir()
    target = local_dir / "demo.nfo"
    target.write_text("old", encoding="utf-8")
    from cloudstrmkit.index import AttachmentEntry

    syncer._index.set_dir_attachments(
        "/movie",
        [
            AttachmentEntry(
                pan_path="/movie/demo.nfo",
                local_path=str(target),
                size=3,
            )
        ],
    )

    removed = syncer.cleanup_for_video("/movie/demo.mkv", local_dir / "demo.mkv")

    assert removed == 1
    assert not target.exists()
    assert syncer._index.get_dir_attachments("/movie") == []


def test_scan_and_cleanup_orphans(tmp_path: Path) -> None:
    syncer = _syncer(tmp_path)
    root = tmp_path / "strm"
    root.mkdir()
    (root / "demo.strm").write_text("x", encoding="utf-8")
    orphan = root / "orphan.nfo"
    orphan.write_text("x", encoding="utf-8")
    keep = root / "notes.txt"
    keep.write_text("x", encoding="utf-8")

    orphans = syncer.scan_orphans(str(root))

    assert [item["name"] for item in orphans] == ["orphan.nfo"]
    result = syncer.cleanup_orphans(str(root), [str(orphan), str(keep)])
    assert result["removed"] == 1
    assert not orphan.exists()
    assert keep.exists()


def test_sync_merges_dir_attachments_instead_of_overwrite(tmp_path: Path) -> None:
    syncer = _syncer(tmp_path)
    local_dir = tmp_path / "movie"
    local_dir.mkdir()
    from cloudstrmkit.index import AttachmentEntry

    old = AttachmentEntry(
        pan_path="/movie/demo.nfo",
        local_path=str(local_dir / "demo.nfo"),
        size=1,
    )
    syncer._index.set_dir_attachments("/movie", [old])
    syncer._list_pan_dir = lambda _d: [_Item("demo.srt")]  # type: ignore[method-assign]
    syncer._download = lambda pickcode, target: bool(target.write_bytes(b"x") or True)  # type: ignore[method-assign]

    syncer.sync_for_video("/movie/demo.mkv", local_dir / "demo.mkv")

    records = syncer._index.get_dir_attachments("/movie")
    assert sorted(Path(r.local_path).name for r in records) == ["demo.nfo", "demo.srt"]
