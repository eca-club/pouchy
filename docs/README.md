# 文档

这里放 README 装不下的细节：方案、调研、操作手册、复盘。

## 现有

| 文档 | 内容 |
|---|---|
| [requirements.md](requirements.md) | 需求占位：以飞书版本为准，由飞书写入并同步到本仓库 |
| [organize.md](organize.md) | 单次整理：用法、默认下载目录、分类与跳过规则、aria2 与占用判定、托管文件夹、冲突与失败处理 |
| [watch.md](watch.md) | 常驻监控：用法、完成判定（aria2/占用）、降级说明、不阻塞监听、单实例、重启与资源占用 |
| [autostart.md](autostart.md) | 开机自启：三平台登记位置、命令、开关与状态、失败处理与边界 |
| [config.md](config.md) | 配置：文件位置、自定义规则格式与示例、冲突策略、目标目录与校验 |
| [notify-logs.md](notify-logs.md) | 桌面通知与本地日志：单次与常驻的行为、平台方式与降级、日志位置/字段/滚动（含降级提示）、`pouchy logs` 用法 |

仓库整体结构见根目录的 [`STRUCTURE.md`](../STRUCTURE.md)。

## 约定

- 一页一个主题，文件名用 `主题.md`
- 新增后在本页登记一行：`| [文件名](文件名) | 一句话 |`
- 计划、进度、待办放 Issues，不要写成文档
