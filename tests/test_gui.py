"""图形化配置编辑器：表单模型、降级路径与界面冒烟测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pouchy import cli, gui
from pouchy.config import CONFLICT_POLICIES, Config, ConfigError, load_config, save_config
from pouchy.rules import Rule


def test_editor_state_round_trips_existing_config() -> None:
    config = Config(
        conflict_policy="skip",
        use_default_rules=False,
        rules=(
            Rule(category="发票", name_regex=r"^发票.*\.pdf$", target="财务/发票"),
            Rule(category="电子书", extensions=(".epub", ".mobi")),
        ),
    )

    state = gui.EditorState.from_config(config)

    assert state.to_config() == config


def test_editor_state_defaults_match_default_config() -> None:
    state = gui.EditorState.from_config(Config())

    assert state == gui.EditorState()
    assert state.to_config() == Config()


def test_editor_state_splits_extensions_by_common_separators() -> None:
    state = gui.EditorState(
        rules=(gui.RuleFields(category="文档", extensions="pdf, .docx；txt、md; rtf"),)
    )

    config = state.to_config()

    assert config.rules[0].extensions == (".pdf", ".docx", ".txt", ".md", ".rtf")
    assert config.rules[0].target is None


def test_editor_state_omits_blank_target() -> None:
    state = gui.EditorState(rules=(gui.RuleFields(category="文档", extensions="pdf"),))

    assert state.to_config().rules[0].target is None


def test_editor_state_keeps_explicit_target() -> None:
    state = gui.EditorState(
        rules=(
            gui.RuleFields(category="发票", extensions="pdf", target="财务/发票"),
            gui.RuleFields(
                category="发票",
                match_type=gui.MATCH_NAME_REGEX,
                name_regex="^发票",
                target="D:\\票",
            ),
        )
    )

    config = state.to_config()

    assert config.rules[0].target == "财务/发票"
    assert config.rules[1].target == "D:\\票"
    assert config.rules[1].extensions is None


def test_editor_state_rejects_bad_regex_with_rule_position() -> None:
    state = gui.EditorState(
        rules=(
            gui.RuleFields(category="正常", extensions="pdf"),
            gui.RuleFields(
                category="发票", match_type=gui.MATCH_NAME_REGEX, name_regex="(unclosed"
            ),
        )
    )

    with pytest.raises(ConfigError) as excinfo:
        state.to_config()

    message = str(excinfo.value)
    assert "第 2 条规则" in message
    assert "name_regex 正则非法" in message


@pytest.mark.parametrize(
    ("fields", "expected_error"),
    [
        (
            gui.RuleFields(match_type=gui.MATCH_EXTENSIONS, extensions="pdf"),
            "category 必须是非空字符串",
        ),
        (
            gui.RuleFields(category="   ", extensions="pdf"),
            "category 必须是非空字符串",
        ),
        (
            gui.RuleFields(category="发票", match_type=gui.MATCH_EXTENSIONS, extensions=" , "),
            "extensions 必须是非空字符串数组",
        ),
        (
            gui.RuleFields(category="发票", match_type=gui.MATCH_NAME_REGEX, name_regex=""),
            "name_regex 必须是非空字符串正则表达式",
        ),
        (
            gui.RuleFields(category="发票", match_type=gui.MATCH_EXTENSIONS, extensions="tar.gz"),
            "扩展名非法",
        ),
        (
            gui.RuleFields(
                category="发票", match_type=gui.MATCH_EXTENSIONS, extensions="pdf", target="   "
            ),
            "target 必须是非空路径字符串",
        ),
    ],
)
def test_editor_state_rejects_invalid_required_fields(
    fields: gui.RuleFields, expected_error: str
) -> None:
    state = gui.EditorState(rules=(fields,))

    with pytest.raises(ConfigError) as excinfo:
        state.to_config()

    assert "第 1 条规则" in str(excinfo.value)
    assert expected_error in str(excinfo.value)


def test_editor_state_rejects_unknown_match_type() -> None:
    state = gui.EditorState(rules=(gui.RuleFields(category="文档", match_type="glob"),))

    with pytest.raises(ConfigError, match="未知的匹配方式"):
        state.to_config()


def test_editor_state_preserves_invalid_conflict_policy_for_validation() -> None:
    state = gui.EditorState(conflict_policy="replace")

    with pytest.raises(ConfigError, match="conflict_policy 配置非法"):
        state.to_config()


def test_conflict_policy_choices_cover_all_config_policies() -> None:
    assert tuple(policy for policy, _ in gui.CONFLICT_POLICY_CHOICES) == CONFLICT_POLICIES
    assert all(label.strip() for _, label in gui.CONFLICT_POLICY_CHOICES)


def test_load_editor_config_uses_defaults_when_file_is_missing(tmp_path: Path) -> None:
    path = tmp_path / "missing.toml"

    assert gui.load_editor_config(path) == Config()
    assert not path.exists()


def test_load_editor_config_reads_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('conflict_policy = "skip"\n', encoding="utf-8")

    assert gui.load_editor_config(path) == Config(conflict_policy="skip")


def test_load_editor_config_rejects_invalid_existing_file_without_changing_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.toml"
    original = 'conflict_policy = "replace"\n'
    path.write_text(original, encoding="utf-8")

    with pytest.raises(ConfigError, match="可选值"):
        gui.load_editor_config(path)

    assert path.read_text(encoding="utf-8") == original


def test_saved_editor_state_drives_cli_organize(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = gui.EditorState(
        conflict_policy="skip",
        rules=(
            gui.RuleFields(
                category="发票",
                match_type=gui.MATCH_NAME_REGEX,
                name_regex=r"^发票.*\.pdf$",
                target="财务/发票",
            ),
        ),
    )
    config_path = tmp_path / "config.toml"
    save_config(state.to_config(), config_path)
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "发票-2026.pdf").write_text("invoice", encoding="utf-8")
    (downloads / "photo.jpg").write_text("photo", encoding="utf-8")

    assert cli.main([str(downloads), "--config", str(config_path)]) == 0

    out = capsys.readouterr().out
    assert "移动 2 个文件，跳过 0 个文件" in out
    assert "发票-2026.pdf -> 财务/发票/发票-2026.pdf" in out
    assert (downloads / "财务" / "发票" / "发票-2026.pdf").read_text(encoding="utf-8") == "invoice"
    assert (downloads / "图片" / "photo.jpg").is_file()
    assert not (downloads / "发票-2026.pdf").exists()


class _NoDisplayTk:
    """模拟已安装 tkinter 但没有图形显示的 Tk 模块。"""

    class TclError(Exception):
        pass

    def Tk(self) -> Any:
        raise self.TclError("no display name and no $DISPLAY environment variable")


def test_cli_gui_without_tkinter_reports_clear_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gui, "tk", None)
    config_path = tmp_path / "config.toml"

    assert cli.main(["gui", "--config", str(config_path)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "错误：无法启动图形界面" in captured.err
    assert "tkinter" in captured.err
    assert "命令行整理" in captured.err
    assert "不受影响" in captured.err
    assert not config_path.exists()


def test_cli_gui_without_display_reports_clear_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gui, "tk", _NoDisplayTk())
    config_path = tmp_path / "config.toml"

    assert cli.main(["gui", "--config", str(config_path)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "错误：无法启动图形界面" in captured.err
    assert "桌面显示" in captured.err
    assert "命令行整理" in captured.err
    assert "不受影响" in captured.err
    assert not config_path.exists()


def test_cli_gui_invalid_existing_config_reports_error_and_keeps_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gui, "tk", _NoDisplayTk())
    config_path = tmp_path / "config.toml"
    original = 'conflict_policy = "replace"\n'
    config_path.write_text(original, encoding="utf-8")

    assert cli.main(["gui", "--config", str(config_path)]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "错误：" in captured.err
    assert "conflict_policy" in captured.err
    assert config_path.read_text(encoding="utf-8") == original


def test_cli_gui_dispatches_config_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Path | None] = []
    monkeypatch.setattr(gui, "run_gui", lambda config_path=None: seen.append(config_path) or 0)
    config_path = tmp_path / "my.toml"

    assert cli.main(["gui", "--config", str(config_path)]) == 0
    assert cli.main(["gui"]) == 0

    assert seen == [config_path, None]


def test_cli_gui_accepts_config_option_before_subcommand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Path | None] = []
    monkeypatch.setattr(gui, "run_gui", lambda config_path=None: seen.append(config_path) or 0)
    config_path = tmp_path / "my.toml"

    assert cli.main(["--config", str(config_path), "gui"]) == 0

    assert seen == [config_path]


def test_cli_gui_run_gui_returns_its_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gui, "run_gui", lambda config_path=None: 7)

    assert cli.main(["gui"]) == 7


def test_help_lists_gui_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--help"])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "gui" in out
    assert "pouchy gui [--config 文件]" in out


def test_gui_help_shows_usage(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["gui", "--help"])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "usage: pouchy gui" in out
    assert "图形化配置编辑器" in out
    assert "--config" in out


def _make_root_or_skip() -> Any:
    if gui.tk is None or gui.ttk is None or gui.messagebox is None:
        pytest.skip("当前环境缺少 tkinter，跳过界面冒烟；表单逻辑与降级路径已由其它测试覆盖")
    try:
        root = gui.tk.Tk()
    except gui.tk.TclError:
        pytest.skip("当前环境没有图形显示，跳过界面冒烟；表单逻辑与降级路径已由其它测试覆盖")
    root.withdraw()
    return root


def _collect_messages() -> tuple[list[tuple[str, str, str]], gui.Notifier]:
    messages: list[tuple[str, str, str]] = []

    def notifier(kind: str, title: str, message: str) -> None:
        messages.append((kind, title, message))

    return messages, notifier


def test_tk_editor_smoke_add_rule_modify_policy_save_and_reopen(tmp_path: Path) -> None:
    root = _make_root_or_skip()
    messages, notifier = _collect_messages()
    config_path = tmp_path / "config.toml"
    try:
        editor = gui.ConfigEditor(
            root,
            config_path=config_path,
            config=gui.load_editor_config(config_path),
            notifier=notifier,
        )
        root.update()
        assert editor.rows == []
        assert editor.conflict_var.get() == "rename"
        assert bool(editor.default_rules_var.get()) is True
        assert config_path.exists() is False

        editor.add_button.invoke()
        root.update()
        assert len(editor.rows) == 1
        row = editor.rows[0]
        row.category_var.set("发票")
        row.set_mode(gui.MATCH_NAME_REGEX)
        row.mode_box.event_generate("<<ComboboxSelected>>")
        row.value_var.set(r"^发票.*\.pdf$")
        row.target_var.set("财务/发票")
        editor.conflict_var.set("skip")

        editor.save_button.invoke()
        root.update()

        assert messages[-1][0] == "info"
        assert messages[-1][1] == "已保存"
        assert "已保存" in editor.status_var.get()
        assert config_path.is_file()
        saved = load_config(config_path)
        assert saved.conflict_policy == "skip"
        assert saved.rules == (
            Rule(category="发票", name_regex=r"^发票.*\.pdf$", target="财务/发票"),
        )

        root2 = _make_root_or_skip()
        try:
            reopened = gui.ConfigEditor(
                root2,
                config_path=config_path,
                config=gui.load_editor_config(config_path),
                notifier=lambda kind, title, message: None,
            )
            root2.update()
            assert reopened.conflict_var.get() == "skip"
            assert len(reopened.rows) == 1
            reopened_row = reopened.rows[0]
            assert reopened_row.category_var.get() == "发票"
            assert reopened_row.mode_key == gui.MATCH_NAME_REGEX
            assert reopened_row.mode_var.get() == "文件名正则"
            assert reopened_row.value_var.get() == r"^发票.*\.pdf$"
            assert reopened_row.target_var.get() == "财务/发票"
            assert reopened.current_state().to_config() == saved
        finally:
            root2.destroy()
    finally:
        root.destroy()


def test_tk_editor_smoke_switches_mode_without_losing_input(tmp_path: Path) -> None:
    root = _make_root_or_skip()
    try:
        editor = gui.ConfigEditor(
            root,
            config_path=tmp_path / "config.toml",
            config=Config(rules=(Rule(category="文档", extensions=(".pdf", ".docx")),)),
            notifier=lambda kind, title, message: None,
        )
        root.update()
        row = editor.rows[0]
        assert row.mode_key == gui.MATCH_EXTENSIONS
        assert row.value_var.get() == ".pdf, .docx"
        row.value_var.set("pdf, docx, txt")
        row.mode_box.set("文件名正则")
        row.mode_box.event_generate("<<ComboboxSelected>>")
        root.update()
        assert row.mode_key == gui.MATCH_NAME_REGEX
        assert row.value_var.get() == ""
        row.value_var.set(r"^报表.*\.pdf$")
        row.set_mode(gui.MATCH_EXTENSIONS)
        root.update()
        assert row.mode_key == gui.MATCH_EXTENSIONS
        assert row.value_var.get() == "pdf, docx, txt"
        row.set_mode(gui.MATCH_NAME_REGEX)
        assert row.value_var.get() == r"^报表.*\.pdf$"
    finally:
        root.destroy()


def test_tk_editor_smoke_invalid_input_blocks_save_and_preserves_file(
    tmp_path: Path,
) -> None:
    root = _make_root_or_skip()
    messages, notifier = _collect_messages()
    config_path = tmp_path / "config.toml"
    original = 'conflict_policy = "rename"\n\n[[rules]]\ncategory = "文档"\nextensions = [".pdf"]\n'
    config_path.write_text(original, encoding="utf-8")
    try:
        editor = gui.ConfigEditor(
            root,
            config_path=config_path,
            config=gui.load_editor_config(config_path),
            notifier=notifier,
        )
        root.update()
        assert len(editor.rows) == 1
        editor.conflict_var.set("overwrite")
        row = editor.rows[0]
        row.set_mode(gui.MATCH_NAME_REGEX)
        row.value_var.set("(unclosed")

        editor.save_button.invoke()
        root.update()

        assert messages[-1][0] == "error"
        assert messages[-1][1] == "无法保存"
        assert "第 1 条规则" in messages[-1][2]
        assert "name_regex 正则非法" in messages[-1][2]
        assert "未保存" in editor.status_var.get()
        assert config_path.read_text(encoding="utf-8") == original
        assert load_config(config_path) == Config(
            rules=(Rule(category="文档", extensions=(".pdf",)),)
        )

        row.delete_button.invoke()
        root.update()
        assert editor.rows == []
        editor.add_button.invoke()
        root.update()
        assert len(editor.rows) == 1
        assert editor.rows[0].index_label.cget("text") == "1."

        editor.save_button.invoke()
        root.update()

        assert messages[-1][0] == "error"
        assert "category 必须是非空字符串" in messages[-1][2]
        assert config_path.read_text(encoding="utf-8") == original
    finally:
        root.destroy()
