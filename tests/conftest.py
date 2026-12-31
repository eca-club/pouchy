"""测试公共隔离：整理日志与桌面通知不触碰真实用户环境。"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_log_and_notification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pouchy.logs.default_log_path", lambda: tmp_path / "pouchy-test.log")
    monkeypatch.setattr("pouchy.notify.send_notification", lambda *args, **kwargs: False)
