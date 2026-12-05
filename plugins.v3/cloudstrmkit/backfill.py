"""附件补全后台任务：状态机、进度持久化、暂停与互斥。

补全任务与插件生命周期绑定：`stop_service()` 必须先停止并等待本任务，
再保存索引，避免旧实例线程在重载后继续写索引/状态。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from app.sdk.logging import logger

STATE_FILENAME = "backfill_state.json"
SCHEMA_VERSION = 1

# 任务状态
IDLE = "idle"
RUNNING = "running"
PAUSING = "pausing"
PAUSED = "paused"
COMPLETED = "completed"
INTERRUPTED = "interrupted"


def _now() -> str:
    """返回可读时间戳。"""
    return time.strftime("%Y-%m-%d %H:%M:%S")


class BackfillTask:
    """附件补全任务（单实例、可暂停、状态持久化）。"""

    def __init__(self, data_dir: Path, syncer: Any, notifier: Optional[Any] = None) -> None:
        """
        初始化任务并加载上次状态。

        :param data_dir: 插件数据目录（状态文件落点）
        :param syncer: AttachmentSyncer 实例
        :param notifier: 通知器（可选）
        """
        self._path = Path(data_dir) / STATE_FILENAME
        self._syncer = syncer
        self._notifier = notifier
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._state = self._load()

    # ------------------------------------------------------------------
    # 状态持久化
    # ------------------------------------------------------------------
    @staticmethod
    def _empty_state() -> Dict[str, Any]:
        """返回空闲态模板。"""
        return {
            "schema_version": SCHEMA_VERSION,
            "state": IDLE,
            "total_snapshot": 0,
            "limit": 0,
            "processed": 0,
            "skipped_existing": 0,
            "skipped_missing_dir": 0,
            "synced_videos": 0,
            "synced_files": 0,
            "failed": 0,
            "paused": False,
            "started_at": None,
            "updated_at": None,
        }

    def _load(self) -> Dict[str, Any]:
        """加载状态；上次异常退出时标记为 interrupted。"""
        state = self._empty_state()
        if not self._path.exists():
            return state
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception as err:  # noqa: BLE001 - 状态损坏不影响插件
            logger.warning(f"【CloudStrmKit】补全状态读取失败，按空闲处理：{err}")
            return state
        if not isinstance(payload, dict):
            return state
        for key in state:
            if key in payload:
                state[key] = payload[key]
        if state["state"] in (RUNNING, PAUSING):
            state["state"] = INTERRUPTED
            state["paused"] = False
        return state

    def _save_locked(self) -> None:
        """原子保存状态（调用方需持锁）。"""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(self._state, ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            tmp.replace(self._path)
        except Exception as err:  # noqa: BLE001 - 状态写入失败不阻断补全
            logger.warning(f"【CloudStrmKit】补全状态保存失败：{err}")

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------
    def status(self) -> Dict[str, Any]:
        """返回当前状态快照（含运行中标记）。"""
        with self._lock:
            data = dict(self._state)
            data["running"] = bool(self._thread and self._thread.is_alive())
            return data

    def start(self, limit: int = 50, interval: float = 0.2) -> bool:
        """
        启动后台补全任务。

        :param limit: 单次最多处理的条目数
        :param interval: 条目间隔秒数（节流）
        :return: 是否成功启动；运行中返回 False
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            limit = max(1, min(200, int(limit)))
            self._stop_event = threading.Event()
            self._state.update(
                {
                    "schema_version": SCHEMA_VERSION,
                    "state": RUNNING,
                    "limit": limit,
                    "total_snapshot": len(self._syncer._index),
                    "processed": 0,
                    "skipped_existing": 0,
                    "skipped_missing_dir": 0,
                    "synced_videos": 0,
                    "synced_files": 0,
                    "failed": 0,
                    "paused": False,
                    "started_at": _now(),
                    "updated_at": _now(),
                }
            )
            self._save_locked()
            self._thread = threading.Thread(
                target=self._run,
                args=(limit, interval),
                name="CloudStrmKitBackfill",
                daemon=True,
            )
            self._thread.start()
        logger.info(f"【CloudStrmKit】附件补全任务启动：limit={limit}")
        return True

    def pause(self) -> bool:
        """
        请求暂停：任务在条目边界停止，状态转为 paused。

        :return: 是否接受暂停请求
        """
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                return False
            self._state["state"] = PAUSING
            self._state["updated_at"] = _now()
            self._save_locked()
            self._stop_event.set()
        logger.info("【CloudStrmKit】附件补全请求暂停")
        return True

    def stop(self, timeout: float = 15.0) -> None:
        """
        停止任务并等待线程退出（插件 stop_service 调用）。

        :param timeout: 等待秒数
        """
        thread: Optional[threading.Thread]
        with self._lock:
            thread = self._thread
            self._stop_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        with self._lock:
            if thread is not None and thread.is_alive():
                logger.warning("【CloudStrmKit】附件补全线程未在超时内退出")
            if self._state["state"] in (RUNNING, PAUSING):
                self._state["state"] = INTERRUPTED
                self._state["paused"] = False
                self._state["updated_at"] = _now()
                self._save_locked()
        self._thread = None
        logger.info("【CloudStrmKit】附件补全任务已停止")

    # ------------------------------------------------------------------
    # 内部执行
    # ------------------------------------------------------------------
    def _on_progress(self, counters: Dict[str, Any]) -> None:
        """同步进度到状态文件。"""
        with self._lock:
            for key in (
                "processed",
                "skipped_existing",
                "skipped_missing_dir",
                "synced_videos",
                "synced_files",
                "failed",
            ):
                if key in counters:
                    self._state[key] = counters[key]
            self._state["updated_at"] = _now()
            self._save_locked()

    def _run(self, limit: int, interval: float) -> None:
        """任务线程主体。"""
        result: Dict[str, Any] = {}
        try:
            result = self._syncer.backfill(
                limit=limit,
                interval=interval,
                should_stop=self._stop_event.is_set,
                on_progress=self._on_progress,
            )
        except Exception as err:  # noqa: BLE001 - 任务失败只落状态
            logger.error(f"【CloudStrmKit】附件补全任务异常：{err}")
            with self._lock:
                self._state["state"] = INTERRUPTED
                self._state["updated_at"] = _now()
                self._save_locked()
            return

        with self._lock:
            stopped = bool(result.get("stopped"))
            if stopped:
                # 手动暂停 → paused；插件停止 → interrupted
                self._state["state"] = (
                    PAUSED if self._state["state"] == PAUSING else INTERRUPTED
                )
            else:
                self._state["state"] = COMPLETED
            self._state["paused"] = self._state["state"] == PAUSED
            self._state["updated_at"] = _now()
            for key in (
                "processed",
                "skipped_existing",
                "skipped_missing_dir",
                "synced_videos",
                "synced_files",
                "failed",
            ):
                if key in result:
                    self._state[key] = result[key]
            snapshot = dict(self._state)
            self._save_locked()

        if snapshot["state"] == COMPLETED and self._notifier is not None:
            self._notifier.send(
                "CloudStrmKit 附件补全完成",
                (
                    f"处理 {snapshot['processed']}，同步视频 {snapshot['synced_videos']}、"
                    f"文件 {snapshot['synced_files']}，跳过 {snapshot['skipped_existing']}，"
                    f"失败 {snapshot['failed']}"
                ),
                dedupe_key="backfill_done",
                cooldown=60,
            )
        logger.info(
            f"【CloudStrmKit】附件补全任务结束：{snapshot['state']}，"
            f"处理 {snapshot['processed']}，失败 {snapshot['failed']}"
        )
