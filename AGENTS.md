# AGENTS.md

给在本仓库工作的 AI 与人的长期约定。

## 仓库结构

```
src/pouchy/      Python 包源码；命令行入口在 cli.py
tests/           pytest 测试
docs/            文档索引与需求占位；README 只放一屏，细节进这里
.github/         Issue 表单、PR 模板、dependabot、CI
```

每个文件的用途见根目录的 `STRUCTURE.md`，那里是唯一清单。

## 常用命令

| 任务 | 命令 |
|---|---|
| 安装开发依赖 | `python -m pip install -e ".[dev]"` |
| 静态检查 | `ruff check .` |
| 格式检查 | `ruff format --check .` |
| 测试 | `pytest` |

## 团队容量

每个冲刺纳入的任务功能点总和上限为 24：`size/s` = 1、`size/m` = 2、`size/l` = 4。`size/xl` 不得直接纳入冲刺，须先拆分为更小条目。

## 提交

- 格式：`<type>(<scope>): <中文描述>`，type ∈ `feat fix docs chore refactor test`
- 主题行 ≤ 50 字，不加句号；正文写「为什么」
- 一提交一件事；不改写已推送的历史

## 禁止

- 提交 `.env`、密钥、令牌、证书私钥
- 提交超过 5 MB 的二进制（走 Release 或 Git LFS）
- 提交本机绝对路径、个人机器名

## 文档

- 结论要给出来源，给不出就标「推测」
- README 控制在 100 行内，超了拆进 `docs/`
- 新增文档或目录，在 `docs/README.md` 补一行

## 计划与进度

- 待办、优先级、进度放 Issues，不写进仓库
- 仓库里只留结论和决定：计划会变，写进去就得维护两遍
