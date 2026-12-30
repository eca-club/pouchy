# Pouchy 仓鼠管家

> 开源的下载文件夹分类管理小工具：常驻监控下载目录，把已经下载完成的文件按类型自动归档到分类子文件夹。

**状态**：实验 · **更新**：2026-12-30

## 这是什么

Pouchy 常驻监控你的下载目录，把已经下载完成的文件按类型（文档、图片、视频等）自动归档到分类子文件夹，让下载目录保持整洁。

当前仓库只有最小可运行的工程骨架，自动归档功能尚未实现；后续计划见 Issues。

## 快速开始

需要 Python 3.11 或更高版本。

PowerShell（Windows）：

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
pouchy --version
```

POSIX（Linux / macOS）：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
pouchy --version
```

## 目录结构

完整结构和每个文件的用途见 [STRUCTURE.md](STRUCTURE.md)。

## 状态与路线

- [x] 骨架就绪
- [ ] 下载目录监控与按类型自动归档（尚未实现，见 Issues）
