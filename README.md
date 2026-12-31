# Pouchy 仓鼠管家

> 开源的下载文件夹分类管理小工具：把下载目录根目录里已下载完成的文件按内置或自定义规则归档到目标文件夹。

**状态**：实验 · **更新**：2026-12-31

## 这是什么

Pouchy 帮你整理下载目录：执行一条命令，它会把下载目录**根目录**里已下载完成的文件，按内置规则移到对应的分类子文件夹（文档、图片、视频、音频、压缩包），也可以按配置文件里的扩展名、文件名正则与目标目录规则归档，让下载目录保持整洁。

未完成的下载、无法识别的文件会留在原处；同名文件默认不会互相覆盖，也可以通过配置选择覆盖或跳过。提供单次整理与常驻监控：`pouchy` 整理一次，`pouchy watch` 常驻监控，新文件下载完成后自动归档；不想手写配置文件时，可用 `pouchy gui` 在图形界面中修改分类规则与冲突策略并校验保存。

## 快速开始

需要 Python 3.11 或更高版本。

PowerShell（Windows）：

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
pouchy --version
pouchy
```

POSIX（Linux / macOS）：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
pouchy --version
pouchy
```

## 使用

```text
pouchy                    整理当前系统的默认下载目录
pouchy <目录>             整理指定目录
pouchy watch              常驻监控默认下载目录，新文件完成后自动归档（按 Ctrl+C 停止）
pouchy watch <目录>       常驻监控指定目录
pouchy autostart enable   开启登录后自动在后台常驻（status 查看 / disable 关闭）
pouchy --config <文件>    指定配置文件
pouchy logs               查看最近的整理日志与日志文件位置
pouchy logs -n 5          查看最近 5 条日志
pouchy logs --path        只查看日志文件位置
pouchy gui                打开图形化配置编辑器（需要桌面环境与 tkinter）
pouchy gui --config <文件> 用编辑器打开指定配置文件
pouchy --help             查看帮助
```

整理完成后（单次整理每次执行、常驻监控每整理完一个文件）会输出移动与跳过的数量，并列出每个文件的结果；同时尽力发送一条桌面通知（单次整理同步发送；常驻监控在独立后台线程异步发送，不阻塞扫描与整理），并把每次移动、跳过、失败写入本地日志。占用检测降级或检测不完整时还会在终端输出 `提示：...`，并把降级说明写入同一份本地日志（`action=notice`，`pouchy logs` 显示为 `[降级]`）。通知或日志不可用时静默跳过，不影响整理与监控；日志不含文件内容、不联网。

目录名本身是 `watch`、`autostart`、`logs` 或 `gui` 时，用 `pouchy ./watch`、`pouchy -- watch`、`pouchy -- autostart`、`pouchy -- logs` 或 `pouchy -- gui` 做单次整理；直接写 `pouchy watch`、`pouchy autostart`、`pouchy logs`、`pouchy gui` 会当作子命令。

- 只处理指定目录根目录的文件，不会进入任何子文件夹
- 默认按扩展名移入 `文档`、`图片`、`视频`、`音频`、`压缩包`；可在配置中用 `[[rules]]` 按扩展名或文件名正则自定义分类与目标目录（含下载目录之外的目录）
- 多条规则匹配时按配置顺序先匹配先得；用户规则可覆盖或扩展内置默认规则，也可关闭默认规则
- 未完成/临时文件（如 `.part`、`.crdownload`、`.partial`、`.opdownload`、`.download`、`.tmp`、`.aria2`）跳过；同名 `.aria2` 控制文件按 bitfield 全部分片置位、无在途分片且主文件达到记录的总长度判定完成（适配 aria2 默认 prealloc）；被其他程序占用的文件等待释放后整理；占用检测不可用或不完整时带 `.aria2` 控制文件的文件恢复保守等待并提示、写日志
- 无法识别或无扩展名的文件留在原处
- 目标文件夹已有同名文件时默认重命名为 `名称 (1).扩展名`，已有文件不变；可在配置中选择 `overwrite`（覆盖）或 `skip`（跳过）
- 目标文件夹不存在时自动创建；无法创建或不可写时明确报错且不移动任何文件
- 待整理目录不可读时明确报错并返回退出码 `2`，不移动任何文件
- 单个文件移动失败不会中断整次整理，会在摘要中说明原因
- `pouchy watch` 复用同一套规则、跳过规则、冲突策略与整理逻辑：启动时整理根目录已有的已完成文件，之后新文件在写入稳定后自动归档；只关注根目录，不扫描子文件夹；同一时间只允许一个常驻实例；不写状态文件，重启不会重复整理已归档文件

分类规则、默认下载目录识别方式、失败处理与接管已有目标文件夹的注意事项见 [docs/organize.md](docs/organize.md)；常驻监控的完成判定、等待与移动、单实例、重启和边界见 [docs/watch.md](docs/watch.md)；开机自启的三平台登记位置、命令与限制见 [docs/autostart.md](docs/autostart.md)；配置文件位置、规则格式与可复制示例、冲突策略与校验见 [docs/config.md](docs/config.md)；图形化配置编辑器的编辑范围、校验保存与降级见 [docs/gui.md](docs/gui.md)；桌面通知、日志字段、位置与滚动规则见 [docs/notify-logs.md](docs/notify-logs.md)。

## 目录结构

完整结构和每个文件的用途见 [STRUCTURE.md](STRUCTURE.md)。

## 状态与路线

- [x] 骨架就绪
- [x] 单次整理：按类型归档下载目录根目录的文件
- [x] 冲突策略可配：重命名（默认）、覆盖、跳过
- [x] 自定义分类规则：扩展名、文件名正则与目标目录
- [x] 常驻监控：新文件下载完成后自动归档
- [x] 整理结果可见：桌面通知与本地日志（`pouchy logs`）
- [x] 开机自启：登录后自动启动常驻监控（默认关闭）
- [x] 下载完成检测增强：aria2 精确判定与文件占用检测
- [x] 图形化配置编辑器：`pouchy gui` 查看、修改并校验保存配置
