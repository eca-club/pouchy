"""图形化配置编辑器：用标准库 tkinter 查看、修改并保存配置，缺少图形环境时友好降级。

表单转换与校验是纯数据逻辑（:class:`EditorState`），可在无图形环境下测试；
窗口与控件只在真正启动编辑器时创建。
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pouchy import logs
from pouchy.config import (
    CONFLICT_POLICIES,
    DEFAULT_CONFLICT_POLICY,
    Config,
    ConfigError,
    default_config_path,
    load_config,
    parse_config,
    save_config,
)
from pouchy.rules import Rule

try:  # tkinter 属于标准库，但部分 Linux 发行版把它拆成单独的包（如 python3-tk）
    import tkinter as tk
    from tkinter import messagebox, ttk
except Exception:  # pragma: no cover - 取决于运行环境是否安装了 tkinter
    tk = None
    messagebox = None
    ttk = None

NO_TK_MESSAGE = (
    "错误：无法启动图形界面：当前 Python 环境缺少 tkinter 组件。"
    "请安装带 tkinter 的 Python（Windows/macOS 官方安装包自带；"
    "Debian/Ubuntu 等 Linux 发行版通常需要安装 python3-tk）。"
    "命令行整理（pouchy、pouchy watch）不受影响。"
)
NO_DISPLAY_MESSAGE = (
    "错误：无法启动图形界面：当前环境没有可用的桌面显示（例如通过 SSH 或服务运行）。"
    "请在桌面环境中运行 pouchy gui；命令行整理（pouchy、pouchy watch）不受影响。"
)

MATCH_EXTENSIONS = "extensions"
MATCH_NAME_REGEX = "name_regex"
_MATCH_LABELS = {MATCH_EXTENSIONS: "扩展名", MATCH_NAME_REGEX: "文件名正则"}
_MATCH_KEYS = {label: key for key, label in _MATCH_LABELS.items()}
_EXTENSION_SEPARATORS = re.compile(r"[\s,，、;；]+")

_POLICY_DESCRIPTIONS = {
    "rename": "重命名：目标已有同名文件时自动改名，保留两者（默认）",
    "overwrite": "覆盖：用新文件替换目标同名文件，旧内容不可恢复",
    "skip": "跳过：有同名冲突时把新文件留在下载目录原处",
}
CONFLICT_POLICY_CHOICES = tuple(
    (policy, _POLICY_DESCRIPTIONS[policy]) for policy in CONFLICT_POLICIES
)

Notifier = Callable[[str, str, str], None]


def split_extensions(text: str) -> list[str]:
    """把编辑器里用空格、逗号或分号分隔的扩展名拆成列表；空文本返回空列表。"""
    return [part for part in _EXTENSION_SEPARATORS.split(text.strip()) if part]


@dataclass(frozen=True)
class RuleFields:
    """编辑器里一条规则的原始输入；校验与转换由 :meth:`EditorState.to_config` 负责。"""

    category: str = ""
    match_type: str = MATCH_EXTENSIONS
    extensions: str = ""
    name_regex: str = ""
    target: str = ""


@dataclass(frozen=True)
class EditorState:
    """配置编辑器表单的纯数据状态，可在无图形环境下测试。"""

    conflict_policy: str = DEFAULT_CONFLICT_POLICY
    use_default_rules: bool = True
    rules: tuple[RuleFields, ...] = ()

    @classmethod
    def from_config(cls, config: Config) -> EditorState:
        """把已读取的配置转成表单字段。"""
        return cls(
            conflict_policy=config.conflict_policy,
            use_default_rules=config.use_default_rules,
            rules=tuple(_rule_to_fields(rule) for rule in config.rules),
        )

    def to_mapping(self) -> dict[str, object]:
        """还原成与 TOML 配置文件等价的映射，交给配置校验层。"""
        return {
            "conflict_policy": self.conflict_policy,
            "use_default_rules": self.use_default_rules,
            "rules": [_rule_to_mapping(fields) for fields in self.rules],
        }

    def to_config(self) -> Config:
        """校验并转成配置；非法输入抛出带规则序号的 :class:`ConfigError`。"""
        return parse_config(self.to_mapping())


def _rule_to_fields(rule: Rule) -> RuleFields:
    if rule.name_regex is not None:
        match_type = MATCH_NAME_REGEX
        extensions = ""
    else:
        match_type = MATCH_EXTENSIONS
        extensions = ", ".join(rule.extensions or ())
    return RuleFields(
        category=rule.category,
        match_type=match_type,
        extensions=extensions,
        name_regex=rule.name_regex or "",
        target=rule.target or "",
    )


def _rule_to_mapping(fields: RuleFields) -> dict[str, object]:
    item: dict[str, object] = {"category": fields.category}
    if fields.match_type == MATCH_NAME_REGEX:
        item["name_regex"] = fields.name_regex
    elif fields.match_type == MATCH_EXTENSIONS:
        item["extensions"] = split_extensions(fields.extensions)
    else:
        raise ConfigError(f"未知的匹配方式：{fields.match_type!r}")
    if fields.target != "":
        item["target"] = fields.target
    return item


def load_editor_config(path: Path) -> Config:
    """读取编辑器初始配置；文件不存在（包括显式指定）时从默认值开始。"""
    path = Path(path)
    try:
        path.stat()
    except FileNotFoundError:
        return Config()
    except OSError as exc:
        raise ConfigError(f"无法读取配置文件 {path}：{exc}") from exc
    return load_config(path)


def _dialog_notifier(parent: tk.Misc) -> Notifier:
    def notify(kind: str, title: str, message: str) -> None:
        if messagebox is None:  # pragma: no cover - run_gui 已提前拦截
            return
        if kind == "error":
            messagebox.showerror(title, message, parent=parent)
        else:
            messagebox.showinfo(title, message, parent=parent)

    return notify


class _RuleRow:
    """规则列表的一行控件，分别记住扩展名与正则两种输入，切换模式不丢内容。"""

    def __init__(self, editor: ConfigEditor, parent: tk.Misc, fields: RuleFields) -> None:
        self.editor = editor
        self.mode_key = (
            fields.match_type if fields.match_type in _MATCH_LABELS else MATCH_EXTENSIONS
        )
        self.extensions_text = fields.extensions
        self.regex_text = fields.name_regex
        self.category_var = tk.StringVar(master=editor.root, value=fields.category)
        self.mode_var = tk.StringVar(master=editor.root, value=_MATCH_LABELS[self.mode_key])
        self.value_var = tk.StringVar(master=editor.root, value=self._value_text())
        self.target_var = tk.StringVar(master=editor.root, value=fields.target)

        self.frame = ttk.Frame(parent)
        self.frame.pack(fill="x", pady=2)
        self.index_label = ttk.Label(self.frame, width=4, anchor="w")
        self.index_label.pack(side="left")
        self.category_entry = ttk.Entry(self.frame, textvariable=self.category_var, width=13)
        self.category_entry.pack(side="left", padx=(0, 4))
        self.mode_box = ttk.Combobox(
            self.frame,
            textvariable=self.mode_var,
            values=list(_MATCH_LABELS.values()),
            state="readonly",
            width=10,
        )
        self.mode_box.pack(side="left", padx=(0, 4))
        self.mode_box.bind("<<ComboboxSelected>>", self._on_mode_selected)
        self.value_entry = ttk.Entry(self.frame, textvariable=self.value_var, width=28)
        self.value_entry.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.target_entry = ttk.Entry(self.frame, textvariable=self.target_var, width=18)
        self.target_entry.pack(side="left", padx=(0, 4))
        self.delete_button = ttk.Button(self.frame, text="删除", width=6, command=self._delete)
        self.delete_button.pack(side="left")

    def _value_text(self) -> str:
        return self.regex_text if self.mode_key == MATCH_NAME_REGEX else self.extensions_text

    def _remember_value(self) -> None:
        if self.mode_key == MATCH_NAME_REGEX:
            self.regex_text = self.value_var.get()
        else:
            self.extensions_text = self.value_var.get()

    def set_mode(self, key: str) -> None:
        """切换匹配方式，并保留两种方式各自的输入。"""
        if key not in _MATCH_LABELS or key == self.mode_key:
            self.mode_var.set(_MATCH_LABELS[self.mode_key])
            return
        self._remember_value()
        self.mode_key = key
        self.mode_var.set(_MATCH_LABELS[key])
        self.value_var.set(self._value_text())

    def _on_mode_selected(self, event: object = None) -> None:
        self.set_mode(_MATCH_KEYS.get(self.mode_var.get(), self.mode_key))

    def _delete(self) -> None:
        self.editor.remove_row(self)

    def set_index(self, index: int) -> None:
        self.index_label.configure(text=f"{index}.")

    def to_fields(self) -> RuleFields:
        self._remember_value()
        return RuleFields(
            category=self.category_var.get(),
            match_type=self.mode_key,
            extensions=self.extensions_text,
            name_regex=self.regex_text,
            target=self.target_var.get(),
        )


class ConfigEditor:
    """Pouchy 配置编辑器主窗口。"""

    def __init__(
        self,
        root: tk.Tk,
        *,
        config_path: Path,
        config: Config,
        notifier: Notifier | None = None,
    ) -> None:
        self.root = root
        self.config_path = Path(config_path)
        self.notifier = _dialog_notifier(root) if notifier is None else notifier
        self.rows: list[_RuleRow] = []
        self._build(EditorState.from_config(config))

    def _build(self, state: EditorState) -> None:
        root = self.root
        root.title("Pouchy 配置编辑器")
        root.geometry("980x660")
        root.minsize(820, 480)
        outer = ttk.Frame(root, padding=12)
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x")
        ttk.Label(header, text="配置文件：").pack(side="left")
        ttk.Label(header, text=str(self.config_path), foreground="#555555").pack(side="left")

        policy_box = ttk.LabelFrame(outer, text="冲突策略", padding=8)
        policy_box.pack(fill="x", pady=(10, 6))
        self.conflict_var = tk.StringVar(master=root, value=state.conflict_policy)
        for value, label in CONFLICT_POLICY_CHOICES:
            ttk.Radiobutton(policy_box, text=label, value=value, variable=self.conflict_var).pack(
                anchor="w"
            )

        defaults_box = ttk.Frame(outer)
        defaults_box.pack(fill="x", pady=(0, 6))
        self.default_rules_var = tk.BooleanVar(master=root, value=state.use_default_rules)
        ttk.Checkbutton(
            defaults_box,
            text="使用内置默认规则兜底（use_default_rules）",
            variable=self.default_rules_var,
        ).pack(anchor="w")

        rules_box = ttk.LabelFrame(outer, text="分类规则（自上而下匹配，先命中先生效）", padding=8)
        rules_box.pack(fill="both", expand=True, pady=(0, 6))
        columns = ttk.Frame(rules_box)
        columns.pack(fill="x")
        for text, width in (
            ("序号", 4),
            ("分类名", 13),
            ("匹配方式", 10),
            ("扩展名（逗号或空格分隔）或文件名正则", 28),
            ("目标目录（可选）", 18),
            ("", 6),
        ):
            ttk.Label(columns, text=text, width=width).pack(side="left", padx=2)

        body = ttk.Frame(rules_box)
        body.pack(fill="both", expand=True, pady=(4, 0))
        background = ttk.Style(master=root).lookup("TFrame", "background") or "SystemButtonFace"
        self.canvas = tk.Canvas(body, highlightthickness=0, background=background, height=180)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.rules_frame = ttk.Frame(self.canvas)
        self._canvas_window = self.canvas.create_window(
            (0, 0), window=self.rules_frame, anchor="nw"
        )
        self.rules_frame.bind("<Configure>", self._on_rules_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        root.bind("<MouseWheel>", self._on_mousewheel)
        for fields in state.rules:
            self._add_rule(fields)

        actions = ttk.Frame(rules_box)
        actions.pack(fill="x", pady=(6, 0))
        self.add_button = ttk.Button(actions, text="新增规则", command=self._add_rule)
        self.add_button.pack(side="left")

        notify_box = ttk.LabelFrame(outer, text="通知与日志", padding=8)
        notify_box.pack(fill="x", pady=(0, 6))
        ttk.Label(
            notify_box,
            text=(
                "当前版本的通知与日志固定开启，没有可配置的开关：每次整理都会尽力发送桌面通知"
                "（平台不支持时静默降级），并把整理记录写入本机日志。"
            ),
            wraplength=900,
            justify="left",
        ).pack(anchor="w")
        ttk.Label(
            notify_box, text=f"日志文件：{logs.default_log_path()}", foreground="#555555"
        ).pack(anchor="w")

        footer = ttk.Frame(outer)
        footer.pack(fill="x")
        self.status_var = tk.StringVar(master=root, value="修改后点击「保存」；保存前会校验输入。")
        ttk.Label(footer, textvariable=self.status_var, foreground="#555555").pack(side="left")
        self.save_button = ttk.Button(footer, text="保存", command=self.save)
        self.save_button.pack(side="right")
        self.close_button = ttk.Button(footer, text="关闭", command=self.close)
        self.close_button.pack(side="right", padx=(0, 8))

    def _on_rules_configure(self, event: object = None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, event: tk.Event) -> None:
        self.canvas.itemconfigure(self._canvas_window, width=event.width)

    def _on_mousewheel(self, event: tk.Event) -> None:
        widget = self.canvas.winfo_containing(event.x_root, event.y_root)
        current = widget
        while current is not None and current is not self.canvas:
            current = current.master
        if current is not self.canvas:
            return
        delta = getattr(event, "delta", 0)
        if delta > 0 or getattr(event, "num", None) == 4:
            self.canvas.yview_scroll(-1, "units")
        elif delta < 0 or getattr(event, "num", None) == 5:
            self.canvas.yview_scroll(1, "units")

    def _add_rule(self, fields: RuleFields | None = None) -> _RuleRow:
        row = _RuleRow(self, self.rules_frame, RuleFields() if fields is None else fields)
        self.rows.append(row)
        self._renumber()
        return row

    def remove_row(self, row: _RuleRow) -> None:
        row.frame.destroy()
        self.rows.remove(row)
        self._renumber()

    def _renumber(self) -> None:
        for index, row in enumerate(self.rows, start=1):
            row.set_index(index)

    def current_state(self) -> EditorState:
        return EditorState(
            conflict_policy=self.conflict_var.get(),
            use_default_rules=bool(self.default_rules_var.get()),
            rules=tuple(row.to_fields() for row in self.rows),
        )

    def save(self) -> bool:
        """保存前校验；非法或写入失败时提示并保持原文件不变。"""
        try:
            config = self.current_state().to_config()
        except ConfigError as exc:
            self._report("error", "无法保存", f"配置有误，未保存：{exc}")
            return False
        try:
            save_config(config, self.config_path)
        except ConfigError as exc:
            self._report("error", "保存失败", f"保存失败：{exc}")
            return False
        self._report(
            "info",
            "已保存",
            f"已保存到：{self.config_path}\n重新打开编辑器或重新运行整理即可生效。",
        )
        return True

    def _report(self, kind: str, title: str, message: str) -> None:
        self.status_var.set(message.splitlines()[0])
        self.notifier(kind, title, message)

    def close(self) -> None:
        self.root.destroy()


def run_gui(config_path: Path | None = None) -> int:
    """启动图形化配置编辑器；缺少 tkinter 或桌面显示时输出提示并返回 1。"""
    if tk is None or ttk is None or messagebox is None:
        print(NO_TK_MESSAGE, file=sys.stderr)
        return 1
    path = default_config_path() if config_path is None else Path(config_path)
    try:
        config = load_editor_config(path)
    except ConfigError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    try:
        root = tk.Tk()
    except tk.TclError:
        print(NO_DISPLAY_MESSAGE, file=sys.stderr)
        return 1
    ConfigEditor(root, config_path=path, config=config)
    root.mainloop()
    return 0
