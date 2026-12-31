"""命令行入口测试。"""

from __future__ import annotations

import errno
import logging
import os
from pathlib import Path

import pytest

from pouchy import __version__
from pouchy.autostart import LINUX_DESKTOP_FILENAME, AutostartError, AutostartState, LinuxAutostart
from pouchy.cli import main
from pouchy.occupancy import OccupancyResult, OccupancyState, degraded_notice
from pouchy.organizer import MoveRecord, OrganizeResult, TargetDirectoryError
from pouchy.watch import InstanceLock, WatchError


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


def test_version_flag_prints_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--version"])

    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"pouchy {__version__}"


def test_help_flag_prints_usage_with_path_argument(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "usage: pouchy" in out
    assert "Pouchy 仓鼠管家" in out
    assert "默认下载目录" in out
    assert "--config" in out


def test_no_argument_organizes_default_download_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path / "report.pdf", "report")
    monkeypatch.setattr("pouchy.cli.default_download_dir", lambda: tmp_path)

    assert main([]) == 0

    out = capsys.readouterr().out
    assert f"整理目录：{tmp_path}" in out
    assert "移动 1 个文件，跳过 0 个文件" in out
    assert "report.pdf -> 文档/report.pdf" in out
    assert (tmp_path / "文档" / "report.pdf").is_file()
    assert not (tmp_path / "report.pdf").exists()


def test_path_argument_organizes_given_directory_and_reports_skips(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path / "photo.png", "png")
    _write(tmp_path / "unfinished.part", "part")
    _write(tmp_path / "unknown.xyz", "xyz")

    assert main([str(tmp_path)]) == 0

    out = capsys.readouterr().out
    assert f"整理目录：{tmp_path}" in out
    assert "移动 1 个文件，跳过 2 个文件" in out
    assert "photo.png -> 图片/photo.png" in out
    assert "unfinished.part：临时或未完成文件" in out
    assert "unknown.xyz：无法识别的文件类型" in out
    assert (tmp_path / "图片" / "photo.png").is_file()
    assert (tmp_path / "unfinished.part").is_file()
    assert (tmp_path / "unknown.xyz").is_file()


def test_cli_explicit_relative_directory_still_resolves_from_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    monkeypatch.chdir(tmp_path)

    assert main(["downloads"]) == 0

    out = capsys.readouterr().out
    assert "移动 1 个文件，跳过 0 个文件" in out
    assert (downloads / "文档" / "report.pdf").read_text(encoding="utf-8") == "report"
    assert not (downloads / "report.pdf").exists()


def test_missing_directory_returns_error_without_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing"

    assert main([str(missing)]) == 2

    captured = capsys.readouterr()
    assert "目录不存在" in captured.err
    assert captured.out == ""


def test_path_pointing_to_file_returns_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file_path = _write(tmp_path / "report.pdf", "report")

    assert main([str(file_path)]) == 2

    captured = capsys.readouterr()
    assert "不是目录" in captured.err
    assert file_path.is_file()


def test_cli_unreadable_root_reports_error_and_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    source = _write(downloads / "report.pdf", "report")
    _write(downloads / "photo.jpg", "photo")
    real_iterdir = Path.iterdir

    def failing_iterdir(self: Path) -> object:
        if self == downloads:
            raise PermissionError("拒绝访问")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", failing_iterdir)

    assert main([str(downloads)]) == 2

    captured = capsys.readouterr()
    assert "错误：" in captured.err
    assert "无法读取整理目录" in captured.err
    assert str(downloads) in captured.err
    assert "拒绝访问" in captured.err
    assert captured.out == ""
    assert sorted(os.listdir(downloads)) == ["photo.jpg", "report.pdf"]
    assert source.read_text(encoding="utf-8") == "report"
    assert not (downloads / "文档").exists()
    assert not (downloads / "图片").exists()


@pytest.mark.parametrize("method", ["exists", "is_dir"])
def test_cli_root_check_permission_error_reports_friendly_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    method: str,
) -> None:
    downloads = tmp_path / "downloads"
    source = _write(downloads / "report.pdf", "report")
    real_method = getattr(Path, method)

    def failing_method(self: Path, *args: object, **kwargs: object) -> object:
        if self == downloads:
            raise PermissionError("无法访问父目录")
        return real_method(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, failing_method)

    assert main([str(downloads)]) == 2

    captured = capsys.readouterr()
    assert "错误：" in captured.err
    assert "无法读取整理目录" in captured.err
    assert str(downloads) in captured.err
    assert "无法访问父目录" in captured.err
    assert captured.out == ""
    assert os.listdir(downloads) == ["report.pdf"]
    assert source.read_text(encoding="utf-8") == "report"
    assert not (downloads / "文档").exists()


def test_cli_entry_read_error_reports_friendly_error_and_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    source = _write(downloads / "report.pdf", "report")
    _write(downloads / "photo.jpg", "photo")
    real_is_file = Path.is_file

    def failing_is_file(self: Path, *args: object, **kwargs: object) -> bool:
        if self == source:
            raise PermissionError("无法读取条目属性")
        return real_is_file(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", failing_is_file)

    assert main([str(downloads)]) == 2

    captured = capsys.readouterr()
    assert "错误：" in captured.err
    assert "无法读取整理目录" in captured.err
    assert str(downloads) in captured.err
    assert "无法读取条目属性" in captured.err
    assert captured.out == ""
    assert sorted(os.listdir(downloads)) == ["photo.jpg", "report.pdf"]
    assert source.read_text(encoding="utf-8") == "report"
    assert not (downloads / "文档").exists()
    assert not (downloads / "图片").exists()


def test_cli_default_policy_renames_when_config_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path / "文档" / "report.pdf", "existing")
    _write(tmp_path / "report.pdf", "new")

    assert main([str(tmp_path)]) == 0

    out = capsys.readouterr().out
    assert "移动 1 个文件，跳过 0 个文件" in out
    assert "report.pdf -> 文档/report (1).pdf" in out
    assert (tmp_path / "文档" / "report.pdf").read_text(encoding="utf-8") == "existing"
    assert (tmp_path / "文档" / "report (1).pdf").read_text(encoding="utf-8") == "new"
    assert not (tmp_path / "report.pdf").exists()


def test_cli_overwrite_policy_from_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write(tmp_path / "config.toml", 'conflict_policy = "overwrite"\n')
    downloads = tmp_path / "downloads"
    _write(downloads / "文档" / "report.pdf", "old")
    _write(downloads / "文档" / "other.pdf", "other")
    _write(downloads / "report.pdf", "new")

    assert main([str(downloads), "--config", str(config)]) == 0

    out = capsys.readouterr().out
    assert "移动 1 个文件，跳过 0 个文件" in out
    assert "report.pdf -> 文档/report.pdf（已覆盖同名文件）" in out
    assert (downloads / "文档" / "report.pdf").read_text(encoding="utf-8") == "new"
    assert (downloads / "文档" / "other.pdf").read_text(encoding="utf-8") == "other"
    assert not (downloads / "report.pdf").exists()


def test_cli_skip_policy_from_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = _write(tmp_path / "config.toml", 'conflict_policy = "skip"\n')
    downloads = tmp_path / "downloads"
    _write(downloads / "图片" / "photo.jpg", "old")
    _write(downloads / "photo.jpg", "new")
    _write(downloads / "new.png", "png")

    assert main([str(downloads), "--config", str(config)]) == 0

    out = capsys.readouterr().out
    assert "移动 1 个文件，跳过 1 个文件" in out
    assert "new.png -> 图片/new.png" in out
    assert "photo.jpg：目标位置已存在同名文件，按跳过策略保留原文件" in out
    assert (downloads / "photo.jpg").read_text(encoding="utf-8") == "new"
    assert (downloads / "图片" / "photo.jpg").read_text(encoding="utf-8") == "old"
    assert (downloads / "图片" / "new.png").is_file()


@pytest.mark.parametrize(
    ("config_text", "expected_error"),
    [
        ('conflict_policy = "replace"\n', "可选值"),
        ('conflict_policy = "overwrite"\nextra = true\n', "未知配置项"),
        ("conflict_policy = \n", "TOML"),
    ],
)
def test_cli_invalid_config_reports_error_and_moves_nothing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    config_text: str,
    expected_error: str,
) -> None:
    config = _write(tmp_path / "config.toml", config_text)
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    _write(downloads / "photo.jpg", "photo")

    assert main([str(downloads), "--config", str(config)]) == 2

    captured = capsys.readouterr()
    assert "错误：" in captured.err
    assert expected_error in captured.err
    assert captured.out == ""
    assert sorted(item.name for item in downloads.iterdir()) == ["photo.jpg", "report.pdf"]
    assert (downloads / "report.pdf").read_text(encoding="utf-8") == "report"
    assert (downloads / "photo.jpg").read_text(encoding="utf-8") == "photo"


def test_cli_non_utf8_config_reports_error_and_moves_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.toml"
    config.write_bytes(b'conflict_policy = "\xff"\n')
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")

    assert main([str(downloads), "--config", str(config)]) == 2

    captured = capsys.readouterr()
    assert "UTF-8" in captured.err
    assert captured.out == ""
    assert sorted(item.name for item in downloads.iterdir()) == ["report.pdf"]


def test_cli_missing_explicit_config_reports_error_and_moves_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    missing_config = tmp_path / "missing.toml"

    assert main([str(downloads), "--config", str(missing_config)]) == 2

    captured = capsys.readouterr()
    assert "配置文件不存在" in captured.err
    assert captured.out == ""
    assert sorted(item.name for item in downloads.iterdir()) == ["report.pdf"]


def test_cli_move_failure_is_reported_in_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "broken.pdf", "broken")
    _write(downloads / "photo.png", "photo")
    real_rename = os.rename

    def flaky_rename(src: object, dst: object) -> None:
        if Path(src).name == "broken.pdf":
            raise PermissionError("目标不可写")
        real_rename(src, dst)

    monkeypatch.setattr("pouchy.organizer.os.rename", flaky_rename)

    assert main([str(downloads)]) == 0

    out = capsys.readouterr().out
    assert "移动 1 个文件，跳过 1 个文件" in out
    assert "broken.pdf：移动失败：" in out
    assert "目标不可写" in out
    assert (downloads / "broken.pdf").read_text(encoding="utf-8") == "broken"
    assert not (downloads / "文档" / "broken.pdf").exists()
    assert (downloads / "图片" / "photo.png").is_file()


def _toml_basic_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def test_cli_custom_rules_and_external_target_from_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    external = tmp_path / "external" / "projects"
    existing = _write(external / "existing.txt", "keep")
    _write(downloads / "book.epub", "epub")
    _write(downloads / "发票-2026.pdf", "invoice")
    _write(downloads / "photo.jpg", "photo")
    _write(downloads / "archive.zip", "zip")
    _write(downloads / "unknown.xyz", "unknown")
    config = _write(
        tmp_path / "config.toml",
        "\n".join(
            [
                "[[rules]]",
                'category = "电子书"',
                'extensions = [".epub"]',
                "",
                "[[rules]]",
                'category = "发票"',
                "name_regex = '^发票.*\\.pdf$'",
                "",
                "[[rules]]",
                'category = "项目资料"',
                'extensions = [".zip"]',
                f"target = {_toml_basic_string(str(external))}",
                "",
            ]
        ),
    )

    assert main([str(downloads), "--config", str(config)]) == 0

    out = capsys.readouterr().out
    assert "移动 4 个文件，跳过 1 个文件" in out
    assert "book.epub -> 电子书/book.epub" in out
    assert "发票-2026.pdf -> 发票/发票-2026.pdf" in out
    assert "photo.jpg -> 图片/photo.jpg" in out
    assert f"archive.zip -> {external / 'archive.zip'}" in out
    assert "unknown.xyz：无法识别的文件类型" in out
    assert (downloads / "电子书" / "book.epub").is_file()
    assert (downloads / "发票" / "发票-2026.pdf").is_file()
    assert (downloads / "图片" / "photo.jpg").is_file()
    assert (external / "archive.zip").read_text(encoding="utf-8") == "zip"
    assert existing.read_text(encoding="utf-8") == "keep"
    assert (downloads / "unknown.xyz").read_text(encoding="utf-8") == "unknown"
    assert not (downloads / "压缩包").exists()


def test_cli_use_default_rules_false_keeps_unmatched_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    _write(downloads / "photo.jpg", "photo")
    config = _write(
        tmp_path / "config.toml",
        "\n".join(
            [
                "use_default_rules = false",
                "",
                "[[rules]]",
                'category = "PDF文档"',
                'extensions = [".pdf"]',
                "",
            ]
        ),
    )

    assert main([str(downloads), "--config", str(config)]) == 0

    out = capsys.readouterr().out
    assert "移动 1 个文件，跳过 1 个文件" in out
    assert "report.pdf -> PDF文档/report.pdf" in out
    assert "photo.jpg：无法识别的文件类型" in out
    assert (downloads / "PDF文档" / "report.pdf").is_file()
    assert (downloads / "photo.jpg").read_text(encoding="utf-8") == "photo"
    assert not (downloads / "图片").exists()


def test_cli_invalid_regex_config_reports_error_and_moves_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    config = _write(
        tmp_path / "config.toml",
        "\n".join(
            [
                "[[rules]]",
                'category = "发票"',
                'name_regex = "(unclosed"',
                "",
            ]
        ),
    )

    assert main([str(downloads), "--config", str(config)]) == 2

    captured = capsys.readouterr()
    assert "第 1 条规则" in captured.err
    assert "name_regex 正则非法" in captured.err
    assert captured.out == ""
    assert sorted(item.name for item in downloads.iterdir()) == ["report.pdf"]


def test_cli_target_directory_error_reports_error_and_moves_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    _write(downloads / "photo.jpg", "photo")
    blocked = _write(tmp_path / "blocked-target", "not a directory")
    config = _write(
        tmp_path / "config.toml",
        "\n".join(
            [
                "use_default_rules = false",
                "",
                "[[rules]]",
                'category = "全部"',
                'extensions = [".pdf", ".jpg"]',
                f"target = {_toml_basic_string(str(blocked))}",
                "",
            ]
        ),
    )

    assert main([str(downloads), "--config", str(config)]) == 2

    captured = capsys.readouterr()
    assert "无法创建目标目录" in captured.err
    assert "已被同名非文件夹项占用" in captured.err
    assert captured.out == ""
    assert sorted(item.name for item in downloads.iterdir()) == ["photo.jpg", "report.pdf"]
    assert blocked.read_text(encoding="utf-8") == "not a directory"


def test_cli_skip_policy_reports_folder_conflict_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    target_dir = downloads / "图片" / "photo.jpg"
    target_dir.mkdir(parents=True)
    _write(target_dir / "keep.png", "keep")
    _write(downloads / "photo.jpg", "new")
    config = _write(tmp_path / "config.toml", 'conflict_policy = "skip"\n')

    assert main([str(downloads), "--config", str(config)]) == 0

    out = capsys.readouterr().out
    assert "移动 0 个文件，跳过 1 个文件" in out
    assert "photo.jpg：目标位置已存在同名文件夹，按跳过策略保留原文件" in out
    assert (downloads / "photo.jpg").read_text(encoding="utf-8") == "new"
    assert (target_dir / "keep.png").read_text(encoding="utf-8") == "keep"


def test_cli_unreadable_default_config_reports_error_and_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    config_dir = tmp_path / "default-config.toml"
    config_dir.mkdir()
    monkeypatch.setattr("pouchy.config.default_config_path", lambda: config_dir)

    assert main([str(downloads)]) == 2

    captured = capsys.readouterr()
    assert "无法读取配置文件" in captured.err
    assert captured.out == ""
    assert sorted(item.name for item in downloads.iterdir()) == ["report.pdf"]


def test_cli_cross_device_overwrite_success_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    external = tmp_path / "external"
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    config = _write(
        tmp_path / "config.toml",
        "\n".join(
            [
                'conflict_policy = "overwrite"',
                "",
                "[[rules]]",
                'category = "外部文档"',
                'extensions = [".pdf"]',
                f"target = {_toml_basic_string(str(external))}",
                "",
            ]
        ),
    )
    real_replace = os.replace

    def fake_replace(src: object, dst: object) -> None:
        if Path(src) == source:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_replace(src, dst)

    monkeypatch.setattr("pouchy.organizer.os.replace", fake_replace)

    assert main([str(downloads), "--config", str(config)]) == 0

    out = capsys.readouterr().out
    assert "移动 1 个文件，跳过 0 个文件" in out
    assert f"report.pdf -> {target}（已覆盖同名文件）" in out
    assert target.read_text(encoding="utf-8") == "new"
    assert not source.exists()
    assert list(external.glob(".pouchy-overwrite-*")) == []


def test_cli_cross_device_overwrite_failure_reason_in_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    external = tmp_path / "external"
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    config = _write(
        tmp_path / "config.toml",
        "\n".join(
            [
                'conflict_policy = "overwrite"',
                "",
                "[[rules]]",
                'category = "外部文档"',
                'extensions = [".pdf"]',
                f"target = {_toml_basic_string(str(external))}",
                "",
            ]
        ),
    )
    real_replace = os.replace

    def fake_replace(src: object, dst: object) -> None:
        if Path(src) == source:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_replace(src, dst)

    def failing_copy(src_file: object, dst_file: object, *args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("pouchy.organizer.os.replace", fake_replace)
    monkeypatch.setattr("pouchy.organizer.shutil.copyfileobj", failing_copy)

    assert main([str(downloads), "--config", str(config)]) == 0

    out = capsys.readouterr().out
    assert "移动 0 个文件，跳过 1 个文件" in out
    assert "report.pdf：移动失败：" in out
    assert "跨文件系统覆盖失败：复制源文件到临时文件失败：No space left on device" in out
    assert "No space left on device" in out
    assert target.read_text(encoding="utf-8") == "old"
    assert source.read_text(encoding="utf-8") == "new"
    assert list(external.glob(".pouchy-overwrite-*")) == []


def test_help_lists_watch_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "watch" in out
    assert "pouchy watch [目录] [--config 文件]" in out


def test_single_run_reports_occupancy_degradation_and_still_organizes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _DegradedDetector:
        def check(self, path: Path) -> OccupancyResult:
            return OccupancyResult(OccupancyState.UNKNOWN, "未找到 lsof 命令")

    monkeypatch.setattr("pouchy.occupancy.default_occupancy_detector", lambda: _DegradedDetector())
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")

    with caplog.at_level(logging.WARNING, logger="pouchy.occupancy"):
        assert main([str(downloads)]) == 0

    captured = capsys.readouterr()
    assert "移动 1 个文件，跳过 0 个文件" in captured.out
    assert f"提示：{degraded_notice('未找到 lsof 命令')}" in captured.err
    assert (downloads / "文档" / "report.pdf").read_text(encoding="utf-8") == "report"
    warnings = [record for record in caplog.records if record.name == "pouchy.occupancy"]
    assert len(warnings) == 1
    assert "降级" in warnings[0].getMessage()


def test_watch_help_shows_subcommand_usage(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["watch", "--help"])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "usage: pouchy watch" in out
    assert "常驻监控" in out
    assert "--config" in out


def test_watch_dispatches_root_config_and_callbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    config = _write(
        tmp_path / "config.toml",
        "\n".join(
            [
                'conflict_policy = "overwrite"',
                "",
                "[[rules]]",
                'category = "发票"',
                "name_regex = '^发票.*\\.pdf$'",
                "",
            ]
        ),
    )
    calls: dict[str, object] = {}

    def fake_watch_directory(root: Path, **kwargs: object) -> None:
        calls["root"] = root
        calls.update(kwargs)
        kwargs["on_start"]()
        kwargs["on_result"](
            OrganizeResult(
                root=root,
                moved=(
                    MoveRecord(
                        source=root / "report.pdf",
                        destination=root / "文档" / "report.pdf",
                    ),
                ),
            )
        )
        kwargs["on_error"](TargetDirectoryError("目标目录不可写"))
        kwargs["on_notice"]("文件占用检测不可用（测试）")

    monkeypatch.setattr("pouchy.cli.watch_directory", fake_watch_directory)

    assert main(["watch", str(downloads), "--config", str(config)]) == 0

    captured = capsys.readouterr()
    assert calls["root"] == downloads
    assert calls["conflict_policy"] == "overwrite"
    rules = calls["rules"]
    assert any(rule.category == "发票" and rule.name_regex == r"^发票.*\.pdf$" for rule in rules)
    assert any(rule.category == "文档" for rule in rules)
    assert f"正在监控：{downloads}" in captured.out
    assert "移动 1 个文件，跳过 0 个文件" in captured.out
    assert "report.pdf -> 文档/report.pdf" in captured.out
    assert "错误：目标目录不可写（将继续监控）" in captured.err
    assert "提示：文件占用检测不可用（测试）" in captured.err


def test_watch_subcommand_after_config_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    config = _write(tmp_path / "config.toml", 'conflict_policy = "skip"\n')
    calls: dict[str, object] = {}

    def fake_watch_directory(root: Path, **kwargs: object) -> None:
        calls["root"] = root
        calls.update(kwargs)

    monkeypatch.setattr("pouchy.cli.watch_directory", fake_watch_directory)

    assert main(["--config", str(config), "watch", str(downloads)]) == 0
    assert calls["root"] == downloads
    assert calls["conflict_policy"] == "skip"


def test_watch_without_path_uses_default_download_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    monkeypatch.setattr("pouchy.cli.default_download_dir", lambda: downloads)
    seen: list[Path] = []
    monkeypatch.setattr("pouchy.cli.watch_directory", lambda root, **kwargs: seen.append(root))

    assert main(["watch"]) == 0
    assert seen == [downloads]


def test_watch_invalid_config_reports_error_and_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    config = _write(tmp_path / "config.toml", 'conflict_policy = "replace"\n')
    started: list[bool] = []
    monkeypatch.setattr("pouchy.cli.watch_directory", lambda root, **kwargs: started.append(True))

    assert main(["watch", str(downloads), "--config", str(config)]) == 2

    captured = capsys.readouterr()
    assert "错误：" in captured.err
    assert "可选值" in captured.err
    assert captured.out == ""
    assert started == []


def test_watch_missing_directory_returns_error_without_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[bool] = []
    monkeypatch.setattr("pouchy.cli.watch_directory", lambda root, **kwargs: started.append(True))
    missing = tmp_path / "missing"

    assert main(["watch", str(missing)]) == 2

    captured = capsys.readouterr()
    assert "错误：" in captured.err
    assert "监控目录不存在" in captured.err
    assert str(missing) in captured.err
    assert captured.out == ""
    assert started == []


def test_watch_path_pointing_to_file_returns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    file_path = _write(tmp_path / "report.pdf", "report")
    started: list[bool] = []
    monkeypatch.setattr("pouchy.cli.watch_directory", lambda root, **kwargs: started.append(True))

    assert main(["watch", str(file_path)]) == 2

    captured = capsys.readouterr()
    assert "监控路径不是目录" in captured.err
    assert captured.out == ""
    assert file_path.is_file()
    assert started == []


def test_watch_second_instance_reports_clear_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    report = _write(downloads / "report.pdf", "report")
    lock_path = tmp_path / "watch.lock"
    holder = InstanceLock(lock_path, root=downloads)
    assert holder.try_acquire()
    try:
        assert main(["watch", str(downloads)]) == 2
    finally:
        holder.release()

    captured = capsys.readouterr()
    assert "错误：" in captured.err
    assert "已有常驻实例正在运行" in captured.err
    assert str(os.getpid()) in captured.err
    assert str(downloads) in captured.err
    assert "Ctrl+C" in captured.err
    assert captured.out == ""
    assert report.read_text(encoding="utf-8") == "report"
    assert not (downloads / "文档").exists()


def test_watch_startup_watch_error_reports_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    def failing_watch_directory(root: Path, **kwargs: object) -> None:
        raise WatchError("无法创建或打开单实例锁文件")

    monkeypatch.setattr("pouchy.cli.watch_directory", failing_watch_directory)

    assert main(["watch", str(downloads)]) == 2

    captured = capsys.readouterr()
    assert "错误：无法创建或打开单实例锁文件" in captured.err
    assert captured.out == ""


def test_watch_keyboard_interrupt_stops_gracefully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    def interrupted_watch_directory(root: Path, **kwargs: object) -> None:
        kwargs["on_start"]()
        raise KeyboardInterrupt

    monkeypatch.setattr("pouchy.cli.watch_directory", interrupted_watch_directory)

    assert main(["watch", str(downloads)]) == 0

    captured = capsys.readouterr()
    assert f"正在监控：{downloads}" in captured.out
    assert "已停止常驻监控。" in captured.out
    assert captured.err == ""


def test_single_run_accepts_path_ending_with_watch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "watch"
    _write(downloads / "report.pdf", "report")

    assert main([str(downloads)]) == 0

    assert (downloads / "文档" / "report.pdf").is_file()
    assert "移动 1 个文件" in capsys.readouterr().out


def test_double_dash_allows_directory_literally_named_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "watch"
    _write(downloads / "report.pdf", "report")
    monkeypatch.chdir(tmp_path)

    assert main(["--", "watch"]) == 0

    assert (downloads / "文档" / "report.pdf").is_file()
    assert "移动 1 个文件" in capsys.readouterr().out


def test_watch_unreadable_directory_reports_error_at_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    real_scandir = os.scandir

    def failing_scandir(path: object) -> object:
        if Path(path) == downloads:
            raise PermissionError("拒绝访问")
        return real_scandir(path)

    monkeypatch.setattr("pouchy.watch.os.scandir", failing_scandir)

    assert main(["watch", str(downloads)]) == 2

    captured = capsys.readouterr()
    assert "错误：" in captured.err
    assert "无法读取监控目录" in captured.err
    assert str(downloads) in captured.err
    assert "拒绝访问" in captured.err
    assert captured.out == ""
    assert (downloads / "report.pdf").is_file()
    assert not (downloads / "文档").exists()


class _FakeAutostart:
    """可注入错误的开机自启替身，记录命令行触发的动作。"""

    def __init__(self, *, enabled: bool = False, error: Exception | None = None) -> None:
        self.enabled = enabled
        self.error = error
        self.actions: list[str] = []

    @staticmethod
    def _location() -> str:
        return "测试自启位置"

    def _check(self) -> None:
        if self.error is not None:
            raise self.error

    def status(self) -> AutostartState:
        self.actions.append("status")
        self._check()
        command = "测试启动命令" if self.enabled else None
        return AutostartState(enabled=self.enabled, location=self._location(), command=command)

    def enable(self) -> AutostartState:
        self.actions.append("enable")
        self._check()
        self.enabled = True
        return AutostartState(enabled=True, location=self._location(), command="测试启动命令")

    def disable(self) -> AutostartState:
        self.actions.append("disable")
        self._check()
        self.enabled = False
        return AutostartState(enabled=False, location=self._location())


def test_help_lists_autostart_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "autostart" in out
    assert "pouchy autostart status|enable|disable" in out
    assert "pouchy watch [目录] [--config 文件]" in out


def test_autostart_help_shows_subcommand_usage(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["autostart", "--help"])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "usage: pouchy autostart" in out
    assert "status" in out
    assert "enable" in out
    assert "disable" in out
    assert "开机自启" in out


@pytest.mark.parametrize("arguments", [["autostart"], ["autostart", "restart"]])
def test_autostart_invalid_action_exits_with_usage_error(
    arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(arguments)

    assert exc_info.value.code == 2
    captured = capsys.readouterr()
    assert "usage: pouchy autostart" in captured.err
    assert captured.out == ""


def test_autostart_status_reports_disabled(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _FakeAutostart(enabled=False)
    monkeypatch.setattr("pouchy.cli.create_autostart", lambda: fake)

    assert main(["autostart", "status"]) == 0

    captured = capsys.readouterr()
    assert captured.out == "开机自启：已关闭（测试自启位置）\n"
    assert captured.err == ""
    assert fake.actions == ["status"]


def test_autostart_status_reports_enabled_and_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _FakeAutostart(enabled=True)
    monkeypatch.setattr("pouchy.cli.create_autostart", lambda: fake)

    assert main(["autostart", "status"]) == 0

    captured = capsys.readouterr()
    assert "开机自启：已开启（测试自启位置）" in captured.out
    assert "启动命令：测试启动命令" in captured.out
    assert captured.err == ""


def test_autostart_enable_repeated_and_disable_dispatch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _FakeAutostart(enabled=False)
    monkeypatch.setattr("pouchy.cli.create_autostart", lambda: fake)

    assert main(["autostart", "enable"]) == 0
    first_out = capsys.readouterr().out
    assert main(["autostart", "enable"]) == 0
    second_out = capsys.readouterr().out
    assert main(["autostart", "disable"]) == 0
    captured = capsys.readouterr()

    assert "已开启开机自启（测试自启位置）" in first_out
    assert "启动命令：测试启动命令" in first_out
    assert "下次登录系统后将自动在后台运行 pouchy watch" in first_out
    assert "已开启开机自启（测试自启位置）" in second_out
    assert captured.out == "已关闭开机自启（测试自启位置）。\n"
    assert captured.err == ""
    assert fake.actions == ["enable", "enable", "disable"]
    assert fake.enabled is False


@pytest.mark.parametrize("action", ["status", "enable", "disable"])
def test_autostart_operation_failure_reports_clear_error(
    action: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _FakeAutostart(error=AutostartError("无法写入开机自启项：拒绝访问"))
    monkeypatch.setattr("pouchy.cli.create_autostart", lambda: fake)

    assert main(["autostart", action]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "错误：无法写入开机自启项：拒绝访问" in captured.err
    assert fake.actions == [action]


def test_autostart_backend_creation_failure_reports_clear_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail() -> object:
        raise AutostartError("当前系统不支持开机自启：plan9")

    monkeypatch.setattr("pouchy.cli.create_autostart", fail)

    assert main(["autostart", "status"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "错误：当前系统不支持开机自启：plan9" in captured.err


@pytest.mark.parametrize("error", [PermissionError("拒绝访问"), OSError("读取失败")])
def test_autostart_status_read_failure_reports_clear_error_in_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: OSError,
) -> None:
    path = tmp_path / "配置 目录" / "autostart" / LINUX_DESKTOP_FILENAME
    backend = LinuxAutostart(("/usr/bin/python3", "-m", "pouchy", "watch"), path=path)
    monkeypatch.setattr("pouchy.cli.create_autostart", lambda: backend)
    real_stat = Path.stat

    def failing_stat(self: Path, *args: object, **kwargs: object) -> object:
        if self == path:
            raise error
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", failing_stat)

    assert main(["autostart", "status"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "错误：无法读取开机自启项" in captured.err
    assert str(path) in captured.err
    assert str(error) in captured.err
    assert "权限" in captured.err


def test_failed_autostart_enable_does_not_affect_organize(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "report.pdf", "report")
    fake = _FakeAutostart(error=AutostartError("无法写入开机自启项：权限不足"))
    monkeypatch.setattr("pouchy.cli.create_autostart", lambda: fake)

    assert main(["autostart", "enable"]) == 1
    assert "错误：无法写入开机自启项：权限不足" in capsys.readouterr().err

    assert main([str(downloads)]) == 0

    out = capsys.readouterr().out
    assert "移动 1 个文件，跳过 0 个文件" in out
    assert "report.pdf -> 文档/report.pdf" in out
    assert (downloads / "文档" / "report.pdf").read_text(encoding="utf-8") == "report"
    assert not (downloads / "report.pdf").exists()


def test_double_dash_allows_directory_literally_named_autostart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    downloads = tmp_path / "autostart"
    _write(downloads / "report.pdf", "report")
    monkeypatch.chdir(tmp_path)

    assert main(["--", "autostart"]) == 0

    assert (downloads / "文档" / "report.pdf").is_file()
    assert "移动 1 个文件" in capsys.readouterr().out
