"""文件占用检测测试：三平台适配器判定逻辑与降级路径（模拟 + 当前平台真实探测）。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from pouchy import occupancy
from pouchy.occupancy import (
    BUSY,
    FREE,
    LsofOccupancyDetector,
    OccupancyResult,
    OccupancyState,
    ProcfsOccupancyDetector,
    UnavailableOccupancyDetector,
    WindowsOccupancyDetector,
    default_occupancy_detector,
    degraded_notice,
    detector_for_platform,
    limited_notice,
    occupancy_round,
)

# ---------- Windows ----------


def test_windows_detector_reports_free_when_probe_succeeds() -> None:
    detector = WindowsOccupancyDetector(probe=lambda path: 0)
    assert detector.check(Path("video.mp4")) == FREE


@pytest.mark.parametrize("error", [5, 32, 33])
def test_windows_detector_reports_busy_for_share_lock_and_access_errors(error: int) -> None:
    detector = WindowsOccupancyDetector(probe=lambda path: error)
    assert detector.check(Path("video.mp4")) == BUSY


@pytest.mark.parametrize("error", [2, 3])
def test_windows_detector_reports_free_for_vanished_file(error: int) -> None:
    detector = WindowsOccupancyDetector(probe=lambda path: error)
    assert detector.check(Path("video.mp4")) == FREE


def test_windows_detector_degrades_on_unexpected_error_code() -> None:
    detector = WindowsOccupancyDetector(probe=lambda path: 1234)
    result = detector.check(Path("video.mp4"))
    assert result.state is OccupancyState.UNKNOWN
    assert "1234" in result.detail


def test_windows_detector_degrades_when_probe_raises() -> None:
    def failing_probe(path: Path) -> int:
        raise OSError("kernel32 不可用")

    detector = WindowsOccupancyDetector(probe=failing_probe)
    result = detector.check(Path("video.mp4"))
    assert result.state is OccupancyState.UNKNOWN
    assert "kernel32 不可用" in result.detail


def test_windows_detector_passes_path_to_probe() -> None:
    seen: list[Path] = []

    def probe(path: Path) -> int:
        seen.append(path)
        return 0

    WindowsOccupancyDetector(probe=probe).check(Path("a.pdf"))
    assert seen == [Path("a.pdf")]


@pytest.mark.skipif(sys.platform != "win32", reason="仅 Windows 调用真实 CreateFileW")
def test_windows_real_open_handle_is_busy_until_closed(tmp_path: Path) -> None:
    target = tmp_path / "locked.pdf"
    target.write_text("data", encoding="utf-8")
    detector = WindowsOccupancyDetector()
    assert detector.check(target) == FREE
    with target.open("rb"):
        assert detector.check(target) == BUSY
    assert detector.check(target) == FREE


# ---------- Linux /proc ----------


def _fake_proc(tmp_path: Path) -> Path:
    proc = tmp_path / "proc"
    (proc / "self" / "fd").mkdir(parents=True)
    return proc


def test_procfs_detects_busy_by_device_and_inode_until_link_removed(tmp_path: Path) -> None:
    proc = _fake_proc(tmp_path)
    target = tmp_path / "target.pdf"
    other = tmp_path / "other.pdf"
    target.write_text("target", encoding="utf-8")
    other.write_text("other", encoding="utf-8")
    fd_dir = proc / "123" / "fd"
    fd_dir.mkdir(parents=True)
    os.link(other, fd_dir / "4")
    detector = ProcfsOccupancyDetector(proc)

    assert detector.check(target) == FREE

    held = fd_dir / "5"
    os.link(target, held)
    assert detector.check(target) == BUSY

    held.unlink()
    assert detector.check(target) == FREE


def test_procfs_skips_unreadable_process_and_still_inspects_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = _fake_proc(tmp_path)
    target = tmp_path / "target.pdf"
    target.write_text("target", encoding="utf-8")
    unreadable = proc / "100" / "fd"
    unreadable.mkdir(parents=True)
    readable = proc / "200" / "fd"
    readable.mkdir(parents=True)
    real_scandir = os.scandir

    def guarded_scandir(path: object) -> object:
        if Path(path) == unreadable:
            raise PermissionError("拒绝访问")
        return real_scandir(path)

    monkeypatch.setattr("pouchy.occupancy.os.scandir", guarded_scandir)
    detector = ProcfsOccupancyDetector(proc)

    limited = detector.check(target)
    assert limited.state is OccupancyState.FREE
    assert limited.limited is True
    assert "1 个进程" in limited.detail
    os.link(target, readable / "7")
    assert detector.check(target) == BUSY


def test_procfs_degrades_when_proc_or_self_fd_is_unavailable(tmp_path: Path) -> None:
    target = tmp_path / "target.pdf"
    target.write_text("target", encoding="utf-8")
    missing = ProcfsOccupancyDetector(tmp_path / "missing-proc").check(target)
    assert missing.state is OccupancyState.UNKNOWN
    assert "missing-proc" in missing.detail

    proc = _fake_proc(tmp_path)
    no_processes = ProcfsOccupancyDetector(proc).check(target)
    assert no_processes.state is OccupancyState.UNKNOWN
    assert "任何进程" in no_processes.detail


def test_procfs_reports_free_for_vanished_target(tmp_path: Path) -> None:
    proc = _fake_proc(tmp_path)
    (proc / "123" / "fd").mkdir(parents=True)
    assert ProcfsOccupancyDetector(proc).check(tmp_path / "gone.pdf") == FREE


def test_procfs_marks_limited_when_hidepid_mount_hides_processes(tmp_path: Path) -> None:
    proc = _fake_proc(tmp_path)
    (proc / "123" / "fd").mkdir(parents=True)
    (proc / "mounts").write_text("proc /proc proc rw,nosuid,hidepid=2 0 0\n", encoding="utf-8")
    target = tmp_path / "target.pdf"
    target.write_text("target", encoding="utf-8")

    result = ProcfsOccupancyDetector(proc).check(target)

    assert result.state is OccupancyState.FREE
    assert result.limited is True
    assert "hidepid=2" in result.detail


def test_procfs_does_not_mark_hidepid_zero_or_missing_mount_as_limited(tmp_path: Path) -> None:
    proc = _fake_proc(tmp_path)
    (proc / "123" / "fd").mkdir(parents=True)
    (proc / "mounts").write_text("proc /proc proc rw,hidepid=0 0 0\n", encoding="utf-8")
    target = tmp_path / "target.pdf"
    target.write_text("target", encoding="utf-8")
    detector = ProcfsOccupancyDetector(proc)

    assert detector.check(target) == FREE
    (proc / "mounts").unlink()
    assert detector.check(target) == FREE


def test_procfs_degrades_when_mounts_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = _fake_proc(tmp_path)
    (proc / "123" / "fd").mkdir(parents=True)
    target = tmp_path / "target.pdf"
    target.write_text("target", encoding="utf-8")
    detector = ProcfsOccupancyDetector(proc)
    real_open = open

    def failing_open(file: object, mode: str = "r", *args: object, **kwargs: object) -> object:
        if Path(file) == proc / "mounts":
            raise PermissionError("拒绝读取挂载信息")
        return real_open(file, mode, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr("builtins.open", failing_open)
    assert detector.check(target) == FREE


def test_occupancy_round_scans_proc_once_for_multiple_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = _fake_proc(tmp_path)
    (proc / "123" / "fd").mkdir(parents=True)
    files = []
    for name in ("a.pdf", "b.pdf"):
        path = tmp_path / name
        path.write_text(name, encoding="utf-8")
        files.append(path)
    detector = ProcfsOccupancyDetector(proc)
    original_scan = detector._scan
    scans: list[bool] = []

    def counting_scan() -> object:
        scans.append(True)
        return original_scan()

    monkeypatch.setattr(detector, "_scan", counting_scan)
    with occupancy_round():
        assert detector.check(files[0]) == FREE
        assert detector.check(files[1]) == FREE
    assert len(scans) == 1
    with occupancy_round():
        assert detector.check(files[0]) == FREE
    assert len(scans) == 2


def test_occupancy_round_reuses_result_for_same_unchanged_file(tmp_path: Path) -> None:
    class _CountingDetector:
        def __init__(self) -> None:
            self.calls = 0

        def check(self, path: Path) -> OccupancyResult:
            self.calls += 1
            return FREE

    detector = _CountingDetector()
    path = tmp_path / "a.pdf"
    path.write_text("a", encoding="utf-8")
    with occupancy_round() as outer:
        with occupancy_round() as inner:
            assert inner is outer
        first = outer.occupancy(detector, path, lambda: detector.check(path))
        second = outer.occupancy(detector, path, lambda: detector.check(path))
    assert first == second == FREE
    assert detector.calls == 1


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="仅 Linux 使用真实 /proc 检测")
def test_procfs_real_open_handle_is_busy_until_closed(tmp_path: Path) -> None:
    target = tmp_path / "locked.pdf"
    target.write_text("data", encoding="utf-8")
    detector = ProcfsOccupancyDetector()
    initial = detector.check(target)
    assert initial.state is OccupancyState.FREE
    with target.open("rb"):
        assert detector.check(target) == BUSY
    released = detector.check(target)
    assert released.state is OccupancyState.FREE


# ---------- macOS lsof ----------


def _completed(
    returncode: int, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["lsof"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def test_lsof_reports_busy_when_processes_are_listed() -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def runner(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((args, kwargs))
        return _completed(0, "123\n456\n")

    detector = LsofOccupancyDetector("/usr/sbin/lsof", runner=runner, timeout=2.0)
    target = Path("/Users/me/Downloads/a b.pdf")
    assert detector.check(target) == BUSY
    assert calls[0][0] == ["/usr/sbin/lsof", "-t", "--", os.path.abspath(str(target))]
    assert calls[0][1]["timeout"] == 2.0


@pytest.mark.parametrize(("returncode", "stdout"), [(0, ""), (0, "  \n"), (1, "")])
def test_lsof_reports_free_when_no_process_is_listed(returncode: int, stdout: str) -> None:
    detector = LsofOccupancyDetector(
        "/usr/sbin/lsof", runner=lambda args, **kwargs: _completed(returncode, stdout)
    )
    assert detector.check(Path("/Users/me/Downloads/a.pdf")) == FREE


@pytest.mark.parametrize(("returncode", "stdout"), [(1, "123\n"), (2, ""), (2, "123\n")])
def test_lsof_degrades_on_abnormal_result(returncode: int, stdout: str) -> None:
    detector = LsofOccupancyDetector(
        "/usr/sbin/lsof", runner=lambda args, **kwargs: _completed(returncode, stdout)
    )
    result = detector.check(Path("/Users/me/Downloads/a.pdf"))
    assert result.state is OccupancyState.UNKNOWN
    assert str(returncode) in result.detail


@pytest.mark.parametrize(("returncode", "stdout"), [(0, "123\n"), (0, ""), (1, "")])
def test_lsof_degrades_when_stderr_is_not_empty(returncode: int, stdout: str) -> None:
    detector = LsofOccupancyDetector(
        "/usr/sbin/lsof",
        runner=lambda args, **kwargs: _completed(returncode, stdout, "lsof: WARNING: 权限受限"),
    )
    result = detector.check(Path("/Users/me/Downloads/a.pdf"))
    assert result.state is OccupancyState.UNKNOWN
    assert "权限受限" in result.detail


def test_lsof_degrades_when_command_cannot_run() -> None:
    def failing_runner(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise OSError("无法执行 lsof")

    result = LsofOccupancyDetector("/usr/sbin/lsof", runner=failing_runner).check(Path("a.pdf"))
    assert result.state is OccupancyState.UNKNOWN
    assert "无法执行 lsof" in result.detail

    def timeout_runner(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd="lsof", timeout=1.0)

    result = LsofOccupancyDetector("/usr/sbin/lsof", runner=timeout_runner).check(Path("a.pdf"))
    assert result.state is OccupancyState.UNKNOWN
    assert "lsof" in result.detail


def test_lsof_degrades_when_executable_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pouchy.occupancy._find_lsof", lambda: None)
    result = LsofOccupancyDetector().check(Path("a.pdf"))
    assert result.state is OccupancyState.UNKNOWN
    assert "未找到 lsof" in result.detail


@pytest.mark.skipif(sys.platform != "darwin", reason="仅 macOS 使用真实 lsof 检测")
def test_lsof_real_open_handle_is_busy_until_closed(tmp_path: Path) -> None:
    if occupancy._find_lsof() is None:
        pytest.skip("系统未安装 lsof，占用检测按降级路径运行")
    target = tmp_path / "locked.pdf"
    target.write_text("data", encoding="utf-8")
    detector = LsofOccupancyDetector()
    assert detector.check(target) == FREE
    with target.open("rb"):
        assert detector.check(target) == BUSY
    assert detector.check(target) == FREE


# ---------- 平台选择与降级说明 ----------


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("win32", WindowsOccupancyDetector),
        ("linux", ProcfsOccupancyDetector),
        ("linux2", ProcfsOccupancyDetector),
        ("darwin", LsofOccupancyDetector),
        ("sunos5", UnavailableOccupancyDetector),
    ],
)
def test_detector_for_platform_selects_implementation(
    platform: str, expected: type[object]
) -> None:
    assert isinstance(detector_for_platform(platform), expected)


def test_unavailable_detector_returns_unknown_with_detail() -> None:
    result = UnavailableOccupancyDetector("当前平台不支持").check(Path("a.pdf"))
    assert result == OccupancyResult(OccupancyState.UNKNOWN, "当前平台不支持")


def test_degraded_notice_mentions_detail_and_conservative_behaviour() -> None:
    notice = degraded_notice("未找到 lsof 命令")
    assert "未找到 lsof 命令" in notice
    assert "降级" in notice
    assert "aria2" in notice
    assert "保守等待" in notice
    limited = limited_notice("hidepid=2")
    assert "hidepid=2" in limited
    assert "无法确认" in limited
    assert "保守等待" in limited


def test_find_lsof_prefers_path_and_falls_back_to_macos_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("pouchy.occupancy.shutil.which", lambda name: "/usr/bin/lsof")
    assert occupancy._find_lsof() == "/usr/bin/lsof"

    monkeypatch.setattr("pouchy.occupancy.shutil.which", lambda name: None)
    real_is_file = Path.is_file

    def fake_is_file(self: Path) -> bool:
        if self.as_posix() == "/usr/sbin/lsof":
            return True
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", fake_is_file)
    assert occupancy._find_lsof() == str(Path("/usr/sbin/lsof"))

    monkeypatch.setattr(Path, "is_file", lambda self: False)
    assert occupancy._find_lsof() is None


def test_procfs_degrades_when_proc_root_cannot_be_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = _fake_proc(tmp_path)
    target = tmp_path / "target.pdf"
    target.write_text("target", encoding="utf-8")
    real_scandir = os.scandir

    def failing_scandir(path: object) -> object:
        if Path(path) == proc:
            raise PermissionError("拒绝访问")
        return real_scandir(path)

    monkeypatch.setattr("pouchy.occupancy.os.scandir", failing_scandir)
    result = ProcfsOccupancyDetector(proc).check(target)
    assert result.state is OccupancyState.UNKNOWN
    assert "拒绝访问" in result.detail


def test_procfs_skips_fd_entries_that_race_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = _fake_proc(tmp_path)
    target = tmp_path / "target.pdf"
    target.write_text("target", encoding="utf-8")
    fd_dir = proc / "123" / "fd"
    fd_dir.mkdir(parents=True)
    vanished = fd_dir / "9"
    vanished.write_text("x", encoding="utf-8")
    real_stat = os.stat

    def failing_stat(path: object, *args: object, **kwargs: object) -> object:
        if Path(path) == vanished:
            raise FileNotFoundError(path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr("pouchy.occupancy.os.stat", failing_stat)
    assert ProcfsOccupancyDetector(proc).check(target) == FREE


def test_default_detector_is_cached_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(occupancy, "_default_detector", None)
    monkeypatch.setattr(occupancy.sys, "platform", "sunos5")
    first = default_occupancy_detector()
    assert isinstance(first, UnavailableOccupancyDetector)
    assert default_occupancy_detector() is first
