"""常驻监控路径的通知与日志接入测试（真实 Watcher + CLI 回调）。"""

from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from pouchy import logs as logs_module
from pouchy.cli import main
from pouchy.logs import ACTION_FAIL, ACTION_MOVE, ACTION_NOTICE, ACTION_SKIP, read_recent
from pouchy.notify import NOTIFICATION_TITLE, NOTIFY_THREAD_NAME, build_summary
from pouchy.occupancy import OccupancyResult, OccupancyState, degraded_notice
from pouchy.organizer import (
    REASON_MOVE_FAILED_PREFIX,
    REASON_UNKNOWN,
    MoveRecord,
    OrganizeResult,
    SkipRecord,
    TargetDirectoryError,
)
from pouchy.watch import Watcher


def _write(path: Path, content: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _wait_until(predicate: Any, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


def _notification_threads_alive() -> bool:
    return any(
        thread.name == NOTIFY_THREAD_NAME and thread.is_alive() for thread in threading.enumerate()
    )


def _run_fast_watch(monkeypatch: pytest.MonkeyPatch, run: Any) -> None:
    """把 CLI 调用的 watch_directory 换成一个跑真实 Watcher 的快速版本。"""

    def fast_watch_directory(root: Path, **kwargs: Any) -> None:
        kwargs["on_start"]()
        failures: list[BaseException] = []

        def target() -> None:
            try:
                run(root, kwargs)
            except BaseException as exc:
                failures.append(exc)

        runner = threading.Thread(target=target, daemon=True)
        runner.start()
        runner.join(timeout=5)
        if runner.is_alive():
            raise AssertionError("常驻监控在测试时限内没有停止，可能遗漏了整理结果或进入了死循环")
        if failures:
            raise failures[0]

    monkeypatch.setattr("pouchy.cli.watch_directory", fast_watch_directory)


def test_watch_records_move_skip_failure_and_notifies_each_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "good.pdf", "SECRET-GOOD")
    _write(downloads / "unknown.xyz", "SECRET-UNKNOWN")
    _write(downloads / "broken.pdf", "SECRET-BROKEN")
    sent: list[tuple[str, str]] = []

    def fake_send(title: str, message: str) -> bool:
        sent.append((title, message))
        return True

    monkeypatch.setattr("pouchy.notify.send_notification", fake_send)
    state = {"broken_failed": False, "seen": {"good.pdf": 0, "broken.pdf": 0, "unknown.xyz": 0}}

    def fake_organizer(root: Path, **kwargs: Any) -> OrganizeResult:
        name = kwargs["only"][0]
        source = root / name
        if name == "unknown.xyz":
            return OrganizeResult(
                root=root, skipped=(SkipRecord(path=source, reason=REASON_UNKNOWN),)
            )
        if name == "broken.pdf" and not state["broken_failed"]:
            state["broken_failed"] = True
            return OrganizeResult(
                root=root,
                skipped=(SkipRecord(path=source, reason=f"{REASON_MOVE_FAILED_PREFIX}目标不可写"),),
            )
        destination = root / "文档" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.rename(destination)
        return OrganizeResult(
            root=root, moved=(MoveRecord(source=source, destination=destination),)
        )

    def run(root: Path, kwargs: dict[str, Any]) -> None:
        stop = threading.Event()
        report_result = kwargs["on_result"]

        def on_result(result: OrganizeResult) -> None:
            report_result(result)
            for record in result.moved:
                state["seen"][record.source.name] += 1
            for skip in result.skipped:
                state["seen"][skip.path.name] += 1
            if (
                state["seen"]["good.pdf"] == 1
                and state["seen"]["broken.pdf"] == 2
                and state["seen"]["unknown.xyz"] == 1
            ):
                stop.set()

        watcher = Watcher(
            root,
            poll_interval=0.01,
            settle_seconds=0.02,
            max_workers=1,
            organizer=fake_organizer,
            on_result=on_result,
            on_error=kwargs["on_error"],
        )
        watcher.run(stop)

    _run_fast_watch(monkeypatch, run)

    assert main(["watch", str(downloads)]) == 0
    out = capsys.readouterr().out
    assert out.count("整理目录：") == 4

    entries = read_recent(20)
    assert len(entries) == 4
    outcomes = [(entry.action, Path(entry.path).name) for entry in entries]
    assert sorted(outcomes) == sorted(
        [
            (ACTION_MOVE, "good.pdf"),
            (ACTION_SKIP, "unknown.xyz"),
            (ACTION_FAIL, "broken.pdf"),
            (ACTION_MOVE, "broken.pdf"),
        ]
    )
    failures = [entry for entry in entries if entry.action == ACTION_FAIL]
    assert len(failures) == 1
    assert failures[0].reason is not None
    assert failures[0].reason.startswith(REASON_MOVE_FAILED_PREFIX)
    broken_move = next(
        entry
        for entry in entries
        if entry.action == ACTION_MOVE and Path(entry.path).name == "broken.pdf"
    )
    assert entries.index(failures[0]) < entries.index(broken_move)
    assert broken_move.destination == str(downloads / "文档" / "broken.pdf")
    raw = logs_module.default_log_path().read_text(encoding="utf-8")
    assert "SECRET-GOOD" not in raw
    assert "SECRET-UNKNOWN" not in raw
    assert "SECRET-BROKEN" not in raw

    assert _wait_until(lambda: len(sent) == 4), "常驻通知没有在后台发送完成"
    assert {title for title, _ in sent} == {NOTIFICATION_TITLE}
    bodies = [message for _, message in sent]
    assert any("移动 1 个文件，跳过 0 个文件" in body for body in bodies)
    assert any("移动 0 个文件，跳过 1 个文件" in body for body in bodies)
    assert any("移动 0 个文件，跳过 1 个文件（其中失败 1 个）" in body for body in bodies)
    assert sum("移动 0 个文件，跳过 1 个文件（其中失败 1 个）" in body for body in bodies) == 1


def test_watch_continues_after_log_and_notification_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "first.pdf", "one")
    _write(downloads / "second.pdf", "two")
    real_log_result = logs_module.log_result
    log_attempts: list[OrganizeResult] = []

    def flaky_log_result(result: OrganizeResult, **kwargs: Any) -> bool:
        log_attempts.append(result)
        if len(log_attempts) == 1:
            raise RuntimeError("日志意外失败")
        return real_log_result(result, **kwargs)

    notify_attempts: list[tuple[str, str]] = []

    def flaky_send(title: str, message: str) -> bool:
        notify_attempts.append((title, message))
        if len(notify_attempts) == 1:
            raise RuntimeError("通知服务不可用")
        return True

    monkeypatch.setattr("pouchy.logs.log_result", flaky_log_result)
    monkeypatch.setattr("pouchy.notify.send_notification", flaky_send)
    processed: list[str] = []

    def fake_organizer(root: Path, **kwargs: Any) -> OrganizeResult:
        name = kwargs["only"][0]
        processed.append(name)
        source = root / name
        destination = root / "文档" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.rename(destination)
        return OrganizeResult(
            root=root, moved=(MoveRecord(source=source, destination=destination),)
        )

    def run(root: Path, kwargs: dict[str, Any]) -> None:
        stop = threading.Event()
        report_result = kwargs["on_result"]

        def on_result(result: OrganizeResult) -> None:
            report_result(result)
            if len(processed) == 2:
                stop.set()

        watcher = Watcher(
            root,
            poll_interval=0.01,
            settle_seconds=0.02,
            max_workers=1,
            organizer=fake_organizer,
            on_result=on_result,
            on_error=kwargs["on_error"],
        )
        watcher.run(stop)

    _run_fast_watch(monkeypatch, run)

    assert main(["watch", str(downloads)]) == 0
    out = capsys.readouterr().out
    assert out.count("整理目录：") == 2
    assert sorted(processed) == ["first.pdf", "second.pdf"]

    assert len(log_attempts) == 2
    assert _wait_until(lambda: len(notify_attempts) == 2), "常驻通知没有在后台发送完成"
    persisted = read_recent(20)
    assert len(persisted) == 1
    second_result = log_attempts[1]
    assert persisted[0].path == str(second_result.moved[0].source)
    assert notify_attempts[1] == build_summary(second_result)


def test_watch_slow_notification_does_not_delay_discovery_or_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "first.pdf", "one")
    started = threading.Event()
    release = threading.Event()
    attempts: list[tuple[str, str]] = []

    def blocking_send(title: str, message: str) -> bool:
        attempts.append((title, message))
        started.set()
        release.wait(10)
        return True

    monkeypatch.setattr("pouchy.notify.send_notification", blocking_send)
    processed: list[str] = []

    def fake_organizer(root: Path, **kwargs: Any) -> OrganizeResult:
        name = kwargs["only"][0]
        processed.append(name)
        source = root / name
        destination = root / "文档" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.rename(destination)
        return OrganizeResult(
            root=root, moved=(MoveRecord(source=source, destination=destination),)
        )

    def fake_watch_directory(root: Path, **kwargs: Any) -> None:
        kwargs["on_start"]()
        stop = threading.Event()
        report_result = kwargs["on_result"]

        def on_result(result: OrganizeResult) -> None:
            report_result(result)
            if sorted(processed) == ["first.pdf", "second.pdf"]:
                stop.set()

        watcher = Watcher(
            root,
            poll_interval=0.01,
            settle_seconds=0.02,
            max_workers=1,
            organizer=fake_organizer,
            on_result=on_result,
            on_error=kwargs["on_error"],
        )
        watcher.run(stop)

    monkeypatch.setattr("pouchy.cli.watch_directory", fake_watch_directory)
    codes: list[int] = []
    cli_thread = threading.Thread(
        target=lambda: codes.append(main(["watch", str(downloads)])), daemon=True
    )
    started_at = time.monotonic()
    cli_thread.start()
    try:
        assert started.wait(2.0), "后台通知线程没有开始发送"
        _write(downloads / "second.pdf", "two")
        assert _wait_until(lambda: sorted(processed) == ["first.pdf", "second.pdf"]), (
            "通知发送阻塞时，新文件没有被发现并整理"
        )
        cli_thread.join(2.0)
        assert not cli_thread.is_alive(), "通知阻塞时常驻监控没有正常退出"
        assert time.monotonic() - started_at < 2.0
        assert codes == [0]
    finally:
        release.set()

    assert _wait_until(lambda: not _notification_threads_alive()), "通知线程在释放后没有退出"
    out = capsys.readouterr().out
    assert "second.pdf -> 文档/second.pdf" in out
    assert len(attempts) == 2


def test_watch_runtime_error_is_logged_as_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "broken.pdf", "broken")
    state = {"failed": False}

    def fake_organizer(root: Path, **kwargs: Any) -> OrganizeResult:
        name = kwargs["only"][0]
        source = root / name
        if not state["failed"]:
            state["failed"] = True
            raise TargetDirectoryError("无法创建目标目录：权限不足")
        destination = root / "文档" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.rename(destination)
        return OrganizeResult(
            root=root, moved=(MoveRecord(source=source, destination=destination),)
        )

    def run(root: Path, kwargs: dict[str, Any]) -> None:
        stop = threading.Event()
        report_result = kwargs["on_result"]

        def on_result(result: OrganizeResult) -> None:
            report_result(result)
            stop.set()

        watcher = Watcher(
            root,
            poll_interval=0.01,
            settle_seconds=0.02,
            max_workers=1,
            organizer=fake_organizer,
            on_result=on_result,
            on_error=kwargs["on_error"],
        )
        watcher.run(stop)

    _run_fast_watch(monkeypatch, run)

    assert main(["watch", str(downloads)]) == 0
    captured = capsys.readouterr()
    assert "错误：无法创建目标目录：权限不足（将继续监控）" in captured.err

    entries = read_recent(20)
    assert len(entries) == 2
    assert entries[0].action == ACTION_FAIL
    assert entries[0].path == str(downloads)
    assert entries[0].reason == "无法创建目标目录：权限不足"
    datetime.fromisoformat(entries[0].time)
    assert entries[1].action == ACTION_MOVE
    assert entries[1].path == str(downloads / "broken.pdf")


def _run_watch_until_first_result(root: Path, kwargs: dict[str, Any]) -> None:
    stop = threading.Event()
    report_result = kwargs["on_result"]

    def on_result(result: OrganizeResult) -> None:
        report_result(result)
        stop.set()

    watcher = Watcher(
        root,
        poll_interval=0.01,
        settle_seconds=0.02,
        max_workers=1,
        on_result=on_result,
        on_error=kwargs["on_error"],
        on_notice=kwargs["on_notice"],
    )
    watcher.run(stop)


def test_watch_records_occupancy_degradation_in_local_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class _DegradedDetector:
        def check(self, path: Path) -> OccupancyResult:
            return OccupancyResult(OccupancyState.UNKNOWN, "未找到 lsof 命令")

    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: _DegradedDetector())
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    _run_fast_watch(monkeypatch, _run_watch_until_first_result)

    assert main(["watch", str(downloads)]) == 0

    captured = capsys.readouterr()
    assert "提示：" in captured.err
    assert "未找到 lsof 命令" in captured.err
    entries = read_recent(20)
    notices = [entry for entry in entries if entry.action == ACTION_NOTICE]
    assert len(notices) == 1
    assert notices[0].path == str(downloads)
    assert notices[0].reason == degraded_notice("未找到 lsof 命令")
    datetime.fromisoformat(notices[0].time)
    assert any(
        entry.action == ACTION_MOVE and Path(entry.path).name == "report.pdf" for entry in entries
    )

    assert main(["logs"]) == 0
    out = capsys.readouterr().out
    assert "[降级]" in out
    assert str(downloads) in out


def test_watch_degradation_log_write_failure_keeps_monitoring_and_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class _DegradedDetector:
        def check(self, path: Path) -> OccupancyResult:
            return OccupancyResult(OccupancyState.UNKNOWN, "未找到 lsof 命令")

    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: _DegradedDetector())
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr("pouchy.logs.default_log_path", lambda: blocker / "pouchy.log")
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    _run_fast_watch(monkeypatch, _run_watch_until_first_result)

    assert main(["watch", str(downloads)]) == 0

    captured = capsys.readouterr()
    assert "提示：" in captured.err
    assert "未找到 lsof 命令" in captured.err
    assert "整理目录：" in captured.out
    assert (downloads / "文档" / "report.pdf").read_text(encoding="utf-8") == "report"
