"""命令行入口测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from pouchy import __version__
from pouchy.cli import main


def _write(path: Path, content: str = "x") -> Path:
    path.write_text(content, encoding="utf-8")
    return path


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
