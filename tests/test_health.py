"""健康体检报告测试。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from cloudstrmkit.diagnostics import build_health_report


class _Item:
    def __init__(self, strm_path: Path, pan_path: str = "/movie/a.mkv", attachments=None) -> None:
        self.strm_path = str(strm_path)
        self.pan_path = pan_path
        self.attachments = attachments or []


class _Index:
    def __init__(self, items, load_status: str = "ok") -> None:
        self._items = items
        self.load_status = load_status

    def all_items(self):
        return list(self._items)

    def stats(self):
        return {"dir_attachments": 0}


class _Mapper:
    def __init__(self, mapped: bool = True) -> None:
        self.mapped = mapped

    def map(self, pan_path: str):
        return Path("/strm/a.mkv") if self.mapped else None


class _U115:
    def __init__(self, info=None) -> None:
        self._info = info or {}

    def cooldown_info(self):
        return dict(self._info)


class _Reconciler:
    def __init__(self, pending=0) -> None:
        self._pending = [{} for _ in range(pending)]

    def list_pending(self):
        return list(self._pending)

    def load_history(self, limit=20):
        return []


def _config(tmp_path: Path, **kwargs):
    base = {
        "strm_root_local": str(tmp_path),
        "source_storage": "115网盘",
        "fnos_instance": "MyFnos",
    }
    base.update(kwargs)
    return SimpleNamespace(**base)


def _report(tmp_path: Path, index, config=None, mapper=None, u115=None, pending=0):
    return build_health_report(
        index,
        config or _config(tmp_path),
        u115 or _U115(),
        _Reconciler(pending),
        mapper or _Mapper(),
        tmp_path,
    )


def _write_last_reconcile(tmp_path: Path, age_seconds: float = 3600) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - age_seconds))
    (tmp_path / "last_reconcile.json").write_text(json.dumps({"time": stamp}), encoding="utf-8")


def _status(report, key: str) -> str:
    return next(item["status"] for item in report["checks"] if item["key"] == key)


def test_healthy_environment_has_no_error(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "shutil.disk_usage",
        lambda _p: SimpleNamespace(free=100 * 1024**3, total=200 * 1024**3, used=100 * 1024**3),
    )
    strm = tmp_path / "a.strm"
    strm.write_text("http://example/play/1/2/3", encoding="utf-8")
    _write_last_reconcile(tmp_path)

    report = _report(tmp_path, _Index([_Item(strm, attachments=[object()])]))

    assert report["status"] == "ok"
    assert {item["key"] for item in report["checks"]} == {
        "index",
        "strm_files",
        "pending_deletions",
        "last_reconcile",
        "disk",
        "mapping",
        "attachments",
        "u115_auth",
        "fnos",
    }


def test_corrupt_index_is_error(tmp_path: Path) -> None:
    _write_last_reconcile(tmp_path)
    report = _report(tmp_path, _Index([], load_status="corrupt"))
    assert _status(report, "index") == "error"


def test_missing_strm_is_warn(tmp_path: Path) -> None:
    _write_last_reconcile(tmp_path)
    report = _report(tmp_path, _Index([_Item(tmp_path / "missing.strm")]))
    assert _status(report, "strm_files") == "warn"


def test_pending_deletions_is_warn(tmp_path: Path) -> None:
    _write_last_reconcile(tmp_path)
    report = _report(tmp_path, _Index([]), pending=2)
    assert _status(report, "pending_deletions") == "warn"


def test_old_reconcile_is_error(tmp_path: Path) -> None:
    _write_last_reconcile(tmp_path, age_seconds=10 * 86400)
    report = _report(tmp_path, _Index([]))
    assert _status(report, "last_reconcile") == "error"


def test_unmapped_entry_is_warn(tmp_path: Path) -> None:
    strm = tmp_path / "a.strm"
    strm.write_text("x", encoding="utf-8")
    _write_last_reconcile(tmp_path)
    report = _report(tmp_path, _Index([_Item(strm)]), mapper=_Mapper(mapped=False))
    assert _status(report, "mapping") == "warn"


def test_cooldown_is_warn_and_bad_code_is_error(tmp_path: Path) -> None:
    _write_last_reconcile(tmp_path)
    cooling = _report(
        tmp_path,
        _Index([]),
        u115=_U115({"cooldown_remaining": 120, "reason": "770004"}),
    )
    assert _status(cooling, "u115_auth") == "warn"

    bad_auth = _report(tmp_path, _Index([]), u115=_U115({"last_error_code": 990001}))
    assert _status(bad_auth, "u115_auth") == "error"
