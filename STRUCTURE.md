# 模板全展开

这是 `eca-club/repo-template` 的完整结构，每个文件都列出来，避免「这个文件是干嘛的」靠猜。

新增或删除文件时同步更新本文件——过期的结构图比没有更糟。

**初始化后本文件要重写**：用 `git ls-files` 列出新项目的实际文件，逐项说明，并删掉下面「模板状态」「初始化之后」两节——它最终描述的是项目，不是模板。

## 模板状态

```text
repo-template/
├─ .template                      空标记：存在 = 还没初始化，初始化后删除
├─ README.md                      项目说明；带项目名、一句话描述、日期三个占位符
├─ AGENTS.md                      长期约定：结构、命令、提交、禁止、文档、计划
├─ CONTRIBUTING.md                12 行流程；其余规则指向 AGENTS.md
├─ SECURITY.md                    漏洞报告渠道、响应时间、PoC 边界
├─ .gitignore                     多语言通用忽略规则（Python/Node/Rust/Go/C/C++/Java/C# 等）
├─ .gitattributes                 文本与二进制判定、统一 LF
├─ .editorconfig                  编辑器格式约定（UTF-8、LF、缩进、去行尾空格）
├─ .gitmessage                    提交信息模板，git 提交时弹出
├─ STRUCTURE.md                   本文件：模板全展开，每个文件的用途
│
├─ src/
│  └─ README.md                   源码目录说明：放什么、语言强约定时怎么改名
├─ tests/
│  └─ README.md                   测试目录说明：怎么跑、fixtures、与 src 同构
├─ scripts/
│  └─ README.md                   脚本说明：一个动作一个文件，bootstrap/build/test/lint/release
├─ deploy/
│  └─ README.md                   部署说明：docker/、部署期配置、密钥不进仓库
│
├─ docs/
│  ├─ README.md                   文档索引与登记约定
│  ├─ requirements.md             空占位：需求（做什么、不做什么）
│  ├─ design.md                   空占位：设计（怎么实现、取舍）
│  ├─ test.md                     空占位：测试策略（不是测试代码）
│  └─ spikes/
│     └─ README.md                spike 规则 + 空索引表
│
├─ .github/
   ├─ pull_request_template.md    PR 模板：做了什么 / 为什么 / 怎么验证 / 检查
   ├─ dependabot.yml              依赖更新；默认只跟 github-actions，按语言加生态
   └─ ISSUE_TEMPLATE/
      ├─ bug.md                   bug 条目：发生了什么 / 期望结果 / 复现步骤 / 环境
      ├─ story.md                 story 条目：背景与价值 / 期望结果 / 范围 / 验收标准 / 风险
      ├─ spike.md                 spike 条目：要回答的问题 / 怎么验证 / 时间盒 / 已知前提
      └─ config.yml               允许空白 issue
```

## 初始化之后

| 变化 | 说明 |
|---|---|
| `.template` 被删 | 换成真实项目，不再有「未初始化」标记 |
| `README.md` 的占位符被替换 | 只剩这一处占位符，共三个 |
| 新增语言工程文件 | `pyproject.toml` / `package.json` / `Cargo.toml` / `go.mod` … 由 AI 按语言生成 |
| `src/` `tests/` `scripts/` `deploy/` 可能改名或删除 | 语言有强约定时从语言；用不上的目录连 README 一起删 |
| `AGENTS.md` 被补全 | 「仓库结构」「常用命令」按实际填写 |
| 可能多出 `ci-<语言>.yml` | 只有明确要 CI 时才建 |

## 谁说了算

| 想知道 | 看哪 |
|---|---|
| 初始化怎么做 | `repo-bootstrap` skill（不在仓库里） |
| 日常约定 | `AGENTS.md` |
| 每个文件的用途 | 本文件 |
| 文档放哪、怎么登记 | `docs/README.md` |
| 各目录放什么 | 对应目录的 `README.md` |
