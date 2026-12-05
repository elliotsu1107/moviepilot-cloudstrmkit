"""附件补全后台任务状态机测试。"""

from __future__ import annotations

import json
import time
from pathlib import Path

from cloudstrmkit.backfill import BackfillTask


class FakeSyncer:
    """可控的补全执行器。"""

    def __init__(self, total: int = 5, delay: float = 0.005) -> None:
        self._index = list(range(total))
        self.delay = delay
        self.calls = 0

    def backfill(self, limit, interval, should_stop, on_progress):
        self.calls += 1
        counters = {
            "total": len(self._index),
            "processed": 0,
            "skipped_existing": 0,
            "skipped_missing_dir": 0,
            "synced_videos": 0,
            "synced_files": 0,
            "failed": 0,
            "stopped": False,
        }
        on_progress(dict(counters))
        for _ in range(limit):
            if should_stop():
                counters["stopped"] = True
                break
            counters["processed"] += 1
            counters["synced_videos"] += 1
            counters["synced_files"] += 1
            time.sleep(self.delay)
            on_progress(dict(counters))
        return counters


def wait_until(predicate, timeout: float = 3.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_start_runs_to_completion_and_persists(tmp_path: Path) -> None:
    syncer = FakeSyncer(total=5)
    task = BackfillTask(tmp_path, syncer)

    assert task.start(limit=3) is True
    assert wait_until(lambda: not task.status()["running"])

    status = task.status()
    assert status["state"] == "completed"
    assert status["processed"] == 3
    assert status["total_snapshot"] == 5
    assert (tmp_path / "backfill_state.json").exists()

    reloaded = BackfillTask(tmp_path, syncer).status()
    assert reloaded["state"] == "completed"
    assert reloaded["processed"] == 3


def test_second_start_is_rejected_while_running(tmp_path: Path) -> None:
    syncer = FakeSyncer(total=100, delay=0.02)
    task = BackfillTask(tmp_path, syncer)

    assert task.start(limit=100) is True
    assert task.start(limit=10) is False
    task.stop(timeout=2)


def test_pause_stops_at_boundary(tmp_path: Path) -> None:
    syncer = FakeSyncer(total=100, delay=0.02)
    task = BackfillTask(tmp_path, syncer)

    assert task.start(limit=100) is True
    assert wait_until(lambda: task.status()["processed"] >= 1)
    assert task.pause() is True
    assert wait_until(lambda: not task.status()["running"])

    status = task.status()
    assert status["state"] == "paused"
    assert status["paused"] is True
    assert status["processed"] >= 1


def test_stop_marks_interrupted(tmp_path: Path) -> None:
    syncer = FakeSyncer(total=100, delay=0.02)
    task = BackfillTask(tmp_path, syncer)

    assert task.start(limit=100) is True
    assert wait_until(lambda: task.status()["processed"] >= 1)
    task.stop(timeout=2)

    status = task.status()
    assert status["state"] == "interrupted"
    assert status["running"] is False


def test_stale_running_state_is_loaded_as_interrupted(tmp_path: Path) -> None:
    payload = {
        "schema_version": 1,
        "state": "running",
        "processed": 7,
        "synced_videos": 7,
        "synced_files": 9,
        "started_at": "2026-12-05 00:00:00",
        "updated_at": "2026-12-05 00:00:00",
    }
    (tmp_path / "backfill_state.json").write_text(json.dumps(payload), encoding="utf-8")

    status = BackfillTask(tmp_path, FakeSyncer()).status()

    assert status["state"] == "interrupted"
    assert status["processed"] == 7
    assert status["paused"] is False
