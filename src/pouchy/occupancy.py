"""检测文件是否正被其他程序占用，以及当前平台能否完成检测。

三个平台各自适配：

- Windows：``CreateFileW`` 以独占共享方式打开，共享冲突或拒绝访问视为占用。
- Linux：扫描 ``/proc/<pid>/fd``，比较设备号与 inode。
- macOS：调用 ``lsof`` 查询打开该文件的进程。

无法检测时返回 ``UNKNOWN`` 而不是抛异常；上层按保守完成判定继续整理，并通过
``pouchy.occupancy`` 日志记录器与可见渠道说明降级。日志接入本地日志文件由后续
日志任务在该记录器上挂载处理器完成。
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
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
    """一次占用检测的结果；``UNKNOWN`` 时 ``detail`` 说明降级原因。"""

    state: OccupancyState
    detail: str = ""


FREE = OccupancyResult(OccupancyState.FREE)
BUSY = OccupancyResult(OccupancyState.BUSY)


def unknown(detail: str) -> OccupancyResult:
    return OccupancyResult(OccupancyState.UNKNOWN, detail)


class OccupancyDetector(Protocol):
    """平台占用检测器接口。"""

    def check(self, path: Path) -> OccupancyResult: ...


def degraded_notice(detail: str) -> str:
    """生成面向用户的降级说明。"""
    return (
        f"文件占用检测不可用（{detail}），已降级为保守完成判定："
        "临时后缀与 aria2 控制文件检查仍然生效，但无法感知其他程序占用文件"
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


class ProcfsOccupancyDetector:
    """Linux 通过 ``/proc/<pid>/fd`` 查找打开同一文件的进程。

    只能检查当前用户可读的进程目录；其他用户的进程会被跳过，属于该机制的可检测边界。
    """

    def __init__(self, proc_root: Path = Path("/proc")) -> None:
        self._proc_root = Path(proc_root)

    def check(self, path: Path) -> OccupancyResult:
        try:
            target = os.stat(path)
        except FileNotFoundError:
            return FREE
        self_directory = self._proc_root / "self" / "fd"
        try:
            with os.scandir(self_directory) as entries:
                next(entries, None)
        except OSError as exc:
            return unknown(f"无法读取 {self_directory}：{exc}")
        try:
            with os.scandir(self._proc_root) as entries:
                pid_names = sorted(entry.name for entry in entries if entry.name.isdigit())
        except OSError as exc:
            return unknown(f"无法读取 {self._proc_root}：{exc}")
        inspected = False
        for name in pid_names:
            try:
                with os.scandir(self._proc_root / name / "fd") as descriptors:
                    inspected = True
                    for descriptor in descriptors:
                        try:
                            info = os.stat(descriptor.path)
                        except OSError:
                            continue
                        if info.st_dev == target.st_dev and info.st_ino == target.st_ino:
                            return BUSY
            except OSError:
                # 其他用户或已退出进程的 fd 目录不可读，跳过继续检查其余进程。
                continue
        if not inspected:
            return unknown(f"无法读取 {self._proc_root} 中任何进程的文件描述符")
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
    """macOS 通过 ``lsof -t -- <文件>`` 查询；命令缺失、超时或异常时降级。"""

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
                [executable, "-t", os.path.abspath(os.fspath(path))],
                capture_output=True,
                text=True,
                timeout=self._timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return unknown(f"无法运行 lsof：{exc}")
        stdout = (completed.stdout or "").strip()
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


_default_detector: OccupancyDetector | None = None


def default_occupancy_detector() -> OccupancyDetector:
    """返回当前平台的默认检测器；进程内只选择一次。"""
    global _default_detector
    if _default_detector is None:
        _default_detector = detector_for_platform(sys.platform)
    return _default_detector
