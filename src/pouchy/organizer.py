"""单次整理：把下载目录根目录的文件按类型归档。"""

from __future__ import annotations

import errno
import os
import shutil
import stat
import tempfile
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from pouchy import occupancy as occupancy_support
from pouchy.aria2 import Aria2ControlError
from pouchy.aria2 import read_control as read_aria2_control
from pouchy.config import CONFLICT_POLICIES, DEFAULT_CONFLICT_POLICY
from pouchy.rules import Rule, default_rules, find_rule

ARIA2_SUFFIX = ".aria2"
# 常见未完成/临时后缀；文件本身带有这些后缀时不会被移动。
INCOMPLETE_SUFFIXES = frozenset(
    {".part", ".partial", ".crdownload", ".opdownload", ".download", ".tmp", ARIA2_SUFFIX}
)

REASON_INCOMPLETE = "临时或未完成文件"
REASON_ARIA2 = "存在同名 .aria2 控制文件，可能尚未下载完成"
REASON_ARIA2_INCOMPLETE = "同名 .aria2 控制文件显示下载尚未完成，继续等待"
REASON_ARIA2_UNCONFIRMED = "存在同名 .aria2 控制文件，但无法确认文件空闲，已保守等待"
REASON_OCCUPIED = "文件正被其他程序占用，等待释放后再整理"
REASON_UNKNOWN = "无法识别的文件类型"
REASON_CONFLICT_SKIPPED = "目标位置已存在同名文件，按跳过策略保留原文件"
REASON_CONFLICT_SKIPPED_DIRECTORY = "目标位置已存在同名文件夹，按跳过策略保留原文件"
REASON_OVERWRITE_BLOCKED = "目标位置已存在同名文件夹，无法覆盖"
REASON_MOVE_FAILED_PREFIX = "移动失败："
_OVERWRITE_TEMP_PREFIX = ".pouchy-overwrite-"
_OVERWRITE_TEMP_SUFFIX = ".tmp"

# 常驻监控遇到这些原因时，文件只是暂时不能整理，下个静默期后继续重试。
RETRY_REASONS = frozenset(
    {
        REASON_INCOMPLETE,
        REASON_ARIA2,
        REASON_ARIA2_INCOMPLETE,
        REASON_ARIA2_UNCONFIRMED,
        REASON_OCCUPIED,
    }
)


class TargetDirectoryError(Exception):
    """目标目录无法创建、不可写或不能作为归档目标。"""


class RootDirectoryError(Exception):
    """待整理的目录无法读取。"""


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
    notices: tuple[str, ...] = ()

    @property
    def moved_count(self) -> int:
        return len(self.moved)

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)


@dataclass(frozen=True)
class FileAssessment:
    """单个根目录文件是否可整理的判定结果与需要告知用户的降级说明。"""

    reason: str | None = None
    notices: tuple[str, ...] = ()


def organize_directory(
    root: Path,
    *,
    conflict_policy: str = DEFAULT_CONFLICT_POLICY,
    rules: Sequence[Rule] | None = None,
    only: Collection[str] | None = None,
    occupancy: occupancy_support.OccupancyDetector | None = None,
) -> OrganizeResult:
    """整理 ``root`` 根目录第一层的文件，不进入任何子文件夹。

    ``rules`` 为按优先级排列的规则；``None`` 时使用内置默认规则。
    ``only`` 给出时只考虑根目录中文件名在其中的条目，其余条目完全忽略
    （不移动，也不计入结果），供常驻监控按已稳定的文件分批整理；
    ``None`` 时处理根目录中的全部条目。
    未完成/临时文件、aria2 控制文件显示尚未完成的文件、带 ``.aria2`` 控制文件但无法确认
    空闲的文件、正被其他程序占用的文件、没有命中任何规则的文件留在原处；其余文件按命中
    规则移入对应目标目录。
    ``occupancy`` 为 ``None`` 时使用当前平台的默认占用检测器，检测能力不可用时降级并把
    说明放进结果的 ``notices``。``conflict_policy`` 决定同名冲突的处理：
    ``rename``（默认）改名为 ``名称 (1).扩展名``，``overwrite`` 覆盖目标同名文件
    （同一文件系统原子替换；跨文件系统经目标目录临时文件安全替换），``skip`` 保留根目录
    原文件。非法策略在移动任何文件前抛出 ``ValueError``。

    移动前会先创建所有需要的目标目录并确认可写；任何目标目录无法准备时抛出
    :class:`TargetDirectoryError`，此时不移动任何文件。待整理的目录无法列举时抛出
    :class:`RootDirectoryError`，同样不移动任何文件。
    """
    if conflict_policy not in CONFLICT_POLICIES:
        allowed = "、".join(CONFLICT_POLICIES)
        raise ValueError(f"冲突策略必须是 {allowed} 之一，当前为 {conflict_policy!r}")
    only_names = None if only is None else frozenset(only)

    root = Path(root)
    try:
        root_is_dir = root.is_dir()
    except OSError as exc:
        raise RootDirectoryError(f"无法读取整理目录：{root}（{exc}）") from exc
    if not root_is_dir:
        raise NotADirectoryError(str(root))

    active_rules = default_rules() if rules is None else tuple(rules)
    moved: list[MoveRecord] = []
    skipped: list[SkipRecord] = []
    notices: list[str] = []
    candidates: list[tuple[Path, Path]] = []
    try:
        entries = sorted(root.iterdir(), key=lambda item: item.name)
    except OSError as exc:
        raise RootDirectoryError(f"无法读取整理目录：{root}（{exc}）") from exc
    try:
        with occupancy_support.occupancy_round():
            for entry in entries:
                if only_names is not None and entry.name not in only_names:
                    continue
                if not entry.is_file():
                    continue

                assessment = assess_file(root, entry, occupancy=occupancy)
                for notice in assessment.notices:
                    if notice not in notices:
                        notices.append(notice)
                if assessment.reason is not None:
                    skipped.append(SkipRecord(path=entry, reason=assessment.reason))
                    continue

                rule = find_rule(entry.name, active_rules)
                if rule is None:
                    skipped.append(SkipRecord(path=entry, reason=REASON_UNKNOWN))
                    continue
                candidates.append((entry, rule.target_directory(root)))
    except OSError as exc:
        raise RootDirectoryError(f"无法读取整理目录：{root}（{exc}）") from exc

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
            skipped.append(SkipRecord(path=entry, reason=f"{REASON_MOVE_FAILED_PREFIX}{exc}"))
            continue

        moved.append(MoveRecord(source=entry, destination=destination, overwritten=overwritten))

    return OrganizeResult(
        root=root, moved=tuple(moved), skipped=tuple(skipped), notices=tuple(notices)
    )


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
        try:
            # 同一文件系统：保持原有原子替换路径，失败时不会先删掉已有目标文件。
            _replace_file(source, destination)
        except OSError as exc:
            if not _is_cross_device_error(exc):
                raise
            _overwrite_across_devices(source, destination)
        return
    _move_without_overwrite(source, destination)


def _move_without_overwrite(source: Path, destination: Path) -> None:
    """不覆盖已有目标地移动文件；失败时只清理本次移动明确创建的副本。"""
    try:
        os.rename(source, destination)
        return
    except OSError as exc:
        if not _is_cross_device_error(exc):
            raise
    if source.is_symlink():
        _move_symlink_across_devices(source, destination)
        return
    try:
        descriptor = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
            0o666,
        )
    except FileExistsError as exc:
        raise OSError(exc.errno, f"目标位置已存在同名项，未覆盖：{destination}") from exc
    try:
        try:
            _copy_into_open_file(source, destination, descriptor)
        except OSError as exc:
            fingerprint = _file_fingerprint(descriptor)
            os.close(descriptor)
            descriptor = -1
            note = _remove_owned_destination(destination, fingerprint)
            if note:
                raise OSError(f"{exc}{note}") from exc
            raise
        fingerprint = _file_fingerprint(descriptor)
    finally:
        if descriptor != -1:
            os.close(descriptor)
    try:
        _unlink_file(source)
    except OSError as exc:
        note = _remove_owned_destination(destination, fingerprint)
        if note:
            raise OSError(f"{exc}{note}") from exc
        raise


def _move_symlink_across_devices(source: Path, destination: Path) -> None:
    """跨盘移动符号链接：保留链接本身，不复制链接指向的内容。"""
    link_target = os.readlink(source)
    try:
        os.symlink(link_target, destination)
    except FileExistsError as exc:
        raise OSError(exc.errno, f"目标位置已存在同名项，未覆盖：{destination}") from exc
    fingerprint = _path_fingerprint(os.lstat(destination))
    try:
        _unlink_file(source)
    except OSError as exc:
        note = _remove_owned_destination(destination, fingerprint, expect_symlink=True)
        if note:
            raise OSError(f"{exc}{note}") from exc
        raise


def _copy_into_open_file(source: Path, destination: Path, descriptor: int) -> None:
    """把源文件内容写入本次独占创建的目标文件，再复制元数据。"""
    with os.fdopen(descriptor, "wb", closefd=False) as target_file:
        with source.open("rb") as source_file:
            shutil.copyfileobj(source_file, target_file, 1024 * 1024)
        target_file.flush()
        os.fsync(target_file.fileno())
    shutil.copystat(source, destination)


def _file_fingerprint(descriptor: int) -> tuple[int, int, int, int]:
    # 不包含 st_ctime_ns：Windows 上关闭最后一个句柄会更新该时间，无法用于跨关闭比较。
    return _path_fingerprint(os.fstat(descriptor))


def _path_fingerprint(info: os.stat_result) -> tuple[int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _remove_owned_destination(
    destination: Path, fingerprint: tuple[int, int, int, int], *, expect_symlink: bool = False
) -> str:
    """只删除仍与本次创建的副本一致的目标；被替换或改写时保留并返回说明。"""
    try:
        current = os.lstat(destination)
    except FileNotFoundError:
        return ""
    except OSError as exc:
        return f"；目标处残留文件清理失败：{exc}"
    expected_kind = stat.S_ISLNK if expect_symlink else stat.S_ISREG
    if not expected_kind(current.st_mode):
        return "；目标处已存在非本次移动创建的同名项，未清理以避免误删"
    if _path_fingerprint(current) != fingerprint:
        return "；目标处已存在非本次移动创建的或已被其他进程改写的同名项，未清理以避免误删"
    try:
        _unlink_file(destination)
    except OSError as exc:
        return f"；目标处残留文件清理失败：{exc}"
    return ""


def _is_cross_device_error(exc: OSError) -> bool:
    return exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17


def _overwrite_across_devices(source: Path, destination: Path) -> None:
    """跨文件系统覆盖：在目标目录写临时副本，原子替换目标后再删除源文件。"""
    temp_path = _copy_to_target_temp(source, destination)
    try:
        _replace_file(temp_path, destination)
    except OSError as exc:
        cleanup_note = _remove_temp_after_failure(temp_path)
        raise OSError(
            exc.errno,
            f"跨文件系统覆盖失败：无法替换目标 {destination}：{_error_detail(exc)}{cleanup_note}",
        ) from exc
    try:
        _unlink_file(source)
    except OSError as exc:
        raise OSError(
            exc.errno,
            f"目标 {destination} 已更新为新内容，但删除源文件 {source} 失败："
            f"{_error_detail(exc)}；"
            "源文件仍在原处",
        ) from exc


def _copy_to_target_temp(source: Path, destination: Path) -> Path:
    try:
        descriptor, temp_name = tempfile.mkstemp(
            prefix=_OVERWRITE_TEMP_PREFIX,
            suffix=_OVERWRITE_TEMP_SUFFIX,
            dir=destination.parent,
        )
    except OSError as exc:
        raise OSError(
            exc.errno,
            f"跨文件系统覆盖失败：无法在目标目录创建临时文件：{_error_detail(exc)}",
        ) from exc
    temp_path = Path(temp_name)
    try:
        temp_file = os.fdopen(descriptor, "wb")
    except OSError as exc:
        try:
            os.close(descriptor)
        except OSError:
            pass
        cleanup_note = _remove_temp_after_failure(temp_path)
        raise OSError(
            exc.errno,
            f"跨文件系统覆盖失败：无法打开临时文件写入：{_error_detail(exc)}{cleanup_note}",
        ) from exc
    try:
        # 直接写入 mkstemp 返回的 fd，避免关闭后按路径重开的 TOCTOU 窗口。
        with temp_file, source.open("rb") as source_file:
            shutil.copyfileobj(source_file, temp_file, 1024 * 1024)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        shutil.copystat(source, temp_path)
    except OSError as exc:
        cleanup_note = _remove_temp_after_failure(temp_path)
        raise OSError(
            exc.errno,
            f"跨文件系统覆盖失败：复制源文件到临时文件失败：{_error_detail(exc)}{cleanup_note}",
        ) from exc
    return temp_path


def _error_detail(exc: OSError) -> str:
    return exc.strerror or str(exc)


def _clear_readonly(path: Path) -> int | None:
    """若文件只读，尝试临时去掉只读属性；返回原始权限位以便失败恢复。"""
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None
    if mode & stat.S_IWRITE:
        return None
    try:
        os.chmod(path, mode | stat.S_IWRITE)
    except OSError:
        return None
    return mode


def _restore_mode(path: Path, mode: int | None) -> None:
    if mode is None:
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _replace_file(source: Path, destination: Path) -> None:
    """原子替换文件；目标只读时先临时去掉只读属性，替换失败则恢复。"""
    original_mode: int | None = None
    if not destination.is_symlink() and destination.is_file():
        original_mode = _clear_readonly(destination)
    try:
        os.replace(source, destination)
    except OSError:
        if original_mode is not None and destination.is_file() and not destination.is_symlink():
            _restore_mode(destination, original_mode)
        raise


def _unlink_file(path: Path, *, missing_ok: bool = False) -> None:
    """删除文件；只读时先临时去掉只读属性，删除失败则恢复原权限。"""
    if missing_ok and not path.exists() and not path.is_symlink():
        return
    original_mode = None if path.is_symlink() else _clear_readonly(path)
    try:
        path.unlink()
    except OSError:
        if original_mode is not None and (path.exists() or path.is_symlink()):
            _restore_mode(path, original_mode)
        raise


def _remove_temp_after_failure(temp_path: Path) -> str:
    try:
        _unlink_file(temp_path, missing_ok=True)
    except OSError as exc:
        return f"；临时文件清理失败：{exc}（{temp_path}）"
    return ""


def assess_file(
    root: Path,
    entry: Path,
    *,
    occupancy: occupancy_support.OccupancyDetector | None = None,
) -> FileAssessment:
    """判断根目录条目当前是否可整理，并返回降级说明。

    这是单次整理与常驻监控共用的「是否可整理」判断：

    1. 带临时/未完成后缀时跳过；
    2. 文件正被其他程序占用时等待；
    3. 存在同名 ``.aria2`` 控制文件时，读取控制文件的 bitfield 与在途分片数量（并参考
       主文件实际大小与记录的总长度），只有全部分片已置位、在途分片为 0 才认为完成；
       控制文件无法读取或解析时按未完成保守处理；
    4. 占用检测不可用（``UNKNOWN``）或只看得到部分进程（``limited``）时：带 ``.aria2``
       控制文件的文件无法确认空闲，恢复保守行为继续等待并返回说明；其他文件按基础完成
       判定继续整理并返回降级说明。

    检查文件属性时的 ``OSError`` 由调用方处理（单次整理按目录不可读报错，
    常驻监控留待下次检查）。``occupancy`` 为 ``None`` 时使用当前平台默认检测器。
    """
    if entry.suffix.lower() in INCOMPLETE_SUFFIXES:
        return FileAssessment(REASON_INCOMPLETE)
    control = root / f"{entry.name}{ARIA2_SUFFIX}"
    control_exists = control.exists()
    aria2_reason: str | None = None
    if control_exists:
        try:
            progress = read_aria2_control(control)
        except (OSError, Aria2ControlError):
            aria2_reason = REASON_ARIA2
        else:
            if entry.stat().st_size < progress.total_length or not progress.completed:
                aria2_reason = REASON_ARIA2_INCOMPLETE
    detector = (
        occupancy if occupancy is not None else occupancy_support.default_occupancy_detector()
    )

    def probe() -> occupancy_support.OccupancyResult:
        try:
            return detector.check(entry)
        except Exception as exc:  # noqa: BLE001 - 占用检测是增强能力，任何失败都降级
            return occupancy_support.OccupancyResult(
                occupancy_support.OccupancyState.UNKNOWN, f"占用检测执行失败：{exc}"
            )

    current = occupancy_support.current_round()
    result = current.occupancy(detector, entry, probe) if current is not None else probe()
    if result.state is occupancy_support.OccupancyState.BUSY:
        return FileAssessment(REASON_OCCUPIED)
    if control_exists:
        if result.state is occupancy_support.OccupancyState.UNKNOWN:
            detail = result.detail or "原因未知"
            return FileAssessment(
                REASON_ARIA2_UNCONFIRMED, (occupancy_support.degraded_notice(detail),)
            )
        if result.limited:
            detail = result.detail or "存在无法检查的进程"
            return FileAssessment(
                REASON_ARIA2_UNCONFIRMED, (occupancy_support.limited_notice(detail),)
            )
        return FileAssessment(aria2_reason)
    if result.state is occupancy_support.OccupancyState.UNKNOWN:
        detail = result.detail or "原因未知"
        return FileAssessment(None, (occupancy_support.degraded_notice(detail),))
    return FileAssessment()


def incomplete_reason(
    root: Path,
    entry: Path,
    *,
    occupancy: occupancy_support.OccupancyDetector | None = None,
) -> str | None:
    """返回根目录条目当前不宜整理的原因；``None`` 表示通过完成与占用判定。"""
    return assess_file(root, entry, occupancy=occupancy).reason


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
