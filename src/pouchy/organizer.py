"""单次整理：把下载目录根目录的文件按类型归档。"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from pouchy.categories import classify_filename

ARIA2_SUFFIX = ".aria2"
# 常见未完成/临时后缀；文件本身带有这些后缀时不会被移动。
INCOMPLETE_SUFFIXES = frozenset({".part", ".crdownload", ".download", ".tmp", ARIA2_SUFFIX})

REASON_INCOMPLETE = "临时或未完成文件"
REASON_ARIA2 = "存在同名 .aria2 控制文件，可能尚未下载完成"
REASON_UNKNOWN = "无法识别的文件类型"
REASON_CATEGORY_BLOCKED = "分类文件夹的位置已被同名非文件夹项占用"


@dataclass(frozen=True)
class MoveRecord:
    """一个被移动的文件及其新位置。"""

    source: Path
    destination: Path


@dataclass(frozen=True)
class SkipRecord:
    """一个留在原处的文件及跳过原因。"""

    path: Path
    reason: str


@dataclass(frozen=True)
class OrganizeResult:
    """一次整理的完整结果。"""

    root: Path
    moved: tuple[MoveRecord, ...] = ()
    skipped: tuple[SkipRecord, ...] = ()

    @property
    def moved_count(self) -> int:
        return len(self.moved)

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)


def organize_directory(root: Path) -> OrganizeResult:
    """整理 ``root`` 根目录第一层的文件，不进入任何子文件夹。

    未完成/临时文件、带同名 ``.aria2`` 控制文件的文件、无法识别的文件留在原处；
    其余文件移入 ``root`` 下的分类文件夹，同名冲突时改名为 ``名称 (1).扩展名``。
    """
    root = Path(root)
    if not root.is_dir():
        raise NotADirectoryError(str(root))

    moved: list[MoveRecord] = []
    skipped: list[SkipRecord] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if not entry.is_file():
            continue

        reason = _skip_reason(root, entry)
        if reason is None:
            category = classify_filename(entry.name)
            if category is None:
                reason = REASON_UNKNOWN
            else:
                category_dir = root / category
                if category_dir.exists() and not category_dir.is_dir():
                    reason = REASON_CATEGORY_BLOCKED
                else:
                    category_dir.mkdir(exist_ok=True)
                    destination = _free_destination(category_dir, entry.name)
                    shutil.move(str(entry), str(destination))
                    moved.append(MoveRecord(source=entry, destination=destination))
                    continue

        skipped.append(SkipRecord(path=entry, reason=reason))

    return OrganizeResult(root=root, moved=tuple(moved), skipped=tuple(skipped))


def _skip_reason(root: Path, entry: Path) -> str | None:
    if entry.suffix.lower() in INCOMPLETE_SUFFIXES:
        return REASON_INCOMPLETE
    if (root / f"{entry.name}{ARIA2_SUFFIX}").exists():
        return REASON_ARIA2
    if classify_filename(entry.name) is None:
        return REASON_UNKNOWN
    return None


def _free_destination(directory: Path, filename: str) -> Path:
    """返回 ``directory`` 下不与已有项冲突的目标路径。"""
    candidate = directory / filename
    if not candidate.exists():
        return candidate

    stem = candidate.stem
    suffix = candidate.suffix
    index = 1
    while True:
        candidate = directory / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
        index += 1
