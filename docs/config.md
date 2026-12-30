# 配置

Pouchy 从 TOML 配置文件读取用户设置。配置文件不存在、或缺少某一项时，该项使用默认值；配置文件存在但内容非法时，Pouchy 输出明确错误并以退出码 `2` 结束，不移动任何文件。

## 文件位置

| 系统 | 默认路径 | 依据 |
|---|---|---|
| Windows | `%APPDATA%\pouchy\config.toml`（`APPDATA` 未设置时为 `~/AppData/Roaming/pouchy/config.toml`） | Windows 用户漫游配置目录约定 |
| Linux | `$XDG_CONFIG_HOME/pouchy/config.toml`（未设置 `XDG_CONFIG_HOME` 时为 `~/.config/pouchy/config.toml`） | [XDG Base Directory](https://specifications.freedesktop.org/basedir-spec/latest/) |
| macOS | `~/Library/Application Support/pouchy/config.toml` | macOS 用户配置目录约定 |

也可以用 `pouchy --config <文件>` 指定其他配置文件；显式指定但文件不存在会被视为配置错误，不会悄悄使用默认值。

Pouchy 不会自动创建配置文件，需要用户自行创建（目录不存在时先创建目录）。

## 配置项

### `conflict_policy`

目标分类文件夹已有同名文件时的处理方式：

```toml
conflict_policy = "rename"
```

| 值 | 行为 | 摘要提示 |
|---|---|---|
| `rename`（默认；缺失该项或整个配置缺失时使用） | 新文件改名为 `名称 (1).扩展名`（仍冲突则递增）归档，已有文件与内容不变，两者都保留 | 显示改名后的目标路径 |
| `overwrite` | 只覆盖目标位置的同名文件：新文件替换该文件，根目录原文件消失，目标旧内容不可恢复。目标位置同名项是同名文件夹时跳过，不删除文件夹 | 移动行显示 `（已覆盖同名文件）` |
| `skip` | 冲突的新文件留在下载目录原处，目标位置已有文件不变；其他不冲突的文件照常归档 | 摘要「已跳过」中列出文件名和原因 |

覆盖策略只在用户显式写入配置时生效；不会因为配置读取失败而按覆盖执行（配置错误一律不移动文件）。

## 校验与失败关闭

以下配置问题都会输出明确中文错误、以退出码 `2` 结束，并在移动任何文件之前停止：

- 配置文件不是有效 UTF-8
- 配置文件不是有效 TOML
- `conflict_policy` 不是 `rename`、`overwrite`、`skip` 之一（包括大小写不符、带多余空白、非字符串）
- 出现未知配置项（例如拼写错误的键）
- 显式通过 `--config` 指定的文件不存在或无法读取

缺失默认配置文件、空文件、或没有 `conflict_policy` 项都按默认 `rename` 运行。

## 不写状态

Pouchy 不创建归档状态文件、索引或已处理记录；每次执行结果只取决于下载目录当前文件与目标分类文件夹现状。

行为与校验以 `src/pouchy/config.py`、`src/pouchy/organizer.py` 为准。
