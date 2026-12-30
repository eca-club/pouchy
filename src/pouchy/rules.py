"""分类规则：扩展名/文件名正则匹配与目标目录解析。"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from pouchy.categories import CATEGORY_EXTENSIONS


@dataclass(frozen=True)
class Rule:
    """一条分类规则。

    ``category`` 是分类名，``target`` 缺省时作为下载目录下的子文件夹名；
    ``extensions`` 与 ``name_regex`` 二选一：前者匹配最后一个扩展名（小写、带前导点），
    后者对文件名做 ``re.search``。``target`` 为相对路径时相对下载目录解析，绝对路径原样使用。
    """

    category: str
    extensions: tuple[str, ...] | None = None
    name_regex: str | None = None
    target: str | None = None
    _pattern: re.Pattern[str] | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.extensions is not None:
            normalized = tuple(
                dict.fromkeys(f".{extension.lstrip('.').lower()}" for extension in self.extensions)
            )
            object.__setattr__(self, "extensions", normalized)
        if self.name_regex is not None:
            object.__setattr__(self, "_pattern", re.compile(self.name_regex))

    def matches(self, filename: str) -> bool:
        """判断文件名是否命中本规则。"""
        if self.extensions is not None:
            return Path(filename).suffix.lower() in self.extensions
        if self._pattern is None:
            return False
        return self._pattern.search(filename) is not None

    def target_directory(self, download_dir: Path) -> Path:
        """返回规则在给定下载目录下的目标目录。"""
        if self.target is None:
            return Path(download_dir) / self.category
        candidate = Path(self.target)
        if not candidate.is_absolute():
            candidate = Path(download_dir) / candidate
        return Path(os.path.normpath(str(candidate)))


def default_rules() -> tuple[Rule, ...]:
    """返回内置默认规则：一个分类对应一组扩展名。"""
    return tuple(
        Rule(category=category, extensions=tuple(extensions))
        for category, extensions in CATEGORY_EXTENSIONS.items()
    )


def resolve_rules(
    user_rules: Sequence[Rule], *, use_default_rules: bool = True
) -> tuple[Rule, ...]:
    """把用户规则与内置默认规则合并成按优先级排列的规则序列。

    用户规则始终排在默认规则之前；``use_default_rules`` 为 False 时只保留用户规则。
    """
    if not use_default_rules:
        return tuple(user_rules)
    return (*user_rules, *default_rules())


def find_rule(filename: str, rules: Iterable[Rule]) -> Rule | None:
    """按顺序返回第一条命中的规则；没有命中返回 None。"""
    for rule in rules:
        if rule.matches(filename):
            return rule
    return None
