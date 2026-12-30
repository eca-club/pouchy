"""命令行入口的冒烟测试。"""

from __future__ import annotations

import pytest

from pouchy import __version__
from pouchy.cli import main


def test_version_flag_prints_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--version"])

    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"pouchy {__version__}"


def test_no_args_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "usage: pouchy" in out
    assert "Pouchy 仓鼠管家" in out
