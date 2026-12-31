# 开机自启

`pouchy autostart` 管理登录系统后自动在后台运行常驻监控（`pouchy watch`）的自启项。默认关闭；开启后，登录系统会自动启动 `pouchy watch` 并开始监控，关闭后移除自启项。

## 用法

```text
pouchy autostart status    查看当前状态
pouchy autostart enable    开启开机自启
pouchy autostart disable   关闭开机自启
pouchy autostart --help    查看帮助
```

`autostart` 按第一个位置参数识别；目录名本身是 `autostart` 时，单次整理请写成 `pouchy ./autostart` 或 `pouchy -- autostart`。

- `status`：输出 `开机自启：已开启（<自启项位置>）` 或 `开机自启：已关闭（<自启项位置>）`；开启时若读到启动命令，会额外输出 `启动命令：...`。
- `enable`：写入或覆盖自启项，成功后退出码 `0`；重复执行不会产生重复条目。
- `disable`：移除自启项，成功后退出码 `0`；自启项本来就不存在时同样成功。
- 读取、写入或移除失败时向 stderr 输出 `错误：<原因>`，退出码 `1`；参数错误由参数解析报错，退出码 `2`。自启管理失败不影响单次整理、常驻监控等其它命令。

## 各平台登记位置

| 平台 | 自启项 | 机制 |
|---|---|---|
| Windows | 当前用户注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，值名 `Pouchy`（`REG_SZ`） | 登录时由 Windows 运行该命令 |
| Linux | `${XDG_CONFIG_HOME:-~/.config}/autostart/pouchy.desktop`（`XDG_CONFIG_HOME` 为相对路径时按规范忽略） | XDG Autostart 桌面项，`Terminal=false`；适用于 GNOME、KDE、XFCE 等遵循该规范的桌面环境 |
| macOS | `~/Library/LaunchAgents/com.pouchy.autostart.plist` | 用户 LaunchAgent，`RunAtLoad=true`、`ProcessType=Background`；下次图形登录时由 launchd 加载 |

登记的命令是当前运行 Pouchy 的 Python 解释器加 `-m pouchy watch`：

- Windows：命令写成 `"<pythonw.exe 或 python.exe 的路径>" -m pouchy watch`。同目录存在 `pythonw.exe` 时优先用它，登录后不弹出控制台窗口；没有时退回 `python.exe`。
- Linux：桌面项的 `Exec` 按 Desktop Entry 规范编码：先对每个参数做 Exec 引号层转义（含空格等保留字符时加双引号，并转义 `"`、`` ` ``、`$`、`\`；`%` 写成 `%%`），再对整串做 key-file 字符串层转义（每个 `\` 写成 `\\`，换行 / 回车 / 制表符写成对应的反斜杠转义序列）。`tests/test_autostart.py` 对含空格、中文、`%`、`$`、双引号、反引号和反斜杠的路径断言生成的 `Exec` 行。
- macOS：`ProgramArguments` 是参数数组，路径原样写入 XML plist，空格与中文不需要额外转义。

自启命令只运行 `pouchy watch`（不带其它参数），因此登录后监控的是默认下载目录、读取默认位置的配置文件；这与手动执行 `pouchy watch` 的行为一致。

## 开启、关闭与状态

- **默认关闭**：Pouchy 不会预先登记任何自启项；没有登记项时 `status` 报告已关闭。
- **幂等**：重复 `enable` 覆盖同一个注册表值 / 同一个桌面项 / 同一个 plist，不产生第二条；重复 `disable` 同样成功。再次执行 `enable` 会把启动命令更新为当前解释器的路径。
- **enable 只登记自启项**，不会立刻启动常驻监控，也不会停掉手动运行的常驻监控；下次登录时生效。
- **disable 只移除自启项**，不会结束当前正在运行的 `pouchy watch` 进程；下次登录不再自启。
- **status 只判断对应自启项是否存在**，不校验它指向的程序路径是否仍是当前解释器；若移动了 Python 环境或改了虚拟环境路径，重新运行 `enable` 更新登记路径。
- Windows 只写当前用户 `HKCU`；Linux / macOS 只写当前用户家目录或 `XDG_CONFIG_HOME` 下的文件，不需要管理员权限。
- 关闭自启不会改动配置、分类规则或已有文件。

## 失败处理

以下情况都会输出明确中文错误并以退出码 `1` 结束，不会改写其它自启项，也不会影响其它命令：

- 无权读取、写入或删除注册表值（Windows）
- 无权读取自启项、创建自启目录或写入桌面项 / plist，或无法删除该文件（Linux / macOS）
- 当前系统不是 Windows / Linux / macOS

失败时不会破坏已有的其它登录自启项；例如 Windows 注册表中其他程序的 Run 值保持不变。

## 边界与已知限制

- 仅支持当前用户级自启，不提供系统级（所有用户）自启。
- Linux 只覆盖 XDG Autostart 桌面项这一常见方式；不提供 systemd 用户服务、`/etc` 级配置或无桌面环境的自启方式。使用 systemd-only 的发行版需要用户自行配置。
- macOS 的 `enable` / `disable` 只写入或删除 LaunchAgent 文件，不调用 `launchctl`；对当前已登录会话不立即生效，下次登录时生效。
- Windows 使用当前用户 Run 注册表项，不使用启动文件夹或计划任务。
- 自启项登记的是当前 Python 解释器路径；移动解释器或虚拟环境后需重新 `enable`。由打包后的独立可执行文件登记自启命令属于发布故事范围，本功能尚未支持。
- 不提供图形界面 / 托盘入口；自启管理只有命令行。
