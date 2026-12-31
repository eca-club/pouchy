# 通知与日志

每次整理产生结果后，Pouchy 会尽力发送桌面通知，并把每个文件的移动、跳过、失败写入本地日志。两者都不包含文件内容，也不发起网络请求；通知或日志不可用时静默降级，不影响整理与监控。

## 单次整理与常驻模式

- 单次整理（`pouchy`）：整次整理完成后发送一条通知；本次每个移动、跳过、失败各写一条日志。
- 常驻监控（`pouchy watch`）：每整理完一个文件（每次交给整理层的结果，即一次移动或一次跳过/失败）写一条日志，并发送一条该结果的摘要通知。移动失败后自动重试时，每次失败都会记录并通知；重试成功后再记录一条移动并通知一次。没有产生整理结果的情况（文件在移动前发生变化被放弃、整理层抛出错误）不写日志、不发通知，错误仍按 [watch.md](watch.md) 输出到 stderr。
- 两种模式共用同一份日志文件、同一套通知降级规则与同一种摘要格式；通知或日志失败（含程序缺失、无法写入）都静默跳过，不影响单次整理的退出码，也不中断常驻监控与后续整理。

## 桌面通知

一次整理完成后发送一次。标题为「Pouchy 整理完成」，正文包含整理目录、移动数量、跳过数量；有移动失败时注明「其中失败 N 个」（失败同时计入跳过数量）。

| 系统 | 方式 | 不可用时 |
|---|---|---|
| Windows | PowerShell 的 Windows.UI.Notifications Toast | 找不到 PowerShell 或通知服务不可用，不弹通知 |
| macOS | osascript 的 display notification | 找不到 osascript 或通知权限被拒，不弹通知 |
| Linux | notify-send | 未安装 notify-send 或没有通知服务，不弹通知 |

通知是附加能力：对应命令不存在、退出码非 0、启动失败或超过 5 秒未完成时静默跳过，不输出错误、不影响整理结果与退出码。通知不需要额外 Python 包，只使用系统自带工具。系统设置（勿扰模式、通知权限、应用未注册等）可能让通知不显示，这属于系统行为。

## 本地日志

日志文件位置可用 `pouchy logs --path` 直接查看：

| 系统 | 默认位置 |
|---|---|
| Windows | `%LOCALAPPDATA%\pouchy\logs\pouchy.log`（`LOCALAPPDATA` 未设置或为相对路径时用 `~/AppData/Local/pouchy/logs/pouchy.log`） |
| macOS | `~/Library/Logs/pouchy/pouchy.log` |
| Linux | `$XDG_STATE_HOME/pouchy/logs/pouchy.log`（未设置或为相对路径时用 `~/.local/state/pouchy/logs/pouchy.log`） |

环境变量 `POUCHY_LOG_FILE` 设为绝对路径时覆盖上述位置；相对路径会被忽略。

格式为 UTF-8 文本，每行一条 JSON 记录：

- `time`：带时区的 ISO 8601 时间
- `action`：`move`（移动）、`skip`（跳过）或 `fail`（失败）
- `path`：源文件或留在原处的文件路径
- `destination`：仅移动记录有，目标路径
- `reason`：跳过与失败记录有，跳过或失败的原因；失败的 `reason` 以「移动失败：」开头并包含系统错误原因。覆盖同名文件的移动记录，`reason` 为「已覆盖同名文件」

日志只记录路径、动作与原因，不读取、不记录文件内容；只写入本机文件，不上传、不发网络请求、不调用遥测。

大小上限：已写文件加上本次写入超过 1 MiB 时，先把现有日志滚动为同目录的 `pouchy.log.1`（只保留一份备份，旧备份被覆盖），再把本次记录写入新的 `pouchy.log`；因此通常不超过约 2 MiB。单次写入本身超过上限时仍会完整写入，不截断记录。

日志写入失败（目录无法创建、磁盘满、权限不足）时静默跳过该次日志，不影响整理结果与退出码。

## 查看日志

```text
pouchy logs              显示最近 20 条日志与日志文件位置
pouchy logs -n 5         显示最近 5 条（--lines 同义）
pouchy logs --path       只输出日志文件位置
```

输出示例：

```text
日志文件：/home/user/.local/state/pouchy/logs/pouchy.log
2026-12-31T15:50:06+08:00 [移动] /home/user/Downloads/report.pdf -> /home/user/Downloads/文档/report.pdf
2026-12-31T15:50:06+08:00 [跳过] /home/user/Downloads/unknown.xyz：无法识别的文件类型
2026-12-31T15:50:06+08:00 [失败] /home/user/Downloads/broken.pdf：移动失败：Permission denied
```

`-n/--lines` 只接受正整数，非法值以中文报错并返回退出码 2。日志文件不存在或不可读时输出日志文件位置与「暂无日志。」并返回 0；无法解析的行会被忽略。`pouchy logs` 本身不写日志，也不发送通知。
