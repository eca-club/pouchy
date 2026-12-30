# AGENTS.md

给在本仓库工作的 AI 与人的长期约定。根目录有 `.template` 空文件时说明仓库还没初始化，先按 `repo-bootstrap` skill 走。

## 仓库结构

```
src/             源码；语言有强约定时改用 cmd/、src/main/java 等
tests/           测试代码与测试资产
scripts/         开发与自动化脚本，一个动作一个文件
deploy/          部署与基础设施
docs/            文档索引；README 只放一屏，细节进这里
docs/spikes/     限时实验与结论；代码可删，结论要留
.github/         Issue 表单、PR 模板、dependabot；CI 按需生成
```

每个文件的用途见根目录的 `STRUCTURE.md`，那里是唯一清单。

## 常用命令

按项目实际语言填；没有就删掉整张表：

| 任务 | 命令 |
|---|---|
| 静态检查 | （初始化时填写） |
| 测试 | （初始化时填写） |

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
