"""STRM 路径映射、签名与文件写入测试。"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from cloudstrmkit.strm import (
    PathMapper,
    StrmContentBuilder,
    remove_strm,
    write_strm,
)


def test_path_mapper_uses_longest_prefix() -> None:
    mapper = PathMapper(
        "/movie => /strm/movie\n"
        "/tv => /strm/tv\n"
        "/movie/电影 => /special/movies"
    )

    assert mapper.map("/movie/电影/流浪地球.mkv") == Path("/special/movies/流浪地球.mkv")
    assert mapper.map("/tv/电视剧/仙逆/e01.mkv") == Path("/strm/tv/电视剧/仙逆/e01.mkv")


def test_path_mapper_returns_none_when_unmapped() -> None:
    mapper = PathMapper("/movie => /strm/movie")

    assert mapper.map("/other/a.mkv") is None
    assert mapper.map("") is None


def test_path_mapper_skips_invalid_lines() -> None:
    mapper = PathMapper("# 注释\n\nbad-line\n/movie=>/strm/movie")

    assert mapper.map("/movie/a.mkv") == Path("/strm/movie/a.mkv")


def test_builder_builds_path_style_url_and_verifies() -> None:
    builder = StrmContentBuilder("http://mp.local:3001", "secret", "CloudStrmKit")
    expires = 1_800_000_000

    url = builder.build_url("abc12345", expires_at=expires)

    assert url == (
        f"http://mp.local:3001/api/v1/plugin/CloudStrmKit/play/abc12345/{expires}/"
        f"{builder.sign('abc12345', expires)}"
    )
    assert builder.verify("abc12345", expires, builder.sign("abc12345", expires))
    assert not builder.verify("abc12345", expires, "0" * 32)
    assert not builder.verify("other", expires, builder.sign("abc12345", expires))


def test_builder_default_expiry_about_one_year() -> None:
    builder = StrmContentBuilder("http://mp.local:3001", "secret", "CloudStrmKit")
    url = builder.build_url("abc12345")

    expires = int(url.split("/")[-2])
    assert 364 * 86400 <= expires - int(time.time()) <= 366 * 86400


def test_write_and_remove_strm(tmp_path: Path) -> None:
    target = tmp_path / "movie" / "demo.strm"
    write_strm(target, "http://example/play/1/2/3")

    assert target.read_text(encoding="utf-8").strip() == "http://example/play/1/2/3"
    assert remove_strm(target) is True
    assert not target.exists()
    # 幂等：重复删除返回 True（不存在也算成功）
    assert remove_strm(target) is True


def test_write_strm_is_atomic_replacement(tmp_path: Path) -> None:
    target = tmp_path / "demo.strm"
    write_strm(target, "old")
    write_strm(target, "new")

    assert target.read_text(encoding="utf-8").strip() == "new"
    assert not list(tmp_path.glob("*.tmp"))
