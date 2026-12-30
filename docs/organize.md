# 单次整理

`pouchy` 把下载目录根目录里已下载完成的文件按扩展名归档到分类子文件夹。每次执行只整理一次：不常驻监控、不联网、不写状态文件或已处理记录。

## 用法

```text
pouchy            整理当前系统的默认下载目录
pouchy <目录>     整理指定目录
pouchy --help     查看帮助
pouchy --version  查看版本
```

执行完成后输出整理目录、移动数量、跳过数量，以及每个文件的结果（移动去向或跳过原因）。退出码：`0` 表示整理完成；`2` 表示目录不存在或路径不是目录。

## 默认下载目录

不传目录参数时，按所在系统识别默认下载目录。三条规则都有单元测试用模拟数据覆盖，测试不依赖真实用户目录。

| 系统 | 识别方式 | 依据 |
|---|---|---|
| Windows | 读取当前用户注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders` 下下载文件夹 GUID `{374DE290-123F-4565-9164-39C4925E467B}` 的值，并展开其中的 `%VAR%` 环境变量；读不到或无法展开时回退到 `~/Downloads` | [Known Folder ID: FOLDERID_Downloads](https://learn.microsoft.com/windows/win32/shell/knownfolderid) |
| Linux | 读取 `$XDG_CONFIG_HOME/user-dirs.dirs`（未设置 `XDG_CONFIG_HOME` 时为 `~/.config/user-dirs.dirs`）里的 `XDG_DOWNLOAD_DIR`，展开 `$HOME`；文件或配置项不存在时回退到 `~/Downloads` | [xdg-user-dirs](https://www.freedesktop.org/wiki/Software/xdg-user-dirs/) |
| macOS | 使用 `~/Downloads` | 系统约定的用户下载目录 |

传入目录参数时不读取默认目录，直接整理该目录。

## 分类规则

只按最后一个扩展名判断，不区分大小写（如 `.JPG` 归入图片）。分类文件夹建在待整理目录下，只有确实有文件移入时才创建。

| 分类文件夹 | 扩展名 |
|---|---|
| 文档 | `.pdf` `.doc` `.docx` `.xls` `.xlsx` `.ppt` `.pptx` `.txt` `.md` `.rtf` `.odt` `.ods` `.odp` `.csv` `.epub` `.mobi` `.azw3` |
| 图片 | `.jpg` `.jpeg` `.png` `.gif` `.bmp` `.webp` `.tif` `.tiff` `.svg` `.heic` `.heif` `.ico` `.raw` `.psd` |
| 视频 | `.mp4` `.mkv` `.avi` `.mov` `.wmv` `.flv` `.webm` `.m4v` `.mpg` `.mpeg` `.3gp` `.rmvb` `.m2ts` |
| 音频 | `.mp3` `.wav` `.flac` `.aac` `.ogg` `.m4a` `.wma` `.opus` `.aiff` `.ape` |
| 压缩包 | `.zip` `.rar` `.7z` `.tar` `.gz` `.bz2` `.xz` `.tgz` `.tbz2` `.txz` |

复合扩展名按最后一段判断，例如 `backup.tar.gz` 按 `.gz` 归入 `压缩包`。不在表中的扩展名，以及没有扩展名或隐藏文件（如 `.gitignore`），都留在原处，不会创建「其他」之类的文件夹；它们会计入摘要的跳过数量，原因为「无法识别的文件类型」。

内置规则以 `src/pouchy/categories.py` 为准。

## 跳过规则

以下文件不会被移动，保留在根目录原位置，并计入摘要的跳过数量：

- 扩展名是 `.part`、`.crdownload`、`.download`、`.tmp` 的临时/未完成文件；`.aria2` 控制文件本身也按未完成文件跳过，不区分大小写
- 存在同名 `.aria2` 控制文件的文件：例如根目录同时有 `ubuntu.iso` 与 `ubuntu.iso.aria2` 时，`ubuntu.iso` 会被跳过，避免移动可能仍在下载的文件
- 无法识别扩展名或无扩展名的文件

其他形式的未完成下载（例如浏览器自定义的临时后缀）当前不做识别，这是有意的保守规则；下载完成检测由后续故事增强。

## 同名冲突

目标分类文件夹已有同名文件时，新文件重命名为 `名称 (1).扩展名`；若仍冲突则递增为 `名称 (2).扩展名`，以此类推。已有文件内容不变，两个文件都保留，扩展名大小写保持原样（如 `Photo (1).JPG`）。

## 已有分类文件夹

分类目标就是下载目录下的 `文档`、`图片`、`视频`、`音频`、`压缩包` 子文件夹。如果这些文件夹已经存在，会直接复用其中的同名文件夹：里面的原有文件不会被本次整理移动或覆盖，新文件进入该文件夹（同名时走冲突重命名）。

注意：这些同名分类文件夹从此视为由 Pouchy 管理；后续版本若开启清理能力，其中的文件可能被清理。有不想交给 Pouchy 管理的文件，请改用其他文件夹名。

## 只扫描根目录

只处理待整理目录第一层的文件。任何子文件夹（分类文件夹、用户自建文件夹及其更深层）中的文件都不会被当作待整理来源，也不会被移动。

用户把已归档文件放回下载目录根目录后，下次执行会再次整理它。

## 重复执行

对同一目录重复执行是安全的：已移入分类文件夹的文件不会再被扫描或移动。第二次执行通常显示移动 0 个文件；根目录里留着的临时文件、控制文件与无法识别的文件仍会显示为跳过。
