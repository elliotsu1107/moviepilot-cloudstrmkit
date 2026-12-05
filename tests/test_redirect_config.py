"""播放日志并发写入与配置模型测试。"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from cloudstrmkit.config import CloudStrmKitConfig
from cloudstrmkit.redirect import PlayService


def test_play_log_concurrent_writes_keep_valid_json(tmp_path: Path) -> None:
    log_path = tmp_path / "play_logs.json"
    service = PlayService(None, None, None, log_path=log_path)  # type: ignore[arg-type]

    def worker(i: int) -> None:
        for j in range(5):
            service._record({"time": "2026-12-05 00:00:00", "i": i, "j": j})

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    data = json.loads(log_path.read_text(encoding="utf-8"))
    assert len(data["items"]) == 40
    assert all("i" in item for item in data["items"])


def test_config_normalizes_base_url_and_roots() -> None:
    config = CloudStrmKitConfig(base_url="http://mp.local:3001/", strm_root_local="/strm\\test")

    assert config.base_url == "http://mp.local:3001"
    assert config.strm_root_local == "/strm/test"


def test_config_extension_sets_and_byte_sizes() -> None:
    config = CloudStrmKitConfig(video_exts="MKV, .mp4 ,", min_size_mb=100)

    assert config.video_ext_set == {"mkv", "mp4"}
    assert config.min_size_bytes == 100 * 1024 * 1024


def test_dead_configs_removed() -> None:
    config = CloudStrmKitConfig()

    assert not hasattr(config, "media_types")
    assert not hasattr(config, "web_channel_enabled")
    assert not hasattr(config, "web_cookie")
    assert config.cooldown_seconds == 60
