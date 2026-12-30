"""单次整理：把下载目录根目录的文件按类型归档。"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pouchy.config import CONFLICT_POLICIES, DEFAULT_CONFLICT_POLICY
from pouchy.rules import Rule, default_rules, find_rule

ARIA2_SUFFIX = ".aria2"
# 常见未完成/临时后缀；文件本身带有这些后缀时不会被移动。
INCOMPLETE_SUFFIXES = frozenset({".part", ".crdownload", ".download", ".tmp", ARIA2_SUFFIX})

REASON_INCOMPLETE = "临时或未完成文件"
REASON_ARIA2 = "存在同名 .aria2 控制文件，可能尚未下载完成"
REASON_UNKNOWN = "无法识别的文件类型"
REASON_CONFLICT_SKIPPED = "目标位置已存在同名文件，按跳过策略保留原文件"
REASON_CONFLICT_SKIPPED_DIRECTORY = "目标位置已存在同名文件夹，按跳过策略保留原文件"
REASON_OVERWRITE_BLOCKED = "目标位置已存在同名文件夹，无法覆盖"
REASON_MOVE_FAILED_PREFIX = "移动失败："


class TargetDirectoryError(Exception):
    """目标目录无法创建、不可写或不能作为归档目标。"""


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
    root: Path,
    *,
    conflict_policy: str = DEFAULT_CONFLICT_POLICY,
    rules: Sequence[Rule] | None = None,
) -> OrganizeResult:
    """整理 ``root`` 根目录第一层的文件，不进入任何子文件夹。

    ``rules`` 为按优先级排列的规则；``None`` 时使用内置默认规则。
    未完成/临时文件、带同名 ``.aria2`` 控制文件的文件、没有命中任何规则的文件留在原处；
    其余文件按命中规则移入对应目标目录。``conflict_policy`` 决定同名冲突的处理：
    ``rename``（默认）改名为 ``名称 (1).扩展名``，``overwrite`` 覆盖目标同名文件，
    ``skip`` 保留根目录原文件。非法策略在移动任何文件前抛出 ``ValueError``。

    移动前会先创建所有需要的目标目录并确认可写；任何目标目录无法准备时抛出
    :class:`TargetDirectoryError`，此时不移动任何文件。
    """
    if conflict_policy not in CONFLICT_POLICIES:
        allowed = "、".join(CONFLICT_POLICIES)
        raise ValueError(f"冲突策略必须是 {allowed} 之一，当前为 {conflict_policy!r}")

    root = Path(root)
    if not root.is_dir():
        raise NotADirectoryError(str(root))

    active_rules = default_rules() if rules is None else tuple(rules)
    moved: list[MoveRecord] = []
    skipped: list[SkipRecord] = []
    candidates: list[tuple[Path, Path]] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if not entry.is_file():
            continue

        reason = _incomplete_reason(root, entry)
        if reason is not None:
            skipped.append(SkipRecord(path=entry, reason=reason))
            continue

        rule = find_rule(entry.name, active_rules)
        if rule is None:
            skipped.append(SkipRecord(path=entry, reason=REASON_UNKNOWN))
            continue
        candidates.append((entry, rule.target_directory(root)))

    prepared: set[Path] = set()
    for _entry, target_dir in candidates:
        if target_dir in prepared:
            continue
        _prepare_target_directory(root, target_dir)
        prepared.add(target_dir)

    for entry, target_dir in candidates:
        destination = target_dir / entry.name
        overwritten = False
        if destination.exists():
            if conflict_policy == "skip":
                reason = (
                    REASON_CONFLICT_SKIPPED_DIRECTORY
                    if destination.is_dir()
                    else REASON_CONFLICT_SKIPPED
                )
                skipped.append(SkipRecord(path=entry, reason=reason))
                continue
            if conflict_policy == "overwrite":
                if destination.is_dir():
                    skipped.append(SkipRecord(path=entry, reason=REASON_OVERWRITE_BLOCKED))
                    continue
                overwritten = True
            else:
                destination = _free_destination(target_dir, entry.name)

        try:
            _move_file(entry, destination, overwrite=overwritten)
        except OSError as exc:
            reason = f"{REASON_MOVE_FAILED_PREFIX}{exc}"
            if not overwritten and entry.exists() and destination.exists():
                reason = _cleanup_failed_destination(entry, destination, reason)
            skipped.append(SkipRecord(path=entry, reason=reason))
            continue

        moved.append(MoveRecord(source=entry, destination=destination, overwritten=overwritten))

    return OrganizeResult(root=root, moved=tuple(moved), skipped=tuple(skipped))


def _prepare_target_directory(root: Path, target_dir: Path) -> None:
    if _same_path(target_dir, root):
        raise TargetDirectoryError(f"目标目录不能是下载目录本身：{target_dir}")
    if target_dir.exists() and not target_dir.is_dir():
        raise TargetDirectoryError(f"无法创建目标目录 {target_dir}：路径已被同名非文件夹项占用")
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise TargetDirectoryError(f"无法创建目标目录 {target_dir}：{exc}") from exc
    _check_directory_writable(target_dir)


def _check_directory_writable(directory: Path) -> None:
    try:
        descriptor, probe_name = tempfile.mkstemp(prefix=".pouchy-write-check-", dir=directory)
    except OSError as exc:
        raise TargetDirectoryError(f"目标目录不可写：{directory}（{exc}）") from exc
    os.close(descriptor)
    try:
        os.unlink(probe_name)
    except OSError as exc:
        raise TargetDirectoryError(
            f"目标目录不可写：{directory}（无法清理写入探测文件：{exc}）"
        ) from exc


def _same_path(left: Path, right: Path) -> bool:
    left_key = os.path.normcase(os.path.realpath(os.fspath(left)))
    right_key = os.path.normcase(os.path.realpath(os.fspath(right)))
    return left_key == right_key


def _move_file(source: Path, destination: Path, *, overwrite: bool) -> None:
    if overwrite:
        # os.replace 原子替换目标文件，失败时不会先删掉已有目标文件。
        os.replace(source, destination)
    else:
        shutil.move(str(source), str(destination))


def _cleanup_failed_destination(source: Path, destination: Path, reason: str) -> str:
    """移动失败但源文件仍在时，只清掉内容与源文件一致的目标副本，避免无提示重复或误删。"""
    if destination.is_symlink() or not destination.is_file():
        if destination.is_symlink():
            return f"{reason}；目标处已存在非本次移动创建的同名项，未清理以避免误删"
        return reason
    if not _same_file_content(source, destination):
        return f"{reason}；目标处已存在与源文件内容不同的同名项，未清理以避免误删并发写入的文件"
    try:
        destination.unlink()
    except OSError as exc:
        return f"{reason}；目标处残留文件清理失败：{exc}"
    return reason


def _same_file_content(left: Path, right: Path) -> bool:
    try:
        if left.stat().st_size != right.stat().st_size:
            return False
        with left.open("rb") as left_file, right.open("rb") as right_file:
            while True:
                left_chunk = left_file.read(1024 * 1024)
                right_chunk = right_file.read(1024 * 1024)
                if left_chunk != right_chunk:
                    return False
                if not left_chunk:
                    return True
    except OSError:
        return False


def _incomplete_reason(root: Path, entry: Path) -> str | None:
    if entry.suffix.lower() in INCOMPLETE_SUFFIXES:
        return REASON_INCOMPLETE
    if (root / f"{entry.name}{ARIA2_SUFFIX}").exists():
        return REASON_ARIA2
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
