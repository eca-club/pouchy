"""内置分类规则：把扩展名映射到分类文件夹。"""

from __future__ import annotations

from pathlib import Path

# 分类文件夹名 -> 归入该分类的扩展名（均为小写，带前导点）。
CATEGORY_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "文档": (
        ".pdf",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".txt",
        ".md",
        ".rtf",
        ".odt",
        ".ods",
        ".odp",
        ".csv",
        ".epub",
        ".mobi",
        ".azw3",
    ),
    "图片": (
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".bmp",
        ".webp",
        ".tif",
        ".tiff",
        ".svg",
        ".heic",
        ".heif",
        ".ico",
        ".raw",
        ".psd",
    ),
    "视频": (
        ".mp4",
        ".mkv",
        ".avi",
        ".mov",
        ".wmv",
        ".flv",
        ".webm",
        ".m4v",
        ".mpg",
        ".mpeg",
        ".3gp",
        ".rmvb",
        ".m2ts",
    ),
    "音频": (
        ".mp3",
        ".wav",
        ".flac",
        ".aac",
        ".ogg",
        ".m4a",
        ".wma",
        ".opus",
        ".aiff",
        ".ape",
    ),
    "压缩包": (
        ".zip",
        ".rar",
        ".7z",
        ".tar",
        ".gz",
        ".bz2",
        ".xz",
        ".tgz",
        ".tbz2",
        ".txz",
    ),
}

_EXTENSION_TO_CATEGORY: dict[str, str] = {
    extension: category
    for category, extensions in CATEGORY_EXTENSIONS.items()
    for extension in extensions
}


def classify_filename(filename: str) -> str | None:
    """返回文件名对应的分类文件夹名；无法识别时返回 None。

    只按最后一个扩展名判断，不区分大小写；无扩展名或隐藏文件（如 ``.gitignore``）返回 None。
    """
    suffix = Path(filename).suffix.lower()
    if not suffix:
        return None
    return _EXTENSION_TO_CATEGORY.get(suffix)
