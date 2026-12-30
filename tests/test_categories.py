"""内置分类规则的单元测试。"""

from __future__ import annotations

import pytest

from pouchy.categories import CATEGORY_EXTENSIONS, classify_filename


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("report.pdf", "文档"),
        ("notes.TXT", "文档"),
        ("slides.pptx", "文档"),
        ("photo.jpg", "图片"),
        ("screenshot.PNG", "图片"),
        ("movie.mp4", "视频"),
        ("clip.MOV", "视频"),
        ("song.mp3", "音频"),
        ("voice.flac", "音频"),
        ("archive.zip", "压缩包"),
        ("backup.tar.gz", "压缩包"),
        ("bundle.7z", "压缩包"),
        ("photo.final.JPEG", "图片"),
    ],
)
def test_classify_common_files(filename: str, expected: str) -> None:
    assert classify_filename(filename) == expected


@pytest.mark.parametrize(
    "filename",
    ["README", "no_extension", ".gitignore", ".pdf", "data.unknownext", "file."],
)
def test_unknown_or_no_extension_is_not_classified(filename: str) -> None:
    assert classify_filename(filename) is None


def test_every_registered_extension_is_lowercase_and_maps_back_to_its_category() -> None:
    for category, extensions in CATEGORY_EXTENSIONS.items():
        assert category
        for extension in extensions:
            assert extension == extension.lower()
            assert extension.startswith(".")
            assert classify_filename(f"sample{extension}") == category
