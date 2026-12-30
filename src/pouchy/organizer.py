"""单次整理：把下载目录根目录的文件按类型归档。"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from pouchy.categories import classify_filename
from pouchy.config import CONFLICT_POLICIES, DEFAULT_CONFLICT_POLICY

ARIA2_SUFFIX = ".aria2"
# 常见未完成/临时后缀；文件本身带有这些后缀时不会被移动。
INCOMPLETE_SUFFIXES = frozenset({".part", ".crdownload", ".download", ".tmp", ARIA2_SUFFIX})

REASON_INCOMPLETE = "临时或未完成文件"
REASON_ARIA2 = "存在同名 .aria2 控制文件，可能尚未下载完成"
REASON_UNKNOWN = "无法识别的文件类型"
REASON_CATEGORY_BLOCKED = "分类文件夹的位置已被同名非文件夹项占用"
REASON_CONFLICT_SKIPPED = "目标位置已存在同名文件，按跳过策略保留原文件"
REASON_OVERWRITE_BLOCKED = "目标位置已存在同名文件夹，无法覆盖"
REASON_MOVE_FAILED_PREFIX = "移动失败："
REASON_MKDIR_FAILED_PREFIX = "无法创建分类文件夹："


@dataclass(frozen=True)
class MoveRecord:
    """一个被移动的文件及其新位置。"""

    source: Path
    destination: Path
    overwritten: bool = False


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


def organize_directory(
    root: Path, *, conflict_policy: str = DEFAULT_CONFLICT_POLICY
) -> OrganizeResult:
    """整理 ``root`` 根目录第一层的文件，不进入任何子文件夹。

    未完成/临时文件、带同名 ``.aria2`` 控制文件的文件、无法识别的文件留在原处；
    其余文件移入 ``root`` 下的分类文件夹。``conflict_policy`` 决定同名冲突的处理：
    ``rename``（默认）改名为 ``名称 (1).扩展名``，``overwrite`` 覆盖目标同名文件，
    ``skip`` 保留根目录原文件。非法策略在移动任何文件前抛出 ``ValueError``。
    """
    if conflict_policy not in CONFLICT_POLICIES:
        allowed = "、".join(CONFLICT_POLICIES)
        raise ValueError(f"冲突策略必须是 {allowed} 之一，当前为 {conflict_policy!r}")

    root = Path(root)
    if not root.is_dir():
        raise NotADirectoryError(str(root))

    moved: list[MoveRecord] = []
    skipped: list[SkipRecord] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if not entry.is_file():
            continue

        reason = _skip_reason(root, entry)
        if reason is not None:
            skipped.append(SkipRecord(path=entry, reason=reason))
            continue

        category = classify_filename(entry.name)
        if category is None:
            skipped.append(SkipRecord(path=entry, reason=REASON_UNKNOWN))
            continue

        category_dir = root / category
        if category_dir.exists() and not category_dir.is_dir():
            skipped.append(SkipRecord(path=entry, reason=REASON_CATEGORY_BLOCKED))
            continue

        try:
            category_dir.mkdir(exist_ok=True)
        except OSError as exc:
            skipped.append(SkipRecord(path=entry, reason=f"{REASON_MKDIR_FAILED_PREFIX}{exc}"))
            continue

        destination = category_dir / entry.name
        overwritten = False
        if destination.exists():
            if conflict_policy == "skip":
                skipped.append(SkipRecord(path=entry, reason=REASON_CONFLICT_SKIPPED))
                continue
            if conflict_policy == "overwrite":
                if destination.is_dir():
                    skipped.append(SkipRecord(path=entry, reason=REASON_OVERWRITE_BLOCKED))
                    continue
                overwritten = True
            else:
                destination = _free_destination(category_dir, entry.name)

        try:
            _move_file(entry, destination, overwrite=overwritten)
        except OSError as exc:
            reason = f"{REASON_MOVE_FAILED_PREFIX}{exc}"
            if not overwritten and entry.exists() and destination.exists():
                reason = _cleanup_failed_destination(destination, reason)
            skipped.append(SkipRecord(path=entry, reason=reason))
            continue

        moved.append(MoveRecord(source=entry, destination=destination, overwritten=overwritten))

    return OrganizeResult(root=root, moved=tuple(moved), skipped=tuple(skipped))


def _move_file(source: Path, destination: Path, *, overwrite: bool) -> None:
    if overwrite:
        # os.replace 原子替换目标文件，失败时不会先删掉已有目标文件。
        os.replace(source, destination)
    else:
        shutil.move(str(source), str(destination))


def _cleanup_failed_destination(destination: Path, reason: str) -> str:
    """移动失败但源文件仍在时，清掉目标处可能留下的副本，避免无提示的重复文件。"""
    if not (destination.is_file() or destination.is_symlink()):
        return reason
    try:
        destination.unlink()
    except OSError as exc:
        return f"{reason}；目标处残留文件清理失败：{exc}"
    return reason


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
