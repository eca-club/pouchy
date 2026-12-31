"""命令行日志查看与整理结果接入测试。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from pouchy import logs as logs_module
from pouchy.cli import main
from pouchy.logs import ACTION_FAIL, ACTION_MOVE, ACTION_SKIP, LogEntry, append_entries
from pouchy.organizer import REASON_UNKNOWN


def _write(path: Path, content: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _isolated_default_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "pouchy.config.default_config_path",
        lambda: tmp_path / "missing-user-config.toml",
    )


def test_single_run_records_each_outcome_and_logs_command_shows_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "SECRET-CONTENT")
    _write(downloads / "photo.png", "png")
    _write(downloads / "unknown.xyz", "xyz")
    _write(downloads / "broken.pdf", "broken")
    real_rename = __import__("os").rename

    def flaky_rename(src: object, dst: object) -> None:
        if Path(src).name == "broken.pdf":
            raise PermissionError("目标不可写")
        real_rename(src, dst)

    monkeypatch.setattr("pouchy.organizer.os.rename", flaky_rename)

    assert main([str(downloads)]) == 0
    summary_out = capsys.readouterr().out
    assert "移动 2 个文件，跳过 2 个文件" in summary_out

    log_file = logs_module.default_log_path()
    raw = log_file.read_text(encoding="utf-8")
    assert "SECRET-CONTENT" not in raw
    entries = logs_module.read_recent(10)
    assert [(entry.action, Path(entry.path).name) for entry in entries] == [
        (ACTION_MOVE, "photo.png"),
        (ACTION_MOVE, "report.pdf"),
        (ACTION_SKIP, "unknown.xyz"),
        (ACTION_FAIL, "broken.pdf"),
    ]
    for entry in entries:
        datetime.fromisoformat(entry.time)

    moved_report = next(entry for entry in entries if entry.path.endswith("report.pdf"))
    assert moved_report.destination is not None
    assert Path(moved_report.destination) == downloads / "文档" / "report.pdf"
    unknown = next(entry for entry in entries if entry.path.endswith("unknown.xyz"))
    assert unknown.reason == REASON_UNKNOWN
    failed = next(entry for entry in entries if entry.path.endswith("broken.pdf"))
    assert failed.reason is not None
    assert "移动失败：目标不可写" in failed.reason

    assert main(["logs"]) == 0
    out = capsys.readouterr().out
    assert f"日志文件：{log_file}" in out
    assert "[移动]" in out
    assert "photo.png ->" in out
    assert "[跳过] " in out
    assert "unknown.xyz：无法识别的文件类型" in out
    assert "[失败] " in out
    assert "broken.pdf：移动失败：目标不可写" in out


def test_logs_command_limits_entries_and_prints_path_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log_file = logs_module.default_log_path()
    entries = [
        LogEntry(time="t1", action=ACTION_SKIP, path="first.txt", reason=REASON_UNKNOWN),
        LogEntry(time="t2", action=ACTION_MOVE, path="second.txt", destination="b/second.txt"),
        LogEntry(time="t3", action=ACTION_FAIL, path="third.txt", reason="移动失败：x"),
    ]
    assert append_entries(entries, path=log_file) is True

    assert main(["logs", "-n", "2"]) == 0
    out = capsys.readouterr().out
    assert f"日志文件：{log_file}" in out
    assert "first.txt" not in out
    assert "t2 [移动] second.txt -> b/second.txt" in out
    assert "t3 [失败] third.txt：移动失败：x" in out

    assert main(["logs", "--lines", "1"]) == 0
    out = capsys.readouterr().out
    assert "second.txt" not in out
    assert "t3 [失败] third.txt：移动失败：x" in out

    assert main(["logs", "--path"]) == 0
    out = capsys.readouterr().out
    assert out.strip() == str(log_file)


def test_logs_command_without_log_file_reports_path_and_empty_state(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log_file = logs_module.default_log_path()

    assert main(["logs"]) == 0
    out = capsys.readouterr().out
    assert f"日志文件：{log_file}" in out
    assert "暂无日志。" in out


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_logs_command_rejects_invalid_line_count(
    capsys: pytest.CaptureFixture[str], value: str
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["logs", "-n", value])

    assert exc_info.value.code == 2
    captured = capsys.readouterr()
    assert "必须是正整数" in captured.err
    assert captured.out == ""


def test_help_lists_logs_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "logs" in out
    assert "pouchy logs [-n 条数] [--path]" in out
    assert "watch" in out

    with pytest.raises(SystemExit) as exc_info:
        main(["logs", "--help"])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "usage: pouchy logs" in out
    assert "--lines" in out
    assert "--path" in out


def test_single_run_sends_one_notification_with_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    _write(downloads / "unknown.xyz", "xyz")
    sent: list[tuple[str, str]] = []

    def fake_send(title: str, message: str) -> bool:
        sent.append((title, message))
        return True

    monkeypatch.setattr("pouchy.notify.send_notification", fake_send)

    assert main([str(downloads)]) == 0
    capsys.readouterr()

    assert len(sent) == 1
    title, message = sent[0]
    assert title == "Pouchy 整理完成"
    assert f"整理目录：{downloads}" in message
    assert "移动 1 个文件，跳过 1 个文件" in message


def test_notification_failure_does_not_block_organizing_or_report_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")

    def failing_send(title: str, message: str) -> bool:
        raise RuntimeError("通知服务不可用")

    monkeypatch.setattr("pouchy.notify.send_notification", failing_send)

    assert main([str(downloads)]) == 0
    captured = capsys.readouterr()
    assert "移动 1 个文件，跳过 0 个文件" in captured.out
    assert captured.err == ""
    assert (downloads / "文档" / "report.pdf").is_file()
    assert not (downloads / "report.pdf").exists()


def test_log_write_failure_does_not_block_organizing_or_report_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    blocker = _write(tmp_path / "blocker", "not a directory")
    monkeypatch.setattr("pouchy.logs.default_log_path", lambda: blocker / "pouchy.log")

    assert main([str(downloads)]) == 0
    captured = capsys.readouterr()
    assert "移动 1 个文件，跳过 0 个文件" in captured.out
    assert captured.err == ""
    assert (downloads / "文档" / "report.pdf").is_file()
    assert blocker.read_text(encoding="utf-8") == "not a directory"
