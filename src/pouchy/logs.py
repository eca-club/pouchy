"""本地整理日志：记录每次移动、跳过、失败与降级提示，支持滚动与按条数读取。

日志仅保存在本机，每行一条 JSON 记录，只包含时间、动作、路径与原因，
不记录文件内容，也不发起任何网络请求。降级提示的 ``path`` 为整理或监控目录
（范围），``reason`` 为降级原因与保守处理说明。
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pouchy.organizer import REASON_MOVE_FAILED_PREFIX, OrganizeResult

MAX_LOG_BYTES = 1024 * 1024
LOG_BACKUP_SUFFIX = ".1"
DEFAULT_RECENT_LINES = 20

ACTION_MOVE = "move"
ACTION_SKIP = "skip"
ACTION_FAIL = "fail"
ACTION_NOTICE = "notice"

_REASON_OVERWRITTEN = "已覆盖同名文件"
_ACTION_LABELS = {
    ACTION_MOVE: "移动",
    ACTION_SKIP: "跳过",
    ACTION_FAIL: "失败",
    ACTION_NOTICE: "降级",
}
_LOG_FILE_ENV = "POUCHY_LOG_FILE"


@dataclass(frozen=True)
class LogEntry:
    """一条整理日志记录。"""

    time: str
    action: str
    path: str
    destination: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, str]:
        data = {"time": self.time, "action": self.action, "path": self.path}
        if self.destination is not None:
            data["destination"] = self.destination
        if self.reason is not None:
            data["reason"] = self.reason
        return data


def default_log_path(
    *,
    system: str | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """返回当前系统默认的日志文件位置；环境变量可覆盖（仅接受绝对路径）。"""
    system = sys.platform if system is None else system
    home = Path.home() if home is None else Path(home)
    env = os.environ if env is None else env

    override = _absolute_env_path(env.get(_LOG_FILE_ENV))
    if override is not None:
        return override
    if system.startswith("win"):
        base = _absolute_env_path(env.get("LOCALAPPDATA")) or home / "AppData" / "Local"
        return base / "pouchy" / "logs" / "pouchy.log"
    if system == "darwin":
        return home / "Library" / "Logs" / "pouchy" / "pouchy.log"
    state_home = _absolute_env_path(env.get("XDG_STATE_HOME")) or home / ".local" / "state"
    return state_home / "pouchy" / "logs" / "pouchy.log"


def _absolute_env_path(value: str | None) -> Path | None:
    if not value:
        return None
    path = Path(value)
    if path.is_absolute():
        return path
    return None


def log_result(
    result: OrganizeResult,
    *,
    path: Path | None = None,
    now: Callable[[], datetime] | None = None,
    max_bytes: int = MAX_LOG_BYTES,
) -> bool:
    """把一次整理的结果逐条追加到日志；写入失败返回 ``False``，不抛出。"""
    timestamp = _timestamp(now)
    entries: list[LogEntry] = []
    for record in result.moved:
        entries.append(
            LogEntry(
                time=timestamp,
                action=ACTION_MOVE,
                path=str(record.source),
                destination=str(record.destination),
                reason=_REASON_OVERWRITTEN if record.overwritten else None,
            )
        )
    for skip in result.skipped:
        is_failure = skip.reason.startswith(REASON_MOVE_FAILED_PREFIX)
        entries.append(
            LogEntry(
                time=timestamp,
                action=ACTION_FAIL if is_failure else ACTION_SKIP,
                path=str(skip.path),
                reason=skip.reason,
            )
        )
    return append_entries(entries, path=path, max_bytes=max_bytes)


def log_failure(
    path: Path | str,
    reason: str,
    *,
    log_path: Path | None = None,
    now: Callable[[], datetime] | None = None,
    max_bytes: int = MAX_LOG_BYTES,
) -> bool:
    """追加一条运行级失败记录（如目录不可读、目标目录不可用）；写入失败返回 ``False``。"""
    entry = LogEntry(time=_timestamp(now), action=ACTION_FAIL, path=str(path), reason=reason)
    return append_entries([entry], path=log_path, max_bytes=max_bytes)


def log_notice(
    scope: Path | str,
    reason: str,
    *,
    log_path: Path | None = None,
    now: Callable[[], datetime] | None = None,
    max_bytes: int = MAX_LOG_BYTES,
) -> bool:
    """追加一条占用检测降级提示记录；``scope`` 为整理或监控目录；写入失败返回 ``False``。"""
    entry = LogEntry(time=_timestamp(now), action=ACTION_NOTICE, path=str(scope), reason=reason)
    return append_entries([entry], path=log_path, max_bytes=max_bytes)


def _timestamp(now: Callable[[], datetime] | None) -> str:
    return (datetime.now().astimezone() if now is None else now()).isoformat(timespec="seconds")


def append_entries(
    entries: Iterable[LogEntry],
    *,
    path: Path | None = None,
    max_bytes: int = MAX_LOG_BYTES,
) -> bool:
    """追加日志记录；超过 ``max_bytes`` 时滚动为一份 ``.1`` 备份，失败返回 ``False``。"""
    path = default_log_path() if path is None else Path(path)
    lines = [
        json.dumps(entry.to_dict(), ensure_ascii=False, separators=(",", ":")) for entry in entries
    ]
    if not lines:
        return True
    payload = ("\n".join(lines) + "\n").encode("utf-8", errors="replace")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if (
            path.exists()
            and path.stat().st_size > 0
            and path.stat().st_size + len(payload) > max_bytes
        ):
            backup = path.with_name(path.name + LOG_BACKUP_SUFFIX)
            os.replace(path, backup)
        with path.open("ab") as handle:
            handle.write(payload)
    except (OSError, UnicodeError):
        return False
    return True


def read_recent(limit: int = DEFAULT_RECENT_LINES, *, path: Path | None = None) -> list[LogEntry]:
    """读取最近 ``limit`` 条有效日志；当前文件不足时补读 ``.1`` 备份。"""
    if limit <= 0:
        return []
    path = default_log_path() if path is None else Path(path)
    entries = _read_entries(path)
    if len(entries) < limit:
        backup = path.with_name(path.name + LOG_BACKUP_SUFFIX)
        entries = _read_entries(backup) + entries
    return entries[-limit:]


def _read_entries(path: Path) -> list[LogEntry]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return []
    entries: list[LogEntry] = []
    for line in lines:
        entry = _parse_entry(line)
        if entry is not None:
            entries.append(entry)
    return entries


def _parse_entry(line: str) -> LogEntry | None:
    if not line.strip():
        return None
    try:
        data = json.loads(line)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    time = data.get("time")
    action = data.get("action")
    path = data.get("path")
    destination = data.get("destination")
    reason = data.get("reason")
    if not all(isinstance(value, str) for value in (time, action, path)):
        return None
    if destination is not None and not isinstance(destination, str):
        return None
    if reason is not None and not isinstance(reason, str):
        return None
    return LogEntry(time=time, action=action, path=path, destination=destination, reason=reason)


def format_entry(entry: LogEntry) -> str:
    """把一条日志格式化为可读文本。"""
    label = _ACTION_LABELS.get(entry.action, entry.action)
    text = f"{entry.time} [{label}] {entry.path}"
    if entry.action == ACTION_MOVE:
        if entry.destination is not None:
            text += f" -> {entry.destination}"
        if entry.reason:
            text += f"（{entry.reason}）"
        return text
    if entry.reason:
        text += f"：{entry.reason}"
    return text
