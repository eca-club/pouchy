"""本地整理日志测试：位置、追加、滚动、读取与格式化。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from pouchy.logs import (
    ACTION_FAIL,
    ACTION_MOVE,
    ACTION_NOTICE,
    ACTION_SKIP,
    LogEntry,
    append_entries,
    default_log_path,
    format_entry,
    log_failure,
    log_notice,
    log_result,
    read_recent,
)
from pouchy.organizer import (
    REASON_MOVE_FAILED_PREFIX,
    REASON_UNKNOWN,
    MoveRecord,
    OrganizeResult,
    SkipRecord,
)

FIXED_TIME = datetime(2026, 12, 31, 15, 50, 6, tzinfo=timezone(timedelta(hours=8)))
EXPECTED_TIME = "2026-12-31T15:50:06+08:00"


def _entry(name: str, action: str = ACTION_SKIP) -> LogEntry:
    return LogEntry(time=EXPECTED_TIME, action=action, path=name, reason=REASON_UNKNOWN)


def test_default_log_path_follows_platform_conventions(tmp_path: Path) -> None:
    home = tmp_path / "home"
    local = tmp_path / "local"
    state = tmp_path / "state"

    assert default_log_path(system="win32", home=home, env={"LOCALAPPDATA": str(local)}) == (
        local / "pouchy" / "logs" / "pouchy.log"
    )
    assert default_log_path(system="win32", home=home, env={}) == (
        home / "AppData" / "Local" / "pouchy" / "logs" / "pouchy.log"
    )
    assert default_log_path(system="darwin", home=home, env={}) == (
        home / "Library" / "Logs" / "pouchy" / "pouchy.log"
    )
    assert default_log_path(system="linux", home=home, env={}) == (
        home / ".local" / "state" / "pouchy" / "logs" / "pouchy.log"
    )
    assert default_log_path(system="linux", home=home, env={"XDG_STATE_HOME": str(state)}) == (
        state / "pouchy" / "logs" / "pouchy.log"
    )


def test_default_log_path_ignores_relative_env_and_honours_override(tmp_path: Path) -> None:
    home = tmp_path / "home"
    override = tmp_path / "custom" / "pouchy.log"

    assert default_log_path(system="linux", home=home, env={"XDG_STATE_HOME": "relative"}) == (
        home / ".local" / "state" / "pouchy" / "logs" / "pouchy.log"
    )
    assert default_log_path(system="win32", home=home, env={"LOCALAPPDATA": "relative"}) == (
        home / "AppData" / "Local" / "pouchy" / "logs" / "pouchy.log"
    )
    assert default_log_path(system="linux", home=home, env={"POUCHY_LOG_FILE": str(override)}) == (
        override
    )
    assert default_log_path(system="win32", home=home, env={"POUCHY_LOG_FILE": "relative.log"}) == (
        home / "AppData" / "Local" / "pouchy" / "logs" / "pouchy.log"
    )


def test_log_result_records_time_action_path_and_reason(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "pouchy.log"
    source = tmp_path / "report.pdf"
    source.write_text("TOP-SECRET-CONTENT", encoding="utf-8")
    destination = tmp_path / "文档" / "report.pdf"
    overwritten_source = tmp_path / "photo.jpg"
    overwritten_destination = tmp_path / "图片" / "photo.jpg"
    result = OrganizeResult(
        root=tmp_path,
        moved=(
            MoveRecord(source=source, destination=destination),
            MoveRecord(
                source=overwritten_source, destination=overwritten_destination, overwritten=True
            ),
        ),
        skipped=(
            SkipRecord(path=tmp_path / "unknown.xyz", reason=REASON_UNKNOWN),
            SkipRecord(
                path=tmp_path / "broken.pdf", reason=f"{REASON_MOVE_FAILED_PREFIX}目标不可写"
            ),
        ),
    )

    assert log_result(result, path=log_file, now=lambda: FIXED_TIME) is True

    entries = read_recent(10, path=log_file)
    assert entries == [
        LogEntry(
            time=EXPECTED_TIME, action=ACTION_MOVE, path=str(source), destination=str(destination)
        ),
        LogEntry(
            time=EXPECTED_TIME,
            action=ACTION_MOVE,
            path=str(overwritten_source),
            destination=str(overwritten_destination),
            reason="已覆盖同名文件",
        ),
        LogEntry(
            time=EXPECTED_TIME,
            action=ACTION_SKIP,
            path=str(tmp_path / "unknown.xyz"),
            reason=REASON_UNKNOWN,
        ),
        LogEntry(
            time=EXPECTED_TIME,
            action=ACTION_FAIL,
            path=str(tmp_path / "broken.pdf"),
            reason=f"{REASON_MOVE_FAILED_PREFIX}目标不可写",
        ),
    ]
    raw = log_file.read_text(encoding="utf-8")
    assert "TOP-SECRET-CONTENT" not in raw
    assert "移动失败：目标不可写" in raw
    assert len(raw.splitlines()) == 4


def test_log_result_without_entries_creates_no_file(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "pouchy.log"

    assert log_result(OrganizeResult(root=tmp_path), path=log_file) is True
    assert not log_file.exists()


def test_log_result_uses_default_log_path(tmp_path: Path) -> None:
    result = OrganizeResult(
        root=tmp_path,
        moved=(MoveRecord(source=tmp_path / "a.pdf", destination=tmp_path / "文档" / "a.pdf"),),
    )

    assert log_result(result, now=lambda: FIXED_TIME) is True

    entries = read_recent(5)
    assert len(entries) == 1
    assert entries[0].time == EXPECTED_TIME
    assert entries[0].path == str(tmp_path / "a.pdf")


def test_append_entries_rotates_once_when_size_limit_is_reached(tmp_path: Path) -> None:
    log_file = tmp_path / "pouchy.log"
    first = _entry("first.txt")
    second = _entry("second.txt")
    third = _entry("third.txt")

    assert append_entries([first], path=log_file) is True
    first_size = log_file.stat().st_size
    assert append_entries([second], path=log_file, max_bytes=first_size + 1) is True

    backup = log_file.with_name("pouchy.log.1")
    assert backup.read_text(encoding="utf-8").splitlines() == [
        '{"time":"2026-12-31T15:50:06+08:00","action":"skip","path":"first.txt",'
        f'"reason":"{REASON_UNKNOWN}"}}'
    ]
    assert read_recent(10, path=log_file) == [first, second]
    assert read_recent(1, path=log_file) == [second]
    assert not log_file.with_name("pouchy.log.2").exists()

    assert append_entries([third], path=log_file, max_bytes=10_000) is True
    assert read_recent(10, path=log_file) == [first, second, third]
    assert read_recent(2, path=log_file) == [second, third]
    assert sorted(item.name for item in tmp_path.iterdir()) == ["pouchy.log", "pouchy.log.1"]


def test_read_recent_fills_from_backup_when_limit_exceeds_current_entries(tmp_path: Path) -> None:
    log_file = tmp_path / "pouchy.log"
    backup = log_file.with_name("pouchy.log.1")
    older = [_entry("b1.txt"), _entry("b2.txt"), _entry("b3.txt")]
    current = [_entry("c1.txt"), _entry("c2.txt")]
    assert append_entries(older, path=backup) is True
    assert append_entries(current, path=log_file) is True

    assert read_recent(10, path=log_file) == older + current
    assert read_recent(4, path=log_file) == [older[1], older[2], *current]
    assert read_recent(2, path=log_file) == current
    assert read_recent(1, path=log_file) == [current[1]]

    log_file.unlink()
    assert read_recent(2, path=log_file) == older[1:]


def test_append_entries_writes_oversized_batch_without_failing(tmp_path: Path) -> None:
    log_file = tmp_path / "pouchy.log"

    assert append_entries([_entry("single.txt")], path=log_file, max_bytes=1) is True
    assert read_recent(5, path=log_file) == [_entry("single.txt")]


def test_log_write_failure_returns_false_without_raising(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("keep", encoding="utf-8")
    result = OrganizeResult(
        root=tmp_path,
        moved=(MoveRecord(source=tmp_path / "a.pdf", destination=tmp_path / "文档" / "a.pdf"),),
    )

    assert log_result(result, path=blocker / "pouchy.log", now=lambda: FIXED_TIME) is False
    assert blocker.read_text(encoding="utf-8") == "keep"


def test_log_failure_records_runtime_error_entry(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "pouchy.log"

    assert (
        log_failure(
            tmp_path,
            "无法读取整理目录：拒绝访问",
            log_path=log_file,
            now=lambda: FIXED_TIME,
        )
        is True
    )
    assert read_recent(5, path=log_file) == [
        LogEntry(
            time=EXPECTED_TIME,
            action=ACTION_FAIL,
            path=str(tmp_path),
            reason="无法读取整理目录：拒绝访问",
        )
    ]

    blocker = tmp_path / "blocker"
    blocker.write_text("keep", encoding="utf-8")
    assert (
        log_failure(tmp_path, "原因", log_path=blocker / "pouchy.log", now=lambda: FIXED_TIME)
        is False
    )


def test_log_notice_records_action_time_scope_and_reason(tmp_path: Path) -> None:
    log_file = tmp_path / "pouchy.log"
    scope = tmp_path / "downloads"
    reason = "文件占用检测不可用（未找到 lsof 命令），已降级"

    assert log_notice(scope, reason, log_path=log_file, now=lambda: FIXED_TIME) is True

    assert read_recent(5, path=log_file) == [
        LogEntry(time=EXPECTED_TIME, action=ACTION_NOTICE, path=str(scope), reason=reason)
    ]
    assert format_entry(read_recent(1, path=log_file)[0]) == (
        f"{EXPECTED_TIME} [降级] {scope}：{reason}"
    )


def test_log_notice_write_failure_returns_false(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    assert log_notice(tmp_path, "降级", log_path=blocker / "pouchy.log") is False


def test_read_recent_returns_empty_for_missing_unreadable_or_empty_limit(tmp_path: Path) -> None:
    missing = tmp_path / "missing.log"
    assert read_recent(path=missing) == []
    assert read_recent(0, path=missing) == []

    directory = tmp_path / "directory.log"
    directory.mkdir()
    assert read_recent(path=directory) == []

    invalid_utf8 = tmp_path / "invalid.log"
    invalid_utf8.write_bytes(b"\xff\xfe\n")
    assert read_recent(path=invalid_utf8) == []

    valid = tmp_path / "valid.log"
    append_entries([_entry("a.txt")], path=valid)
    assert read_recent(0, path=valid) == []
    assert read_recent(-1, path=valid) == []


def test_read_recent_skips_malformed_lines_and_returns_latest(tmp_path: Path) -> None:
    log_file = tmp_path / "pouchy.log"
    log_file.write_text(
        "\n".join(
            [
                "not json",
                "",
                "[]",
                '{"time": 1, "action": "move", "path": "bad-time"}',
                '{"time": "t1", "action": "move", "path": "a", "destination": "b"}',
                '{"time": "t2", "action": "move", "path": "c", "destination": 5}',
                '{"time": "t2b", "action": "skip", "path": "c", "reason": 5}',
                '{"time": "t3", "action": "skip", "path": "d", "reason": "r"}',
                '{"time": "t4", "action": "move", "path": "e", "destination": "f", "reason": null}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    assert read_recent(10, path=log_file) == [
        LogEntry(time="t1", action="move", path="a", destination="b"),
        LogEntry(time="t3", action="skip", path="d", reason="r"),
        LogEntry(time="t4", action="move", path="e", destination="f"),
    ]
    assert read_recent(2, path=log_file) == [
        LogEntry(time="t3", action="skip", path="d", reason="r"),
        LogEntry(time="t4", action="move", path="e", destination="f"),
    ]


def test_format_entry_renders_each_action() -> None:
    assert (
        format_entry(
            LogEntry(
                time="t", action=ACTION_MOVE, path="a", destination="b", reason="已覆盖同名文件"
            )
        )
        == "t [移动] a -> b（已覆盖同名文件）"
    )
    assert format_entry(LogEntry(time="t", action=ACTION_MOVE, path="a")) == "t [移动] a"
    assert format_entry(LogEntry(time="t", action=ACTION_SKIP, path="a", reason="r")) == (
        "t [跳过] a：r"
    )
    assert format_entry(LogEntry(time="t", action=ACTION_SKIP, path="a")) == "t [跳过] a"
    assert format_entry(LogEntry(time="t", action=ACTION_FAIL, path="a", reason="移动失败：x")) == (
        "t [失败] a：移动失败：x"
    )
    assert format_entry(LogEntry(time="t", action=ACTION_NOTICE, path="a", reason="降级")) == (
        "t [降级] a：降级"
    )
    assert format_entry(LogEntry(time="t", action="custom", path="a")) == "t [custom] a"
