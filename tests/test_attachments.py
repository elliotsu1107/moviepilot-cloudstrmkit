"""附属文件白名单与相关性判定测试。"""

from __future__ import annotations

from cloudstrmkit.attachments import _is_common_attachment, _is_related_to_video


def test_common_attachment_names() -> None:
    for name in ("poster.jpg", "fanart.jpg", "tvshow.nfo", "season.nfo", "season01.nfo", "logo.png"):
        assert _is_common_attachment(name) is True


def test_related_by_stem_and_prefix() -> None:
    assert _is_related_to_video("Movie.2024.nfo", "Movie.2024") is True
    assert _is_related_to_video("Movie.2024.zh-CN.srt", "Movie.2024") is True
    assert _is_related_to_video("Movie.2024-poster.jpg", "Movie.2024") is True


def test_unrelated_attachment() -> None:
    assert _is_related_to_video("other.nfo", "Movie.2024") is False
    assert _is_related_to_video("sample.srt", "Movie.2024") is False
