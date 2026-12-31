"""桌面通知测试：三平台命令构造、失败静默降级与摘要内容。"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from pouchy.notify import (
    NOTIFICATION_TITLE,
    NOTIFY_THREAD_NAME,
    NOTIFY_TIMEOUT_SECONDS,
    NotificationDispatcher,
    build_summary,
    notify_result,
    send_notification,
)
from pouchy.organizer import (
    REASON_MOVE_FAILED_PREFIX,
    REASON_UNKNOWN,
    MoveRecord,
    OrganizeResult,
    SkipRecord,
)


class FakeRunner:
    def __init__(self, returncode: int = 0, error: BaseException | None = None) -> None:
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.returncode = returncode
        self.error = error

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), kwargs))
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(argv, self.returncode, stdout="", stderr="")


def _which(available: dict[str, str]) -> Any:
    return lambda name: available.get(name)


def _result(tmp_path: Path, *, with_failure: bool = False) -> OrganizeResult:
    skipped = [SkipRecord(path=tmp_path / "unknown.xyz", reason=REASON_UNKNOWN)]
    if with_failure:
        skipped.append(
            SkipRecord(
                path=tmp_path / "broken.pdf", reason=f"{REASON_MOVE_FAILED_PREFIX}目标不可写"
            )
        )
    return OrganizeResult(
        root=tmp_path,
        moved=(
            MoveRecord(
                source=tmp_path / "report.pdf", destination=tmp_path / "文档" / "report.pdf"
            ),
        ),
        skipped=tuple(skipped),
    )


def test_build_summary_includes_counts_and_failure_note(tmp_path: Path) -> None:
    title, message = build_summary(_result(tmp_path, with_failure=True))

    assert title == NOTIFICATION_TITLE
    assert f"整理目录：{tmp_path}" in message
    assert "移动 1 个文件，跳过 2 个文件（其中失败 1 个）" in message

    _, plain_message = build_summary(_result(tmp_path))
    assert "移动 1 个文件，跳过 1 个文件" in plain_message
    assert "失败" not in plain_message


def test_send_notification_linux_uses_notify_send() -> None:
    runner = FakeRunner()

    assert (
        send_notification(
            "标题",
            "正文",
            system="linux",
            runner=runner,
            which=_which({"notify-send": "/usr/bin/notify-send"}),
        )
        is True
    )

    assert len(runner.calls) == 1
    argv, kwargs = runner.calls[0]
    assert argv == ["/usr/bin/notify-send", "--app-name=Pouchy", "标题", "正文"]
    assert kwargs["timeout"] == NOTIFY_TIMEOUT_SECONDS
    assert kwargs["check"] is False
    assert kwargs["capture_output"] is True
    assert "creationflags" not in kwargs


def test_send_notification_linux_missing_notify_send_degrades_silently() -> None:
    runner = FakeRunner()

    assert (
        send_notification("标题", "正文", system="linux", runner=runner, which=_which({})) is False
    )
    assert runner.calls == []


def test_send_notification_nonzero_exit_returns_false() -> None:
    runner = FakeRunner(returncode=1)

    assert (
        send_notification(
            "标题",
            "正文",
            system="linux",
            runner=runner,
            which=_which({"notify-send": "/usr/bin/notify-send"}),
        )
        is False
    )


@pytest.mark.parametrize(
    "error",
    [OSError("无法启动通知程序"), subprocess.TimeoutExpired(["notify-send"], 5)],
)
def test_send_notification_runner_errors_return_false(error: BaseException) -> None:
    runner = FakeRunner(error=error)

    assert (
        send_notification(
            "标题",
            "正文",
            system="linux",
            runner=runner,
            which=_which({"notify-send": "/usr/bin/notify-send"}),
        )
        is False
    )
    assert len(runner.calls) == 1


def test_send_notification_windows_uses_powershell_toast_with_env() -> None:
    runner = FakeRunner()

    assert (
        send_notification(
            "标题",
            "正文",
            system="win32",
            runner=runner,
            which=_which({"powershell": "C:/Windows/powershell.exe", "pwsh": "C:/pwsh.exe"}),
            env={"BASE": "1"},
        )
        is True
    )

    assert len(runner.calls) == 1
    argv, kwargs = runner.calls[0]
    assert argv[0] == "C:/Windows/powershell.exe"
    assert argv[1:4] == ["-NoProfile", "-NonInteractive", "-Command"]
    assert "Windows.UI.Notifications" in argv[-1]
    assert kwargs["env"] == {
        "BASE": "1",
        "POUCHY_NOTIFY_TITLE": "标题",
        "POUCHY_NOTIFY_MESSAGE": "正文",
    }
    assert "creationflags" in kwargs


def test_send_notification_windows_falls_back_to_pwsh() -> None:
    runner = FakeRunner()

    assert (
        send_notification(
            "标题",
            "正文",
            system="win32",
            runner=runner,
            which=_which({"pwsh": "C:/pwsh.exe"}),
        )
        is True
    )
    assert runner.calls[0][0][0] == "C:/pwsh.exe"


def test_send_notification_windows_missing_shell_returns_false() -> None:
    runner = FakeRunner()

    assert (
        send_notification("标题", "正文", system="win32", runner=runner, which=_which({})) is False
    )
    assert runner.calls == []


def test_send_notification_macos_uses_osascript() -> None:
    runner = FakeRunner()

    assert (
        send_notification(
            "标题",
            "正文",
            system="darwin",
            runner=runner,
            which=_which({"osascript": "/usr/bin/osascript"}),
        )
        is True
    )

    argv, _ = runner.calls[0]
    assert argv[:3] == ["/usr/bin/osascript", "-e", argv[2]]
    assert "display notification" in argv[2]
    assert argv[3:] == ["标题", "正文"]


def test_send_notification_macos_missing_osascript_returns_false() -> None:
    runner = FakeRunner()

    assert (
        send_notification("标题", "正文", system="darwin", runner=runner, which=_which({})) is False
    )
    assert runner.calls == []


def test_notify_result_builds_summary_and_calls_sender(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _result(tmp_path, with_failure=True)
    sent: list[tuple[str, str]] = []

    def fake_send(title: str, message: str) -> bool:
        sent.append((title, message))
        return True

    monkeypatch.setattr("pouchy.notify.send_notification", fake_send)

    assert notify_result(result) is True
    assert sent == [build_summary(result)]


def test_notify_result_swallows_sender_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_send(title: str, message: str) -> bool:
        raise RuntimeError("通知服务不可用")

    monkeypatch.setattr("pouchy.notify.send_notification", failing_send)

    assert notify_result(_result(tmp_path)) is False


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


def test_dispatcher_sends_in_background_and_continues_after_sender_error(
    tmp_path: Path,
) -> None:
    result = _result(tmp_path)
    sent: list[tuple[str, str]] = []

    def flaky_sender(title: str, message: str) -> bool:
        sent.append((title, message))
        if len(sent) == 1:
            raise RuntimeError("第一条通知发送失败")
        return True

    dispatcher = NotificationDispatcher(sender=flaky_sender)
    assert dispatcher.submit(result) is True
    assert dispatcher.submit(result) is True
    assert _wait_until(lambda: len(sent) == 2), "后台线程没有继续发送后续通知"
    assert sent == [build_summary(result), build_summary(result)]

    dispatcher.close()
    assert _wait_until(lambda: not _notification_threads_alive()), "通知线程没有退出"


def test_dispatcher_drops_when_queue_full_or_closed_and_does_not_wait_for_blocked_sender(
    tmp_path: Path,
) -> None:
    result = _result(tmp_path)
    started = threading.Event()
    release = threading.Event()

    def blocking_sender(title: str, message: str) -> bool:
        started.set()
        release.wait(10)
        return True

    dispatcher = NotificationDispatcher(sender=blocking_sender, max_pending=1)
    try:
        assert dispatcher.submit(result) is True
        assert started.wait(2.0), "后台通知线程没有开始发送"
        assert dispatcher.submit(result) is True
        assert dispatcher.submit(result) is False

        close_started = time.monotonic()
        dispatcher.close(timeout=0.05)
        assert time.monotonic() - close_started < 1.0
        assert dispatcher.submit(result) is False
    finally:
        release.set()
    assert _wait_until(lambda: not _notification_threads_alive()), "通知线程释放后没有退出"


def test_dispatcher_ignores_unsummarizable_results(tmp_path: Path) -> None:
    dispatcher = NotificationDispatcher()
    try:
        assert dispatcher.submit(object()) is False  # type: ignore[arg-type]
    finally:
        dispatcher.close()
    assert not _notification_threads_alive()
