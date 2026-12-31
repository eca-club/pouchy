"""整理完成后的桌面通知：使用平台原生方式，尽力而为，不可用时静默降级。

- Windows：PowerShell 的 Windows.UI.Notifications Toast
- macOS：osascript 的 display notification
- Linux：notify-send

通知只发送本次整理的摘要，不包含文件内容，不发起网络请求。
"""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pouchy.organizer import REASON_MOVE_FAILED_PREFIX, OrganizeResult

NOTIFICATION_TITLE = "Pouchy 整理完成"
NOTIFY_TIMEOUT_SECONDS = 5
DEFAULT_NOTIFICATION_QUEUE_LIMIT = 16
NOTIFY_THREAD_NAME = "pouchy-notify"

_WINDOWS_TOAST_SCRIPT = "; ".join(
    [
        "$ErrorActionPreference = 'Stop'",
        "try {",
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "ContentType = WindowsRuntime] | Out-Null",
        "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02)",
        "$texts = $template.GetElementsByTagName('text')",
        "$texts.Item(0).AppendChild($template.CreateTextNode($env:POUCHY_NOTIFY_TITLE)) | Out-Null",
        "$texts.Item(1).AppendChild($template.CreateTextNode($env:POUCHY_NOTIFY_MESSAGE)) "
        "| Out-Null",
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $template",
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Pouchy')"
        ".Show($toast)",
        "} catch { exit 1 }",
    ]
)

_MACOS_SCRIPT = (
    "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
)
_WINDOWS_TITLE_ENV = "POUCHY_NOTIFY_TITLE"
_WINDOWS_MESSAGE_ENV = "POUCHY_NOTIFY_MESSAGE"


def build_summary(result: OrganizeResult) -> tuple[str, str]:
    """构造通知标题与正文：包含移动与跳过数量，有移动失败时注明失败数量。"""
    failed = sum(1 for item in result.skipped if item.reason.startswith(REASON_MOVE_FAILED_PREFIX))
    counts = f"移动 {result.moved_count} 个文件，跳过 {result.skipped_count} 个文件"
    if failed:
        counts += f"（其中失败 {failed} 个）"
    return NOTIFICATION_TITLE, f"整理目录：{result.root}\n{counts}"


def notify_result(result: OrganizeResult) -> bool:
    """发送整理结果通知；任何异常都被吞掉，返回是否成功。"""
    title, message = build_summary(result)
    try:
        return send_notification(title, message)
    except Exception:
        return False


def send_notification(
    title: str,
    message: str,
    *,
    system: str | None = None,
    runner: Callable[..., Any] | None = None,
    which: Callable[[str], str | None] | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """通过当前平台的原生通知能力发送一条通知；不可用或失败时返回 ``False``。"""
    system = sys.platform if system is None else system
    which = shutil.which if which is None else which
    runner = subprocess.run if runner is None else runner
    try:
        command = _notification_command(system, title, message, which)
        if command is None:
            return False
        argv, extra_env = command
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": NOTIFY_TIMEOUT_SECONDS,
            "check": False,
        }
        if extra_env is not None:
            base_env = os.environ if env is None else env
            kwargs["env"] = {**base_env, **extra_env}
        if system.startswith("win"):
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        completed = runner(argv, **kwargs)
        return bool(completed.returncode == 0)
    except Exception:
        # 通知只是附加能力：找不到程序、超时、权限或系统不支持都静默降级，不影响整理。
        return False


class NotificationDispatcher:
    """在后台守护线程中异步发送整理通知，``submit`` 不阻塞调用方。

    通知按提交顺序串行发送；发送异常静默忽略。待发送队列最多保留
    ``max_pending`` 条，超出时丢弃新通知。``close`` 只做短暂等待，
    即使发送线程正卡在通知程序上，也不会阻塞进程退出。
    """

    def __init__(
        self,
        *,
        sender: Callable[[str, str], Any] | None = None,
        max_pending: int = DEFAULT_NOTIFICATION_QUEUE_LIMIT,
    ) -> None:
        self._sender = sender
        self._max_pending = max(1, max_pending)
        self._queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def submit(self, result: OrganizeResult) -> bool:
        """把整理结果排入后台通知队列；队列已满或已关闭时返回 ``False``。"""
        try:
            title, message = build_summary(result)
        except Exception:
            return False
        with self._lock:
            if self._stop.is_set() or self._queue.qsize() >= self._max_pending:
                return False
            self._queue.put_nowait((title, message))
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name=NOTIFY_THREAD_NAME, daemon=True
                )
                self._thread.start()
        return True

    def _run(self) -> None:
        while True:
            try:
                title, message = self._queue.get(timeout=0.05)
            except queue.Empty:
                if self._stop.is_set():
                    return
                continue
            try:
                sender = send_notification if self._sender is None else self._sender
                sender(title, message)
            except Exception:
                pass  # 通知是附加能力：发送失败或异常都静默跳过

    def close(self, *, timeout: float = 0.2) -> None:
        """停止接收新通知并短暂等待后台线程；线程是守护线程，不会被卡住而阻止退出。"""
        with self._lock:
            self._stop.set()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout)
            except RuntimeError:
                pass  # 线程未能启动时无需等待


def _notification_command(
    system: str,
    title: str,
    message: str,
    which: Callable[[str], str | None],
) -> tuple[list[str], dict[str, str] | None] | None:
    if system.startswith("win"):
        shell = which("powershell") or which("pwsh")
        if shell is None:
            return None
        argv: Sequence[str] = [
            shell,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            _WINDOWS_TOAST_SCRIPT,
        ]
        return list(argv), {_WINDOWS_TITLE_ENV: title, _WINDOWS_MESSAGE_ENV: message}
    if system == "darwin":
        osascript = which("osascript")
        if osascript is None:
            return None
        return [osascript, "-e", _MACOS_SCRIPT, title, message], None
    notify_send = which("notify-send")
    if notify_send is None:
        return None
    return [notify_send, "--app-name=Pouchy", title, message], None
