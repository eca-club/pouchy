# Pouchy 仓鼠管家

> 开源的下载文件夹分类管理小工具：把下载目录根目录里已下载完成的文件按类型归档到分类子文件夹。

**状态**：实验 · **更新**：2026-12-31

## 这是什么

Pouchy 帮你整理下载目录：执行一条命令，它会把下载目录**根目录**里已下载完成的文件，按扩展名移到对应的分类子文件夹（文档、图片、视频、音频、压缩包），让下载目录保持整洁。

未完成的下载、无法识别的文件会留在原处；同名文件默认不会互相覆盖，也可以通过配置选择覆盖或跳过。当前提供单次整理，常驻监控等能力尚未实现，见 Issues。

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
pouchy --config <文件>    指定配置文件
pouchy --help             查看帮助
```

整理完成后会输出移动与跳过的数量，并列出每个文件的结果。

- 只处理指定目录根目录的文件，不会进入任何子文件夹
- 已下载完成的常见文件按扩展名移入 `文档`、`图片`、`视频`、`音频`、`压缩包`
- 未完成/临时文件（如 `.part`、`.crdownload`、`.download`、`.tmp`）和存在同名 `.aria2` 控制文件的文件跳过
- 无法识别或无扩展名的文件留在原处
- 目标文件夹已有同名文件时默认重命名为 `名称 (1).扩展名`，已有文件不变；可在配置中选择 `overwrite`（覆盖）或 `skip`（跳过）
- 单个文件移动失败不会中断整次整理，会在摘要中说明原因

分类规则、默认下载目录识别方式、失败处理与接管已有分类文件夹的注意事项见 [docs/organize.md](docs/organize.md)，配置文件位置与冲突策略见 [docs/config.md](docs/config.md)。

## 目录结构

完整结构和每个文件的用途见 [STRUCTURE.md](STRUCTURE.md)。

## 状态与路线

- [x] 骨架就绪
- [x] 单次整理：按类型归档下载目录根目录的文件
- [x] 冲突策略可配：重命名（默认）、覆盖、跳过
- [ ] 常驻监控与下载完成检测（尚未实现，见 Issues）
