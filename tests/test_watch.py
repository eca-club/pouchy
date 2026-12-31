"""常驻监控测试：就绪判定、后台监控集成、单实例锁与回调。"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from pouchy.occupancy import OccupancyResult, OccupancyState, degraded_notice, limited_notice
from pouchy.organizer import (
    REASON_MOVE_FAILED_PREFIX,
    REASON_UNKNOWN,
    OrganizeResult,
    SkipRecord,
    TargetDirectoryError,
    organize_directory,
)
from pouchy.rules import Rule, resolve_rules
from pouchy.watch import (
    AlreadyRunningError,
    InstanceLock,
    ReadinessTracker,
    Watcher,
    WatchError,
    default_watch_lock_path,
    read_lock_owner,
    watch_directory,
)

FAST_POLL = 0.01
FAST_SETTLE = 0.03
TIMEOUT = 5.0
FP1 = (1, 10, 5, 100)
FP2 = (1, 10, 6, 200)


def _write(path: Path, content: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _aria2_control(
    total_length: int,
    *,
    piece_length: int = 4,
    completed: bool = True,
    in_flight: int = 0,
    bitfield: bytes | None = None,
) -> bytes:
    piece_count = (total_length + piece_length - 1) // piece_length
    bitfield_length = (piece_count + 7) // 8
    if bitfield is None:
        data = bytearray([0xFF] * bitfield_length if completed else [0] * bitfield_length)
        remainder = piece_count % 8
        if completed and remainder:
            data[-1] = (0xFF << (8 - remainder)) & 0xFF
        bitfield = bytes(data)
    assert len(bitfield) == bitfield_length
    return b"".join(
        [
            b"\x00\x01",
            bytes(4),
            (0).to_bytes(4, "big"),
            piece_length.to_bytes(4, "big"),
            total_length.to_bytes(8, "big"),
            (0).to_bytes(8, "big"),
            bitfield_length.to_bytes(4, "big"),
            bitfield,
            in_flight.to_bytes(4, "big"),
        ]
    )


class _OccupancyStub:
    def __init__(
        self,
        state: OccupancyState,
        detail: str = "",
        *,
        only: set[str] | None = None,
        limited: bool = False,
    ) -> None:
        self.state = state
        self.detail = detail
        self.only = only
        self.limited = limited
        self.calls: list[str] = []

    def check(self, path: Path) -> OccupancyResult:
        name = Path(path).name
        self.calls.append(name)
        if self.only is not None and name not in self.only:
            return OccupancyResult(OccupancyState.FREE)
        return OccupancyResult(self.state, self.detail, self.limited)


def _wait_until(predicate: Callable[[], bool], *, timeout: float = TIMEOUT) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    pytest.fail("等待的条件在超时前没有满足")


def _tree(root: Path) -> dict[str, str]:
    """返回目录树中的文件内容；遍历期间被移走的文件跳过（下次轮询再比较）。"""
    tree: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        try:
            tree[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
        except (FileNotFoundError, PermissionError):
            continue
    return tree


def _make_watcher(
    root: Path, **options: object
) -> tuple[Watcher, list[OrganizeResult], list[Exception]]:
    results: list[OrganizeResult] = []
    errors: list[Exception] = []
    settings: dict[str, object] = {
        "poll_interval": FAST_POLL,
        "settle_seconds": FAST_SETTLE,
        "on_result": results.append,
        "on_error": errors.append,
    }
    settings.update(options)
    return Watcher(root, **settings), results, errors


class _RunningWatch:
    def __init__(self, watcher: Watcher) -> None:
        self.stop = threading.Event()
        self._thread = threading.Thread(target=watcher.run, args=(self.stop,), daemon=True)

    def start(self) -> _RunningWatch:
        self._thread.start()
        return self

    def join(self, timeout: float = TIMEOUT) -> None:
        self._thread.join(timeout)
        assert not self._thread.is_alive(), "常驻监控线程没有在超时前退出"


@pytest.fixture
def watch_runner() -> Iterator[Callable[[Watcher], _RunningWatch]]:
    runs: list[_RunningWatch] = []

    def run(watcher: Watcher) -> _RunningWatch:
        running = _RunningWatch(watcher).start()
        runs.append(running)
        return running

    yield run
    for running in runs:
        running.stop.set()
    for running in runs:
        running._thread.join(TIMEOUT)


# ---------- 就绪判定状态机 ----------


def test_tracker_waits_for_settle_period_before_candidate() -> None:
    tracker = ReadinessTracker(settle_seconds=1.0)
    tracker.observe(0.0, {"report.pdf": FP1})
    assert tracker.candidates(0.5) == []
    assert tracker.candidates(0.999) == []
    assert tracker.candidates(1.0) == [("report.pdf", FP1)]
    assert tracker.fingerprint("report.pdf") == FP1
    assert tracker.fingerprint("missing.pdf") is None


def test_tracker_restarts_timer_when_file_changes() -> None:
    tracker = ReadinessTracker(settle_seconds=1.0)
    tracker.observe(0.0, {"report.pdf": FP1})
    tracker.observe(2.0, {"report.pdf": FP2})
    assert tracker.candidates(2.5) == []
    assert tracker.candidates(2.999) == []
    assert tracker.candidates(3.0) == [("report.pdf", FP2)]


def test_tracker_excludes_inflight_names() -> None:
    tracker = ReadinessTracker(settle_seconds=0.0)
    tracker.observe(0.0, {"a.pdf": FP1, "b.pdf": FP2})
    assert tracker.candidates(0.0, excluded=frozenset({"a.pdf"})) == [("b.pdf", FP2)]


def test_tracker_ignored_file_stays_ignored_until_it_changes() -> None:
    tracker = ReadinessTracker(settle_seconds=1.0)
    tracker.observe(0.0, {"unknown.xyz": FP1})
    assert tracker.candidates(1.0) == [("unknown.xyz", FP1)]
    tracker.mark_ignored("unknown.xyz")
    assert tracker.candidates(100.0) == []
    tracker.observe(101.0, {"unknown.xyz": FP1})
    assert tracker.candidates(101.0) == []
    tracker.observe(102.0, {"unknown.xyz": FP2})
    assert tracker.candidates(102.5) == []
    assert tracker.candidates(103.0) == [("unknown.xyz", FP2)]


def test_tracker_forgets_removed_file_and_its_ignored_state() -> None:
    tracker = ReadinessTracker(settle_seconds=1.0)
    tracker.observe(0.0, {"unknown.xyz": FP1})
    tracker.mark_ignored("unknown.xyz")
    tracker.observe(1.0, {})
    assert tracker.fingerprint("unknown.xyz") is None
    tracker.observe(2.0, {"unknown.xyz": FP1})
    assert tracker.candidates(2.5) == []
    assert tracker.candidates(3.0) == [("unknown.xyz", FP1)]


def test_tracker_moved_file_is_forgotten_and_new_file_restarts_timer() -> None:
    tracker = ReadinessTracker(settle_seconds=1.0)
    tracker.observe(0.0, {"report.pdf": FP1})
    assert tracker.candidates(1.0) == [("report.pdf", FP1)]
    tracker.mark_moved("report.pdf")
    assert tracker.fingerprint("report.pdf") is None
    assert tracker.candidates(2.0) == []
    tracker.observe(3.0, {"report.pdf": FP2})
    assert tracker.candidates(3.5) == []
    assert tracker.candidates(4.0) == [("report.pdf", FP2)]


def test_tracker_mark_retry_waits_another_settle_period() -> None:
    tracker = ReadinessTracker(settle_seconds=1.0)
    tracker.observe(0.0, {"report.pdf": FP1})
    assert tracker.candidates(1.0) == [("report.pdf", FP1)]
    tracker.mark_retry("report.pdf", 1.0)
    assert tracker.candidates(1.5) == []
    assert tracker.candidates(2.0) == [("report.pdf", FP1)]


def test_tracker_marks_on_missing_names_are_noops() -> None:
    tracker = ReadinessTracker(settle_seconds=1.0)
    tracker.mark_moved("missing.pdf")
    tracker.mark_ignored("missing.pdf")
    tracker.mark_retry("missing.pdf", 0.0)
    assert tracker.candidates(10.0) == []


def test_tracker_rejects_negative_settle_seconds() -> None:
    with pytest.raises(ValueError, match="settle_seconds"):
        ReadinessTracker(settle_seconds=-0.1)


# ---------- 监控循环与后台整理 ----------


def test_watcher_rejects_invalid_poll_interval_and_worker_count(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="poll_interval"):
        Watcher(tmp_path, poll_interval=0)
    with pytest.raises(ValueError, match="max_workers"):
        Watcher(tmp_path, max_workers=0)


class _StopAfterWaits:
    def __init__(self, waits: int) -> None:
        self._waits = waits
        self.timeouts: list[float] = []

    def is_set(self) -> bool:
        return len(self.timeouts) >= self._waits

    def wait(self, timeout: float | None = None) -> bool:
        assert timeout is not None
        self.timeouts.append(timeout)
        return False


def test_idle_loop_waits_poll_interval_between_scans(tmp_path: Path) -> None:
    stop = _StopAfterWaits(3)
    watcher = Watcher(tmp_path, poll_interval=0.25, settle_seconds=1.0)
    watcher.run(stop)  # type: ignore[arg-type]
    assert stop.timeouts == [0.25, 0.25, 0.25]
    assert list(tmp_path.iterdir()) == []


def test_start_organizes_existing_files_then_new_files(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    existing_pdf = _write(tmp_path / "report.pdf", "report")
    existing_jpg = _write(tmp_path / "photo.jpg", "photo")
    archived = _write(tmp_path / "文档" / "already.pdf", "already")
    nested = _write(tmp_path / "自建文件夹" / "nested.pdf", "nested")
    watcher, _results, errors = _make_watcher(tmp_path)
    watch_runner(watcher)

    _wait_until(
        lambda: (
            (tmp_path / "文档" / "report.pdf").is_file()
            and (tmp_path / "图片" / "photo.jpg").is_file()
        )
    )
    assert not existing_pdf.exists()
    assert not existing_jpg.exists()
    assert (tmp_path / "文档" / "report.pdf").read_text(encoding="utf-8") == "report"
    assert (tmp_path / "图片" / "photo.jpg").read_text(encoding="utf-8") == "photo"

    new_file = _write(tmp_path / "new.png", "new")
    _wait_until(lambda: (tmp_path / "图片" / "new.png").is_file())
    assert not new_file.exists()
    assert (tmp_path / "文档" / "already.pdf").read_text(encoding="utf-8") == "already"
    assert archived.is_file()
    assert nested.read_text(encoding="utf-8") == "nested"
    assert sorted(path.name for path in (tmp_path / "文档").iterdir()) == [
        "already.pdf",
        "report.pdf",
    ]
    assert errors == []


def test_incomplete_suffix_is_not_moved_until_renamed_to_complete_name(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    partial = _write(tmp_path / "movie.mkv.part", "partial")
    _write(tmp_path / "report.pdf", "report")
    watcher, _results, errors = _make_watcher(tmp_path)
    watch_runner(watcher)

    _wait_until(lambda: (tmp_path / "文档" / "report.pdf").is_file())
    time.sleep(FAST_SETTLE * 3)
    assert partial.is_file()
    assert not (tmp_path / "视频").exists()

    partial.rename(tmp_path / "movie.mkv")
    _wait_until(lambda: (tmp_path / "视频" / "movie.mkv").is_file())
    assert (tmp_path / "视频" / "movie.mkv").read_text(encoding="utf-8") == "partial"
    assert not (tmp_path / "movie.mkv").exists()
    assert errors == []


def test_aria2_controlled_file_waits_until_control_file_is_removed(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    movie = _write(tmp_path / "movie.mkv", "movie")
    control = _write(tmp_path / "movie.mkv.aria2", "control")
    _write(tmp_path / "report.pdf", "report")
    watcher, _results, errors = _make_watcher(tmp_path)
    watch_runner(watcher)

    _wait_until(lambda: (tmp_path / "文档" / "report.pdf").is_file())
    time.sleep(FAST_SETTLE * 3)
    assert movie.is_file()
    assert control.is_file()
    assert not (tmp_path / "视频").exists()

    control.unlink()
    _wait_until(lambda: (tmp_path / "视频" / "movie.mkv").is_file())
    assert not movie.exists()
    assert errors == []


def test_aria2_file_waits_until_main_size_reaches_recorded_total(
    tmp_path: Path,
    watch_runner: Callable[[Watcher], _RunningWatch],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detector = _OccupancyStub(OccupancyState.FREE)
    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: detector)
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(10))
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"12345")
    _write(tmp_path / "report.pdf", "report")
    watcher, results, errors = _make_watcher(tmp_path)
    watch_runner(watcher)

    _wait_until(lambda: (tmp_path / "文档" / "report.pdf").is_file())
    time.sleep(FAST_SETTLE * 3)
    assert movie.read_bytes() == b"12345"
    assert control.is_file()
    assert not (tmp_path / "视频").exists()
    assert all(record.source.name != "movie.mkv" for result in results for record in result.moved)

    with movie.open("ab") as handle:
        handle.write(b"67890")
    _wait_until(lambda: (tmp_path / "视频" / "movie.mkv").is_file())
    assert (tmp_path / "视频" / "movie.mkv").read_bytes() == b"1234567890"
    assert not movie.exists()
    assert control.is_file()
    assert errors == []


def test_aria2_preallocated_size_with_unfinished_bitfield_waits_then_organizes(
    tmp_path: Path,
    watch_runner: Callable[[Watcher], _RunningWatch],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detector = _OccupancyStub(OccupancyState.FREE)
    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: detector)
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(10, completed=False, in_flight=0))
    movie = tmp_path / "movie.mkv"
    # prealloc 默认会把主文件大小提前分配到总长度，不能只看大小。
    movie.write_bytes(b"0123456789")
    watcher, results, errors = _make_watcher(tmp_path)
    watch_runner(watcher)

    time.sleep(FAST_SETTLE * 5)
    assert movie.read_bytes() == b"0123456789"
    assert control.is_file()
    assert not (tmp_path / "视频").exists()
    assert all(record.source.name != "movie.mkv" for result in results for record in result.moved)

    control.write_bytes(_aria2_control(10, completed=True, in_flight=0))
    _wait_until(lambda: (tmp_path / "视频" / "movie.mkv").is_file())
    assert (tmp_path / "视频" / "movie.mkv").read_bytes() == b"0123456789"
    assert not movie.exists()
    assert control.is_file()
    assert errors == []


def test_aria2_in_flight_pieces_wait_even_when_bitfield_is_complete(
    tmp_path: Path,
    watch_runner: Callable[[Watcher], _RunningWatch],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detector = _OccupancyStub(OccupancyState.FREE)
    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: detector)
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(10, completed=True, in_flight=1))
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"0123456789")
    watcher, results, errors = _make_watcher(tmp_path)
    watch_runner(watcher)

    time.sleep(FAST_SETTLE * 5)
    assert movie.is_file()
    assert control.is_file()
    assert not (tmp_path / "视频").exists()
    assert all(record.source.name != "movie.mkv" for result in results for record in result.moved)

    control.write_bytes(_aria2_control(10, completed=True, in_flight=0))
    _wait_until(lambda: (tmp_path / "视频" / "movie.mkv").is_file())
    assert errors == []


def test_aria2_preallocated_file_waits_when_occupancy_degraded_then_organizes(
    tmp_path: Path,
    watch_runner: Callable[[Watcher], _RunningWatch],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detector = _OccupancyStub(OccupancyState.UNKNOWN, "未找到 lsof 命令")
    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: detector)
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(10, completed=True, in_flight=0))
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"0123456789")
    notices: list[str] = []
    watcher, results, errors = _make_watcher(tmp_path, on_notice=notices.append)
    watch_runner(watcher)

    time.sleep(FAST_SETTLE * 5)
    assert movie.read_bytes() == b"0123456789"
    assert control.is_file()
    assert not (tmp_path / "视频").exists()
    assert notices == [degraded_notice("未找到 lsof 命令")]
    assert all(record.source.name != "movie.mkv" for result in results for record in result.moved)

    detector.state = OccupancyState.FREE
    _wait_until(lambda: (tmp_path / "视频" / "movie.mkv").is_file())
    assert (tmp_path / "视频" / "movie.mkv").read_bytes() == b"0123456789"
    assert control.is_file()
    assert errors == []
    assert notices == [degraded_notice("未找到 lsof 命令")]


def test_aria2_preallocated_file_waits_when_occupancy_is_limited_then_organizes(
    tmp_path: Path,
    watch_runner: Callable[[Watcher], _RunningWatch],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detector = _OccupancyStub(OccupancyState.FREE, "hidepid=2", limited=True)
    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: detector)
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(10, completed=True, in_flight=0))
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"0123456789")
    notices: list[str] = []
    watcher, results, errors = _make_watcher(tmp_path, on_notice=notices.append)
    watch_runner(watcher)

    time.sleep(FAST_SETTLE * 5)
    assert movie.is_file()
    assert not (tmp_path / "视频").exists()
    assert notices == [limited_notice("hidepid=2")]
    assert all(record.source.name != "movie.mkv" for result in results for record in result.moved)

    detector.limited = False
    _wait_until(lambda: (tmp_path / "视频" / "movie.mkv").is_file())
    assert control.is_file()
    assert errors == []


def test_aria2_control_file_without_main_file_is_left_alone(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    control = tmp_path / "ubuntu.iso.aria2"
    control.write_bytes(_aria2_control(1024))
    _write(tmp_path / "report.pdf", "report")
    watcher, results, errors = _make_watcher(tmp_path)
    watch_runner(watcher)

    _wait_until(lambda: (tmp_path / "文档" / "report.pdf").is_file())
    time.sleep(FAST_SETTLE * 3)
    assert control.is_file()
    assert not (tmp_path / "ubuntu.iso").exists()
    assert [record.source.name for result in results for record in result.moved] == ["report.pdf"]
    assert errors == []


def test_occupied_file_waits_without_blocking_and_is_organized_after_release(
    tmp_path: Path,
    watch_runner: Callable[[Watcher], _RunningWatch],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detector = _OccupancyStub(OccupancyState.BUSY, only={"slow.pdf"})
    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: detector)
    slow = _write(tmp_path / "slow.pdf", "slow")
    _write(tmp_path / "fast.jpg", "fast")
    watcher, results, errors = _make_watcher(tmp_path)
    watch_runner(watcher)

    _wait_until(lambda: (tmp_path / "图片" / "fast.jpg").is_file())
    time.sleep(FAST_SETTLE * 3)
    assert slow.is_file()
    assert not (tmp_path / "文档").exists()
    assert all(record.source.name != "slow.pdf" for result in results for record in result.moved)

    detector.state = OccupancyState.FREE
    _wait_until(lambda: (tmp_path / "文档" / "slow.pdf").is_file())
    assert (tmp_path / "文档" / "slow.pdf").read_text(encoding="utf-8") == "slow"
    assert not slow.exists()
    assert errors == []


def test_real_open_file_handle_waits_and_release_triggers_organize(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    if sys.platform == "darwin":
        from pouchy.occupancy import _find_lsof

        if _find_lsof() is None:
            pytest.skip("系统未安装 lsof，占用检测按降级路径运行")
    held = _write(tmp_path / "slow.pdf", "slow")
    _write(tmp_path / "fast.jpg", "fast")
    watcher, _results, errors = _make_watcher(tmp_path, settle_seconds=0.05)
    with held.open("rb"):
        watch_runner(watcher)
        _wait_until(lambda: (tmp_path / "图片" / "fast.jpg").is_file())
        time.sleep(FAST_SETTLE * 4)
        assert held.is_file()
        assert not (tmp_path / "文档" / "slow.pdf").exists()
    _wait_until(lambda: (tmp_path / "文档" / "slow.pdf").is_file())
    assert (tmp_path / "文档" / "slow.pdf").read_text(encoding="utf-8") == "slow"
    assert not held.exists()
    assert errors == []


def test_degraded_occupancy_notice_is_reported_once_and_conservative_checks_remain(
    tmp_path: Path,
    watch_runner: Callable[[Watcher], _RunningWatch],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    detector = _OccupancyStub(OccupancyState.UNKNOWN, "未找到 lsof 命令")
    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: detector)
    _write(tmp_path / "report.pdf", "report")
    _write(tmp_path / "photo.jpg", "photo")
    waiting = tmp_path / "movie.mkv"
    waiting.write_bytes(b"12345")
    (tmp_path / "movie.mkv.aria2").write_bytes(_aria2_control(10))
    preallocated = tmp_path / "clip.mp4"
    preallocated.write_bytes(b"0123456789")
    (tmp_path / "clip.mp4.aria2").write_bytes(_aria2_control(10, completed=True))
    notices: list[str] = []
    results: list[OrganizeResult] = []
    errors: list[Exception] = []
    watcher = Watcher(
        tmp_path,
        poll_interval=FAST_POLL,
        settle_seconds=FAST_SETTLE,
        on_result=results.append,
        on_error=errors.append,
        on_notice=notices.append,
    )
    with caplog.at_level(logging.WARNING, logger="pouchy.occupancy"):
        watch_runner(watcher)
        _wait_until(
            lambda: (
                (tmp_path / "文档" / "report.pdf").is_file()
                and (tmp_path / "图片" / "photo.jpg").is_file()
            )
        )
        time.sleep(FAST_SETTLE * 4)

    assert waiting.read_bytes() == b"12345"
    assert preallocated.read_bytes() == b"0123456789"
    assert not (tmp_path / "视频").exists()
    assert notices == [degraded_notice("未找到 lsof 命令")]
    warnings = [record for record in caplog.records if record.name == "pouchy.occupancy"]
    assert len(warnings) == 1
    assert "降级" in warnings[0].getMessage()
    assert errors == []


def test_waiting_occupied_file_is_reprobed_once_per_settle_period(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    detector = _OccupancyStub(OccupancyState.BUSY, only={"slow.pdf"})
    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: detector)
    _write(tmp_path / "slow.pdf", "slow")

    class _Clock:
        def __init__(self) -> None:
            self.now = 0.0

        def __call__(self) -> float:
            return self.now

    clock = _Clock()

    class _StopAtTime:
        def __init__(self, end: float) -> None:
            self._end = end

        def is_set(self) -> bool:
            return clock.now >= self._end

        def wait(self, timeout: float | None = None) -> bool:
            if clock.now >= self._end:
                return True
            clock.now = min(self._end, clock.now + (timeout or 0.0))
            return False

    watcher = Watcher(
        tmp_path,
        poll_interval=0.5,
        settle_seconds=1.0,
        clock=clock,
        on_error=lambda error: None,
    )
    watcher.run(_StopAtTime(3.0))  # type: ignore[arg-type]

    # t=0 观察到文件；t=1.0、2.0 各重探一次（每个静默期一次），不再每次轮询都探测。
    assert detector.calls == ["slow.pdf", "slow.pdf"]


def test_watcher_probes_occupancy_once_before_lock_and_once_after_lock(
    tmp_path: Path,
    watch_runner: Callable[[Watcher], _RunningWatch],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detector = _OccupancyStub(OccupancyState.FREE)
    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: detector)
    _write(tmp_path / "report.pdf", "report")
    watcher, _results, errors = _make_watcher(tmp_path)
    watch_runner(watcher)

    _wait_until(lambda: (tmp_path / "文档" / "report.pdf").is_file())
    time.sleep(FAST_SETTLE * 3)
    # 排程时一次 + 取得目标锁后的复核一次；整理层内的再次判定复用复核结果。
    assert detector.calls.count("report.pdf") == 2
    assert errors == []


def test_growing_file_is_not_moved_while_being_written(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    target = _write(tmp_path / "growing.pdf", "start")
    watcher, _results, errors = _make_watcher(tmp_path, settle_seconds=0.2)
    watch_runner(watcher)

    # 持续写入超过静默期（不留长间隔，避免慢机器上被误判为已完成）
    deadline = time.monotonic() + 0.6
    written = 0
    while time.monotonic() < deadline:
        with target.open("a", encoding="utf-8") as handle:
            handle.write(f"-{written}")
        written += 1
        time.sleep(0.01)
        assert target.is_file(), "文件仍在写入时不应被搬走"
        assert not (tmp_path / "文档" / "growing.pdf").exists()

    _wait_until(lambda: (tmp_path / "文档" / "growing.pdf").is_file())
    assert (tmp_path / "文档" / "growing.pdf").read_text(encoding="utf-8") == (
        "start" + "".join(f"-{index}" for index in range(written))
    )
    assert not target.exists()
    assert errors == []


def test_waiting_file_does_not_block_other_completed_files(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    slow = _write(tmp_path / "slow.pdf", "slow")
    _write(tmp_path / "done.jpg", "done")
    watcher, _results, errors = _make_watcher(tmp_path, settle_seconds=0.2)
    watch_runner(watcher)

    deadline = time.monotonic() + TIMEOUT
    index = 0
    while not (tmp_path / "图片" / "done.jpg").is_file() and time.monotonic() < deadline:
        with slow.open("a", encoding="utf-8") as handle:
            handle.write(f"{index}")
        index += 1
        time.sleep(0.005)

    assert (tmp_path / "图片" / "done.jpg").is_file()
    assert slow.is_file()
    assert not (tmp_path / "文档" / "slow.pdf").exists()

    _wait_until(lambda: (tmp_path / "文档" / "slow.pdf").is_file())
    assert errors == []


def test_slow_move_does_not_block_other_files_or_listening(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    slow = _write(tmp_path / "slow.pdf", "slow")
    _write(tmp_path / "fast.jpg", "fast")
    started = threading.Event()
    release = threading.Event()

    def blocking_organizer(root, *, conflict_policy, rules, only):
        if only == ["slow.pdf"]:
            started.set()
            release.wait(TIMEOUT)
        return organize_directory(root, conflict_policy=conflict_policy, rules=rules, only=only)

    watcher, _results, errors = _make_watcher(
        tmp_path, organizer=blocking_organizer, max_workers=2, settle_seconds=0.05
    )
    try:
        watch_runner(watcher)
        assert started.wait(TIMEOUT), "slow.pdf 的移动没有开始"
        _wait_until(lambda: (tmp_path / "图片" / "fast.jpg").is_file())
        assert slow.is_file()
        assert not (tmp_path / "文档" / "slow.pdf").exists()
        release.set()
        _wait_until(lambda: (tmp_path / "文档" / "slow.pdf").is_file())
    finally:
        release.set()
    assert errors == []


def test_file_changed_while_waiting_for_target_lock_is_deferred(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    _write(tmp_path / "first.pdf", "first")
    _write(tmp_path / "second.pdf", "second")
    organizer_entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def blocking_organizer(root, *, conflict_policy, rules, only):
        calls.append(only[0])
        if not organizer_entered.is_set():
            organizer_entered.set()
            release.wait(TIMEOUT)
        return organize_directory(root, conflict_policy=conflict_policy, rules=rules, only=only)

    watcher, _results, errors = _make_watcher(
        tmp_path, organizer=blocking_organizer, max_workers=2, settle_seconds=0.3
    )
    real_target_lock = watcher._target_lock
    lock_waiters = threading.Event()
    attempts = 0

    def tracking_target_lock(target_directory: Path | None) -> threading.Lock:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            lock_waiters.set()
        return real_target_lock(target_directory)

    watcher._target_lock = tracking_target_lock
    try:
        watch_runner(watcher)
        assert organizer_entered.wait(TIMEOUT)
        assert lock_waiters.wait(TIMEOUT)
        holder = calls[0]
        waiting_name = "second.pdf" if holder == "first.pdf" else "first.pdf"
        original = "second" if waiting_name == "second.pdf" else "first"
        waiting_path = tmp_path / waiting_name
        waiting_target = tmp_path / "文档" / waiting_name

        # 另一个文件正在等同一目标文件夹的移动锁时，向它追加写入。
        with waiting_path.open("a", encoding="utf-8") as handle:
            handle.write("-appended")
        release.set()

        holder_target = tmp_path / "文档" / holder
        _wait_until(lambda: holder_target.is_file())
        # 等锁的文件重新复核时发现状态已变，放弃本次移动，尚未交给整理逻辑。
        assert calls == [holder]
        assert waiting_path.is_file()
        assert not waiting_target.exists()

        # 后续按新的文件状态重新稳定后仍会被归档，追加的内容完整保留。
        _wait_until(lambda: waiting_target.is_file())
        assert waiting_target.read_text(encoding="utf-8") == f"{original}-appended"
    finally:
        release.set()
    assert errors == []


def test_restart_does_not_reorganize_archived_files_but_handles_new_same_name(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    _write(tmp_path / "report.pdf", "first")
    first_watcher, _first_results, first_errors = _make_watcher(tmp_path)
    first_run = watch_runner(first_watcher)
    _wait_until(lambda: (tmp_path / "文档" / "report.pdf").is_file())
    archived = tmp_path / "文档" / "report.pdf"
    archived_mtime = archived.stat().st_mtime_ns
    first_run.stop.set()
    first_run.join()

    second_watcher, second_results, second_errors = _make_watcher(tmp_path)
    watch_runner(second_watcher)
    _write(tmp_path / "report.pdf", "second")
    _wait_until(lambda: (tmp_path / "文档" / "report (1).pdf").is_file())
    _wait_until(
        lambda: any(
            record.source.name == "report.pdf"
            for result in second_results
            for record in result.moved
        )
    )

    assert archived.read_text(encoding="utf-8") == "first"
    assert archived.stat().st_mtime_ns == archived_mtime
    assert (tmp_path / "文档" / "report (1).pdf").read_text(encoding="utf-8") == "second"
    assert sorted(path.name for path in (tmp_path / "文档").iterdir()) == [
        "report (1).pdf",
        "report.pdf",
    ]
    moved_sources = [record.source.name for result in second_results for record in result.moved]
    assert moved_sources == ["report.pdf"]
    assert first_errors == []
    assert second_errors == []


def test_watch_and_single_run_produce_same_result_with_custom_rules(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    user_rules = (
        Rule(category="发票", name_regex=r"^发票.*\.pdf$"),
        Rule(category="项目资料", extensions=(".zip",), target="归档/项目资料"),
    )
    rules = resolve_rules(user_rules)
    watch_root = tmp_path / "watch"
    single_root = tmp_path / "single"
    for root in (watch_root, single_root):
        _write(root / "发票-2026.pdf", "invoice-new")
        _write(root / "发票" / "发票-2026.pdf", "invoice-old")
        _write(root / "photo.JPG", "photo")
        _write(root / "archive.zip", "zip")
        _write(root / "unknown.xyz", "unknown")
        _write(root / "video.mp4.part", "partial")

    single = organize_directory(single_root, conflict_policy="overwrite", rules=rules)
    watcher, results, errors = _make_watcher(watch_root, conflict_policy="overwrite", rules=rules)
    watch_runner(watcher)
    _wait_until(lambda: sum(result.moved_count for result in results) == 3)
    assert _tree(watch_root) == _tree(single_root)

    assert single.moved_count == 3
    moved_sources = sorted(record.source.name for result in results for record in result.moved)
    assert moved_sources == ["archive.zip", "photo.JPG", "发票-2026.pdf"]
    assert errors == []


def test_target_directory_error_is_reported_and_watch_keeps_running(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    blocked = _write(tmp_path / "blocked-target", "not a directory")
    rules = resolve_rules((Rule(category="PDF", extensions=(".pdf",), target=str(blocked)),))
    report = _write(tmp_path / "report.pdf", "report")
    watcher, _results, errors = _make_watcher(tmp_path, rules=rules)
    watch_runner(watcher)

    _wait_until(lambda: bool(errors))
    assert isinstance(errors[0], TargetDirectoryError)
    assert report.is_file()

    _write(tmp_path / "photo.jpg", "photo")
    _wait_until(lambda: (tmp_path / "图片" / "photo.jpg").is_file())
    assert report.is_file()


def test_move_failure_is_retried_after_next_settle_period(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    _write(tmp_path / "report.pdf", "report")
    attempts: list[str] = []

    def flaky_organizer(root, *, conflict_policy, rules, only):
        attempts.extend(only)
        if len(attempts) == 1:
            path = root / only[0]
            skipped = SkipRecord(path=path, reason=f"{REASON_MOVE_FAILED_PREFIX}目标被占用")
            return OrganizeResult(root=root, skipped=(skipped,))
        return organize_directory(root, conflict_policy=conflict_policy, rules=rules, only=only)

    watcher, results, errors = _make_watcher(tmp_path, organizer=flaky_organizer)
    watch_runner(watcher)
    _wait_until(lambda: (tmp_path / "文档" / "report.pdf").is_file())

    assert attempts == ["report.pdf", "report.pdf"]
    assert any(result.skipped for result in results)
    assert errors == []


def test_unknown_file_is_attempted_once_and_stays_in_root(
    tmp_path: Path, watch_runner: Callable[[Watcher], _RunningWatch]
) -> None:
    unknown = _write(tmp_path / "notes.xyz", "unknown")
    calls: list[str] = []

    def counting_organizer(root, *, conflict_policy, rules, only):
        calls.extend(only)
        return organize_directory(root, conflict_policy=conflict_policy, rules=rules, only=only)

    watcher, results, errors = _make_watcher(tmp_path, organizer=counting_organizer)
    watch_runner(watcher)
    _wait_until(lambda: any(result.skipped for result in results))

    _write(tmp_path / "report.pdf", "report")
    _wait_until(lambda: (tmp_path / "文档" / "report.pdf").is_file())

    assert calls.count("notes.xyz") == 1
    assert unknown.read_text(encoding="utf-8") == "unknown"
    skipped = [skip for result in results for skip in result.skipped]
    assert [skip.path.name for skip in skipped] == ["notes.xyz"]
    assert skipped[0].reason == REASON_UNKNOWN
    assert errors == []


def test_organizer_error_without_handler_propagates(tmp_path: Path) -> None:
    _write(tmp_path / "report.pdf", "report")

    def failing_organizer(root, *, conflict_policy, rules, only):
        raise TargetDirectoryError("目标目录不可写")

    watcher = Watcher(
        tmp_path,
        poll_interval=FAST_POLL,
        settle_seconds=FAST_SETTLE,
        organizer=failing_organizer,
    )
    stop = threading.Event()
    raised: list[BaseException] = []

    def run_watcher() -> None:
        try:
            watcher.run(stop)
        except BaseException as exc:
            raised.append(exc)

    thread = threading.Thread(target=run_watcher, daemon=True)
    thread.start()
    try:
        _wait_until(lambda: bool(raised))
    finally:
        stop.set()
        thread.join(TIMEOUT)
    assert len(raised) == 1
    assert isinstance(raised[0], TargetDirectoryError)
    assert "目标目录不可写" in str(raised[0])
    assert (tmp_path / "report.pdf").is_file()


# ---------- 单实例锁 ----------


def test_lock_is_exclusive_until_released(tmp_path: Path) -> None:
    lock_path = tmp_path / "watch.lock"
    first = InstanceLock(lock_path, root=tmp_path)
    second = InstanceLock(lock_path)
    assert not first.held
    assert first.try_acquire()
    assert first.held
    assert first.try_acquire()
    assert not second.try_acquire()
    assert not second.held
    first.release()
    assert not first.held
    first.release()
    assert second.try_acquire()
    second.release()


def test_lock_owner_metadata_is_readable_while_locked(tmp_path: Path) -> None:
    lock_path = tmp_path / "nested" / "watch.lock"
    lock = InstanceLock(lock_path, root=tmp_path)
    assert lock.try_acquire()
    try:
        assert read_lock_owner(lock_path) == (os.getpid(), str(tmp_path))
    finally:
        lock.release()


def test_read_lock_owner_returns_none_for_missing_or_invalid_file(tmp_path: Path) -> None:
    assert read_lock_owner(tmp_path / "missing.lock") is None
    assert read_lock_owner(_write(tmp_path / "corrupt.lock", "not json")) is None
    assert read_lock_owner(_write(tmp_path / "list.lock", "[1, 2]")) is None
    assert read_lock_owner(_write(tmp_path / "wrong.lock", '{"pid": "x", "root": 1}')) is None
    assert read_lock_owner(_write(tmp_path / "bool.lock", '{"pid": true}')) is None


def test_lock_path_error_is_reported_as_watch_error(tmp_path: Path) -> None:
    blocked = _write(tmp_path / "not-a-directory", "file")
    lock = InstanceLock(blocked / "watch.lock")
    with pytest.raises(WatchError, match="单实例锁文件"):
        lock.try_acquire()


def test_default_watch_lock_path_uses_user_config_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "pouchy.config.default_config_path", lambda: tmp_path / "pouchy" / "config.toml"
    )
    assert default_watch_lock_path() == tmp_path / "pouchy" / "watch.lock"


def test_watch_directory_rejects_second_instance_without_organizing(tmp_path: Path) -> None:
    lock_path = tmp_path / "watch.lock"
    root = tmp_path / "downloads"
    report = _write(root / "report.pdf", "report")
    holder = InstanceLock(lock_path, root=root)
    assert holder.try_acquire()
    try:
        with pytest.raises(AlreadyRunningError) as exc_info:
            watch_directory(root, lock_path=lock_path)
        message = str(exc_info.value)
        assert "已有常驻实例正在运行" in message
        assert str(os.getpid()) in message
        assert str(root) in message
        assert report.is_file()
        assert not (root / "文档").exists()
    finally:
        holder.release()

    stop = threading.Event()
    stop.set()
    watch_directory(root, lock_path=lock_path, stop_event=stop)
    probe = InstanceLock(lock_path)
    assert probe.try_acquire()
    probe.release()


def test_watch_directory_rejects_missing_or_non_directory_root(tmp_path: Path) -> None:
    with pytest.raises(WatchError, match="监控目录不存在或不是目录"):
        watch_directory(tmp_path / "missing", lock_path=tmp_path / "watch.lock")
    file_path = _write(tmp_path / "report.pdf")
    with pytest.raises(WatchError, match="监控目录不存在或不是目录"):
        watch_directory(file_path, lock_path=tmp_path / "watch.lock")


def test_watch_directory_reports_unreadable_root_at_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path / "report.pdf", "report")
    real_scandir = os.scandir

    def failing_scandir(path: object) -> object:
        if Path(path) == tmp_path:
            raise PermissionError("拒绝访问")
        return real_scandir(path)

    monkeypatch.setattr("pouchy.watch.os.scandir", failing_scandir)
    lock_path = tmp_path / "watch.lock"

    with pytest.raises(WatchError) as exc_info:
        watch_directory(tmp_path, lock_path=lock_path)

    message = str(exc_info.value)
    assert "无法读取监控目录" in message
    assert str(tmp_path) in message
    assert "拒绝访问" in message
    assert (tmp_path / "report.pdf").is_file()
    assert not (tmp_path / "文档").exists()
    assert not lock_path.exists()


def test_target_lock_key_resolves_aliases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = tmp_path / "real-target"
    real.mkdir()
    alias = tmp_path / "alias-target"
    try:
        alias.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        original_realpath = os.path.realpath

        def fake_realpath(path: object) -> str:
            if Path(path) == alias:
                return str(real)
            return original_realpath(path)

        monkeypatch.setattr("pouchy.watch.os.path.realpath", fake_realpath)

    watcher = Watcher(tmp_path)
    other = tmp_path / "other-target"
    other.mkdir()

    assert watcher._target_lock(alias) is watcher._target_lock(real)
    assert watcher._target_lock(real) is not watcher._target_lock(other)
    assert watcher._target_lock(None) is watcher._target_lock(None)


def test_watch_directory_rejects_invalid_conflict_policy(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="冲突策略"):
        watch_directory(tmp_path, conflict_policy="bogus", lock_path=tmp_path / "watch.lock")


def test_watch_directory_starts_organizes_stops_and_releases_lock(tmp_path: Path) -> None:
    _write(tmp_path / "report.pdf", "report")
    stop = threading.Event()
    started: list[bool] = []
    results: list[OrganizeResult] = []

    def on_result(result: OrganizeResult) -> None:
        results.append(result)
        stop.set()

    thread = threading.Thread(
        target=watch_directory,
        args=(tmp_path,),
        kwargs={
            "poll_interval": FAST_POLL,
            "settle_seconds": FAST_SETTLE,
            "lock_path": tmp_path / "watch.lock",
            "stop_event": stop,
            "on_start": lambda: started.append(True),
            "on_result": on_result,
            "max_workers": 1,
        },
        daemon=True,
    )
    thread.start()
    thread.join(TIMEOUT)
    assert not thread.is_alive(), "watch_directory 在收到停止信号后没有退出"
    assert started == [True]
    assert [record.source.name for result in results for record in result.moved] == ["report.pdf"]
    assert (tmp_path / "文档" / "report.pdf").is_file()
    probe = InstanceLock(tmp_path / "watch.lock")
    assert probe.try_acquire()
    probe.release()
