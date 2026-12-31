"""检测文件是否正被其他程序占用，以及当前平台能否确认文件空闲。

三个平台各自适配：

- Windows：``CreateFileW`` 以独占共享方式打开，共享冲突或拒绝访问视为占用。
- Linux：扫描 ``/proc/<pid>/fd``，比较设备号与 inode；无法读取其他用户的进程目录、
  ``/proc`` 以 ``hidepid`` 挂载或没有可检查的进程时，结果只表示「可见范围内未发现占用」，
  通过 ``limited`` 标明不能确认空闲。
- macOS：调用 ``lsof -t -- <绝对路径>`` 查询打开该文件的进程。

无法检测时返回 ``UNKNOWN`` 而不是抛异常；上层按保守完成判定继续整理，并通过
``pouchy.occupancy`` 日志记录器与可见渠道说明降级。日志接入本地日志文件由后续
日志任务在该记录器上挂载处理器完成。

``occupancy_round`` 提供一轮判定的复用范围：同一文件在同一轮内不重复探测，
Linux 每轮只扫描一次 ``/proc`` 并对多个文件复用该快照。
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol

LOGGER_NAME = "pouchy.occupancy"
logger = logging.getLogger(LOGGER_NAME)


class OccupancyState(Enum):
    """文件占用检测结果。"""

    FREE = "free"
    BUSY = "busy"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class OccupancyResult:
    """一次占用检测的结果。

    ``UNKNOWN`` 时 ``detail`` 说明降级原因。``FREE`` 且 ``limited`` 为真时，表示只检查了
    可见范围内的进程、没有发现占用，但无法确认文件空闲（例如 Linux 的异用户进程或
    ``hidepid``）。``BUSY`` 表示确实发现了占用或无法安全打开文件。
    """

    state: OccupancyState
    detail: str = ""
    limited: bool = False


FREE = OccupancyResult(OccupancyState.FREE)
BUSY = OccupancyResult(OccupancyState.BUSY)


def unknown(detail: str) -> OccupancyResult:
    return OccupancyResult(OccupancyState.UNKNOWN, detail)


def limbo(detail: str) -> OccupancyResult:
    """可见范围内未发现占用，但检测不完整、无法确认空闲。"""
    return OccupancyResult(OccupancyState.FREE, detail, limited=True)


class OccupancyDetector(Protocol):
    """平台占用检测器接口。"""

    def check(self, path: Path) -> OccupancyResult: ...


def degraded_notice(detail: str) -> str:
    """占用检测不可用时的降级说明。"""
    return (
        f"文件占用检测不可用（{detail}），已降级：临时后缀仍按未完成跳过；"
        "带 .aria2 控制文件的文件无法确认空闲，将按未完成保守等待，"
        "其他文件按基础完成判定继续整理"
    )


def limited_notice(detail: str) -> str:
    """占用检测范围受限、无法确认空闲时的说明。"""
    return (
        f"文件占用检测不完整（{detail}），无法确认文件是否空闲："
        "带 .aria2 控制文件的文件将按未完成保守等待，其他文件按基础完成判定继续整理"
    )


_WINDOWS_BUSY_ERRORS = frozenset({5, 32, 33})
_WINDOWS_MISSING_ERRORS = frozenset({2, 3})


def _windows_try_open_exclusive(path: Path) -> int:
    """尝试以不共享方式打开文件；返回 0 表示打开成功（未发现其他句柄），否则返回 Win32 错误码。"""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    handle = create_file(
        str(path),
        0x80000000,  # GENERIC_READ
        0,  # 不共享：其他句柄仍打开该文件时返回共享冲突
        None,
        3,  # OPEN_EXISTING
        0x80,  # FILE_ATTRIBUTE_NORMAL
        None,
    )
    invalid_handle = ctypes.c_void_p(-1).value
    if handle is None or handle == invalid_handle:
        return int(ctypes.get_last_error())
    kernel32.CloseHandle(handle)
    return 0


class WindowsOccupancyDetector:
    """Windows 独占打开探测；共享冲突、锁冲突与拒绝访问都按占用处理。"""

    def __init__(self, probe: Callable[[Path], int] = _windows_try_open_exclusive) -> None:
        self._probe = probe

    def check(self, path: Path) -> OccupancyResult:
        try:
            error = self._probe(Path(path))
        except Exception as exc:  # noqa: BLE001 - 检测能力异常一律降级
            return unknown(f"Windows 占用检测调用失败：{exc}")
        if error == 0:
            return FREE
        if error in _WINDOWS_BUSY_ERRORS:
            return BUSY
        if error in _WINDOWS_MISSING_ERRORS:
            return FREE
        return unknown(f"Windows CreateFileW 返回错误码 {error}")


@dataclass(frozen=True)
class _ProcSnapshot:
    inodes: frozenset[tuple[int, int]]
    readable_processes: int
    unreadable_processes: int
    error: str | None = None
    hidepid: str | None = None


class ProcfsOccupancyDetector:
    """Linux 通过 ``/proc/<pid>/fd`` 查找打开同一文件的进程。

    只能检查当前用户可读的进程目录。遇到不可读的进程目录或 ``hidepid`` 挂载时，
    未发现占用不能证明文件空闲，结果会带上 ``limited=True``；完全读不到 ``/proc``
    或没有任何可检查的进程时返回 ``UNKNOWN``。
    """

    def __init__(self, proc_root: Path = Path("/proc")) -> None:
        self._proc_root = Path(proc_root)

    def _hidepid_setting(self) -> str | None:
        mounts = self._proc_root / "mounts"
        try:
            with open(mounts, encoding="utf-8", errors="replace") as stream:
                for _ in range(4096):
                    line = stream.readline()
                    if not line:
                        break
                    parts = line.split()
                    if len(parts) < 4 or parts[2] != "proc":
                        continue
                    for option in parts[3].split(","):
                        if option.startswith("hidepid="):
                            value = option.split("=", 1)[1]
                            if value not in ("0", "off"):
                                return value
        except OSError:
            return None
        return None

    def _scan(self) -> _ProcSnapshot:
        self_directory = self._proc_root / "self" / "fd"
        try:
            with os.scandir(self_directory) as entries:
                next(entries, None)
        except OSError as exc:
            return _ProcSnapshot(frozenset(), 0, 0, f"无法读取 {self_directory}：{exc}")
        try:
            with os.scandir(self._proc_root) as entries:
                pid_names = sorted(entry.name for entry in entries if entry.name.isdigit())
        except OSError as exc:
            return _ProcSnapshot(frozenset(), 0, 0, f"无法读取 {self._proc_root}：{exc}")
        inodes: set[tuple[int, int]] = set()
        readable = 0
        unreadable = 0
        for name in pid_names:
            try:
                with os.scandir(self._proc_root / name / "fd") as descriptors:
                    readable += 1
                    for descriptor in descriptors:
                        try:
                            info = os.stat(descriptor.path)
                        except OSError:
                            continue
                        inodes.add((info.st_dev, info.st_ino))
            except OSError:
                unreadable += 1
        return _ProcSnapshot(
            inodes=frozenset(inodes),
            readable_processes=readable,
            unreadable_processes=unreadable,
            hidepid=self._hidepid_setting(),
        )

    def check(self, path: Path) -> OccupancyResult:
        try:
            target = os.stat(path)
        except FileNotFoundError:
            return FREE
        current = current_round()
        snapshot = (
            current.proc_snapshot(self._proc_root, self._scan)
            if current is not None
            else self._scan()
        )
        if snapshot.error is not None:
            return unknown(snapshot.error)
        if snapshot.readable_processes == 0:
            return unknown(f"无法读取 {self._proc_root} 中任何进程的文件描述符")
        if (target.st_dev, target.st_ino) in snapshot.inodes:
            return BUSY
        reasons: list[str] = []
        if snapshot.hidepid is not None:
            reasons.append(f"{self._proc_root} 以 hidepid={snapshot.hidepid} 挂载")
        if snapshot.unreadable_processes:
            reasons.append(
                f"{snapshot.unreadable_processes} 个进程的文件描述符不可读"
                "（可能属于其他用户或受限进程）"
            )
        if reasons:
            return limbo("；".join(reasons))
        return FREE


def _find_lsof() -> str | None:
    found = shutil.which("lsof")
    if found is not None:
        return found
    macos_default = Path("/usr/sbin/lsof")
    if macos_default.is_file():
        return str(macos_default)
    return None


class LsofOccupancyDetector:
    """macOS 通过 ``lsof -t -- <绝对路径>`` 查询；命令缺失、stderr 非空、超时或异常时降级。"""

    def __init__(
        self,
        lsof: str | None = None,
        *,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        timeout: float = 5.0,
    ) -> None:
        self._lsof = lsof
        self._runner = runner
        self._timeout = timeout

    def check(self, path: Path) -> OccupancyResult:
        executable = self._lsof if self._lsof is not None else _find_lsof()
        if not executable:
            return unknown("未找到 lsof 命令")
        try:
            completed = self._runner(
                [executable, "-t", "--", os.path.abspath(os.fspath(path))],
                capture_output=True,
                text=True,
                timeout=self._timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return unknown(f"无法运行 lsof：{exc}")
        stdout = (completed.stdout or "").strip()
        stderr = (completed.stderr or "").strip()
        if stderr:
            return unknown(f"lsof 输出错误信息：{stderr[:200]}")
        if completed.returncode == 0 and stdout:
            return BUSY
        if completed.returncode in (0, 1) and not stdout:
            return FREE
        return unknown(f"lsof 返回异常（退出码 {completed.returncode}）")


class UnavailableOccupancyDetector:
    """当前平台不支持占用检测时的降级实现。"""

    def __init__(self, detail: str) -> None:
        self._detail = detail

    def check(self, path: Path) -> OccupancyResult:
        return unknown(self._detail)


def detector_for_platform(platform: str) -> OccupancyDetector:
    """按平台标识选择检测器；不支持的系统返回总是降级的检测器。"""
    if platform == "win32":
        return WindowsOccupancyDetector()
    if platform.startswith("linux"):
        return ProcfsOccupancyDetector()
    if platform == "darwin":
        return LsofOccupancyDetector()
    return UnavailableOccupancyDetector(f"当前平台 {platform} 不支持文件占用检测")


@dataclass(frozen=True)
class _CachedOccupancy:
    fingerprint: tuple[int, int, int, int]
    result: OccupancyResult


class OccupancyRound:
    """一轮判定内的复用缓存：同一文件不重复探测，Linux ``/proc`` 快照只扫描一次。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc_snapshots: dict[str, _ProcSnapshot] = {}
        self._occupancy: dict[tuple[int, str], _CachedOccupancy] = {}

    def proc_snapshot(self, proc_root: Path, scan: Callable[[], _ProcSnapshot]) -> _ProcSnapshot:
        key = os.path.normcase(os.path.abspath(os.fspath(proc_root)))
        with self._lock:
            cached = self._proc_snapshots.get(key)
        if cached is not None:
            return cached
        snapshot = scan()
        with self._lock:
            return self._proc_snapshots.setdefault(key, snapshot)

    def occupancy(
        self,
        detector: OccupancyDetector,
        path: Path,
        probe: Callable[[], OccupancyResult],
    ) -> OccupancyResult:
        try:
            info = os.stat(path)
        except OSError:
            return probe()
        fingerprint = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        key = (id(detector), os.path.normcase(os.path.abspath(os.fspath(path))))
        with self._lock:
            cached = self._occupancy.get(key)
        if cached is not None and cached.fingerprint == fingerprint:
            return cached.result
        result = probe()
        with self._lock:
            self._occupancy[key] = _CachedOccupancy(fingerprint, result)
        return result


_round_state = threading.local()


def current_round() -> OccupancyRound | None:
    """返回当前线程正在使用的判定轮次；不在轮次内时返回 ``None``。"""
    return getattr(_round_state, "current", None)


@contextmanager
def occupancy_round(*, fresh: bool = False) -> Iterator[OccupancyRound]:
    """建立（或复用）一轮判定范围。

    嵌套调用默认复用外层轮次，使 ``_unchanged`` 与随后的整理共享同一次探测；
    ``fresh=True`` 强制新开一轮（常驻监控每轮扫描、每个后台整理任务各自开启）。
    """
    current = getattr(_round_state, "current", None)
    if current is not None and not fresh:
        yield current
        return
    round_ = OccupancyRound()
    _round_state.current = round_
    try:
        yield round_
    finally:
        _round_state.current = current


_default_detector: OccupancyDetector | None = None


def default_occupancy_detector() -> OccupancyDetector:
    """返回当前平台的默认检测器；进程内只选择一次。"""
    global _default_detector
    if _default_detector is None:
        _default_detector = detector_for_platform(sys.platform)
    return _default_detector
