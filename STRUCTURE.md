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
│     ├─ categories.py            内置默认分类规则数据：扩展名到分类文件夹
│     ├─ config.py                用户配置：文件路径、冲突策略、自定义规则解析与校验、TOML 序列化与原子保存
│     ├─ gui.py                   图形化配置编辑器：tkinter 窗口、表单与配置互转、保存校验与无图形环境降级
│     ├─ locations.py             识别 Windows / Linux / macOS 默认下载目录
│     ├─ aria2.py                 有界解析 aria2 控制文件的 bitfield、总长度与在途分片，判定下载是否完成
│     ├─ logs.py                  本地整理日志：平台默认位置、追加、滚动上限、读取最近记录与格式化；含降级提示记录
│     ├─ notify.py                整理完成后的桌面通知：三平台原生方式、摘要构造、静默降级
│     ├─ occupancy.py             文件占用检测：Windows / Linux / macOS 适配、保守降级与日志记录器
│     ├─ organizer.py             单次整理：按规则匹配、完成与占用判定、目标目录预检、冲突策略、失败处理与移动
│     ├─ rules.py                 分类规则匹配（扩展名/文件名正则）与目标目录解析（供整理与后续监控复用）
│     ├─ watch.py                 常驻监控：根目录扫描、完成判定状态机、后台整理、降级提示与单实例锁
│     ├─ autostart.py             开机自启：Windows Run 注册表、Linux XDG Autostart、macOS LaunchAgent 的登记、查询与移除
│     └─ cli.py                   命令行入口：单次整理与 watch / autostart / logs / gui 子命令分派、配置文件、摘要与降级提示、--version 与帮助
│
├─ tests/
│  ├─ conftest.py                 测试公共隔离：日志文件与桌面通知不触碰真实用户环境
│  ├─ test_aria2.py               aria2 控制文件解析与 bitfield/在途分片完成判定的单元测试
│  ├─ test_categories.py          分类规则的单元测试
│  ├─ test_config.py              配置路径、规则解析、默认值与非法配置的单元测试
│  ├─ test_config_io.py           配置序列化往返、非法配置拒绝写入与原子保存失败的单元测试
│  ├─ test_locations.py           三平台默认下载目录识别的单元测试（模拟数据，含 XDG 回退）
│  ├─ test_logs.py                日志位置、记录字段（含降级提示）、滚动上限、读取容错与格式化的单元测试
│  ├─ test_notify.py              三平台通知命令构造、不可用/失败降级与摘要内容的单元测试
│  ├─ test_occupancy.py           文件占用检测测试：三平台适配器判定逻辑、降级/受限与轮次复用
│  ├─ test_organizer.py           整理的集成测试：默认/自定义规则、aria2 完成判定、占用与降级、目标目录、跳过、冲突、失败处理、幂等、文件名筛选
│  ├─ test_rules.py               规则匹配、优先级与目标目录解析的单元测试
│  ├─ test_watch.py               常驻监控测试：就绪判定、aria2 与占用等待/释放、降级提示、节流、不阻塞、单实例、重启与回调
│  ├─ test_autostart.py           开机自启测试：三平台登记/移除/幂等、路径转义、失败处理与平台选择
│  ├─ test_watch_logs.py          常驻路径接入测试：结果与降级提示写日志、每次结果发通知、失败不中断监控
│  ├─ test_cli.py                 命令行测试：默认/指定目录、自定义规则、配置策略、摘要与降级提示、watch / autostart / logs 入口与错误
│  ├─ test_cli_logs.py            命令行测试：logs 子命令、整理结果与降级提示写入日志、通知接入、降级不阻塞
│  └─ test_gui.py                 图形化编辑器测试：表单与校验、CLI 入口与降级路径、真实 Tk 界面冒烟（无显示自动跳过）
│
├─ docs/
│  ├─ README.md                   文档索引与登记约定
│  ├─ requirements.md             需求占位：以飞书版本为准，同步写入本仓库
│  ├─ organize.md                 单次整理：用法、默认目录、分类、跳过与占用判定、托管文件夹、冲突与失败处理
│  ├─ watch.md                    常驻监控：用法、完成判定（aria2/占用）、降级说明、不阻塞监听、单实例、重启与资源占用
│  ├─ autostart.md                开机自启：三平台登记位置、命令、开关与状态、失败处理与边界
│  ├─ config.md                   配置：文件位置、规则格式与示例、冲突策略、目标目录与校验
│  ├─ gui.md                      图形化配置编辑器：入口、可编辑内容、校验与原子保存、降级与验证记录
│  └─ notify-logs.md              通知与日志：平台通知方式与降级、日志位置/字段/滚动（含降级提示 action=notice）、pouchy logs 用法
│
└─ .github/
   ├─ pull_request_template.md    PR 模板：做了什么 / 为什么 / 怎么验证 / 检查
   ├─ dependabot.yml              依赖更新：github-actions 与 pip 生态
   ├─ workflows/
   │  ├─ ci-python.yml            CI：PR 与 main/sprint 分支推送跑 Ubuntu × Python 3.11/3.13，ruff + 格式 + pytest（含 80% 覆盖率门禁）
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
