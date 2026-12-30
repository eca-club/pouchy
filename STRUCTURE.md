# Pouchy 项目结构

本文件是仓库的完整文件清单，新增或删除文件时同步更新——过期的结构图比没有更糟。

```text
pouchy/
├─ README.md                      项目说明：是什么、快速开始、状态
├─ AGENTS.md                      给 AI 与人的长期约定：结构、命令、提交、文档
├─ CONTRIBUTING.md                贡献流程；其余规则指向 AGENTS.md
├─ SECURITY.md                    漏洞报告渠道、响应时间、PoC 边界
├─ STRUCTURE.md                   本文件：仓库文件清单与用途
├─ pyproject.toml                 工程与工具配置：hatchling 构建、依赖、pouchy 入口、pytest + coverage（80% 门禁）、ruff
├─ .gitignore                     通用忽略规则（含 Python）
├─ .gitattributes                 文本与二进制判定、统一 LF
├─ .editorconfig                  编辑器格式约定（UTF-8、LF、缩进、去行尾空格）
├─ .gitmessage                    提交信息模板
│
├─ src/
│  └─ pouchy/
│     ├─ __init__.py              包元数据：版本号
│     ├─ __main__.py              支持 python -m pouchy 运行
│     ├─ categories.py            内置分类规则：扩展名到分类文件夹
│     ├─ config.py                用户配置：配置文件路径、冲突策略读取与校验
│     ├─ locations.py             识别 Windows / Linux / macOS 默认下载目录
│     ├─ organizer.py             单次整理：跳过规则、冲突策略、失败处理与移动
│     └─ cli.py                   命令行入口：整理目录、配置文件、摘要输出、--version 与帮助
│
├─ tests/
│  ├─ test_categories.py          分类规则的单元测试
│  ├─ test_config.py              配置路径、读取、默认值与非法配置的单元测试
│  ├─ test_locations.py           三平台默认下载目录识别的单元测试（模拟数据，含 XDG 回退）
│  ├─ test_organizer.py           整理的集成测试：分类、跳过、冲突策略、失败处理、幂等、本地执行
│  └─ test_cli.py                 命令行测试：默认目录、指定目录、配置策略、摘要与错误
│
├─ docs/
│  ├─ README.md                   文档索引与登记约定
│  ├─ requirements.md             需求占位：以飞书版本为准，同步写入本仓库
│  ├─ organize.md                 单次整理：用法、默认目录、分类、跳过、冲突与失败处理
│  └─ config.md                   配置：文件位置、冲突策略与校验
│
└─ .github/
   ├─ pull_request_template.md    PR 模板：做了什么 / 为什么 / 怎么验证 / 检查
   ├─ dependabot.yml              依赖更新：github-actions 与 pip 生态
   ├─ workflows/
   │  ├─ ci-python.yml            CI：PR 与 main/sprint 分支推送跑 Ubuntu × Python 3.11/3.13，ruff + 格式 + pytest（含 80% 覆盖率门禁）
   │  └─ ci-release.yml           CI（交付版本）：v* 标签推送跑 Windows/Linux/macOS × Python 3.11/3.13 完整矩阵，步骤与门禁同上
   └─ ISSUE_TEMPLATE/
      ├─ bug.md                   bug 条目
      ├─ story.md                 story 条目
      ├─ spike.md                 spike 条目
      └─ config.yml               允许空白 issue
```

## 谁说了算

| 想知道 | 看哪 |
|---|---|
| 日常约定 | `AGENTS.md` |
| 每个文件的用途 | 本文件 |
| 文档放哪、怎么登记 | `docs/README.md` |
| 怎么跑检查与测试 | `AGENTS.md` 的「常用命令」 |
