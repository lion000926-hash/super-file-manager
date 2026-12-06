# 超级文件管理器

版本 `0.9.6ver261206` · 作者 B站阿良Lion

面向 Linux 开源掌机的文件管理器，支持掌机端文件管理、局域网网页传输、Ports 游戏管理、压缩包和回收站。

## 解压安装

从 [Releases](https://github.com/lion000926-hash/super-file-manager/releases/latest) 下载离线安装 ZIP。软件会根据掌机用户空间架构选择 ARM64 或 ARM32 运行环境。适用架构为 AArch64 和 ARMv7 hard-float。

1. 把 ZIP 解压到电脑上。打开解压后的 `ports` 文件夹。
2. 把里面的 `超级文件管理器.sh` 和 `ais-tf-transfer/` 放进掌机已经使用的 Ports 目录。启动脚本和 `ais-tf-transfer/` 必须在同一层。
3. 将 TF 卡插回掌机。必要时刷新前端游戏列表，再从 Ports 打开「超级文件管理器」。

## 各系统的 ROMS 与 Ports 目录

以下是掌机系统内的路径。用电脑读卡时，打开存游戏的分区，找到已有的 `ports` 或 `Ports` 文件夹。不同分区布局下，它可能直接位于分区根目录，也可能位于 `roms` 或 `ROMS` 里。以卡上已有的目录为准，避免解压出 `ports/ports/`。

| 系统 | ROMS 根目录 | 将包内 `ports/` 内容放到 |
| --- | --- | --- |
| AISOS（Pocket AIS） | `/storage/roms/` | `/storage/roms/ports/`，对应游戏卡上的 `ports/` |
| ROCKNIX（如 X35H、R36S） | `/roms/` | `/roms/ports/` |
| ArkOS | 单卡 `/roms/`；启用第二张游戏卡后 `/roms2/` | `/roms/ports/` 或 `/roms2/ports/`，跟随当前游戏卡 |
| AmberELEC / UnofficialOS | `/roms/` | `/roms/ports/` |
| muOS | `/mnt/mmc/ROMS/` | `/mnt/mmc/ROMS/Ports/`，使用其他游戏存储位置时跟随该位置 |
| KNULLI | `/userdata/roms/` | `/userdata/roms/ports/` |

目录参考见 [PortMaster 安装指南](https://portmaster.games/installation/installing-portmaster/)、[ROCKNIX 游戏存放指南](https://rocknix.org/play/add-games/) 和 [muOS PortMaster 安装说明](https://muos.dev/installation/portmaster)。

离线安装包包含 Python、SDL2、SDL2_image、SDL2_ttf、中英文字体、7-Zip、`ip` 和 HTTPS CA 证书。启动器优先使用固件上已经配齐的环境，缺少组件时自动切换到包内环境。管理器从启动脚本旁的 `ais-tf-transfer/` 向上定位 ROMS，支持外层挂载点里的 `ROMS/Ports` 目录。ROM 文件所在卷需要可读写。

掌机仍需要可用的显示和输入驱动，例如能接收 SDL 应用窗口的 Wayland 或 X11 会话。固件只有 PortMaster 时，显示、挂载和启动能力仍以实机为准。首次正常启动和本地文件操作不需要联网。使用局域网网页端时需要联网到同一局域网，下载 Ports 游戏运行库时需要互联网。

## 从源码运行

[`ports/`](ports/) 包含启动脚本、Python 源码、网页端和随包素材。项目由 Python 直接运行，无需编译。源码 ZIP 需要固件提供 Python 3.9 或更高版本、SDL2、SDL2_image、SDL2_ttf 和字体。局域网工具用到 `ip`，7z 压缩包功能需要 `7z`、`7za` 或 `7zz`。

在 Linux 构建主机上，通过 `sh tools/build-runtime.sh arm64 OUTPUT` 和 `sh tools/build-runtime.sh armhf OUTPUT` 生成离线运行环境，再运行 `python3 tools/package-offline.py OUTPUT super-file-manager-offline.zip`。构建要求安装 `debian-archive-keyring`、`apt`、`dpkg` 和 Python 3。包内的 `runtime/ARM架构/licenses/` 记录 Debian 二进制包、对应的源包版本及许可。Debian 源码可按记录的源包名和版本查询。 [Debian Sources](https://sources.debian.org/)

本项目使用 [MIT 许可证](LICENSE)。仓库内的 [QR Code generator](ports/ais-tf-transfer/vendor/qrcodegen.py) 来自 Project Nayuki，保留了其原有的 MIT 许可声明。

## 第一次使用

- 每次打开软件时，会先显示工具箱和「超级文件管理器」标题，再进入文件管理主界面。
- 第一次打开时，软件会根据启动脚本所在的前端系统，找到实际使用的 `gamelist.xml` 并登记自己的封面。优先沿用游戏条目指定的图片位置，其次参考该系统已有封面的位置。找不到时才使用游戏目录中的 `images/`。在 ROCKNIX 等由独立服务管理前端的系统上，首次退出时会在前端保存游玩记录后补齐封面引用。
- 程序启动时自动读取屏幕输出分辨率。4:3、1:1、3:2 和 16:9 采用同一套随宽高调整的布局，文字以实际像素绘制，图片和二维码保持原有比例。可在「Ports 游戏管理 → 环境检测」查看当前输出尺寸。
- `SELECT` 打开侧栏，其中有 TF 卡、局域网管理、设置、关于软件、回收站和 Ports 游戏管理。
- 在「设置」中可单独开启「交换 X/Y 键」和「交换 A/B 键」。两项默认关闭，修改立即生效并自动保存，只影响本软件内的手柄操作。
- `B` 返回上一级，在文件根目录无动作。按 `START` 打开退出确认。
- 阅读 EPUB 时按 `Y` 打开章节目录，网页阅读预览也可直接选择章节。
- 进入「局域网管理」后，用同一局域网里的手机扫掌机屏幕上的二维码，在浏览器管理文件。
- 在网页点「安装 Ports 游戏」，选中 ZIP 或 7z 即开始上传。掌机接收完整压缩包后自动安装。遇到密码、覆盖确认或安装失败时，已收到的包会保留在「Ports 安装目录」中，可以直接重试。
- 「Ports 游戏管理」的待安装包存放在游戏 TF 卡根目录的 `portsgamer/`。程序会在首次打开时尝试创建该目录，可把待安装的 ZIP 放进去。
- 从掌机或网页安装 Ports 后，会按同样规则写入该系统实际使用的游戏列表和封面目录。在掌机「设置」开启「安装后删除安装包」后，两端安装都会在成功写入游戏和列表后删除原 ZIP 或 7z。此选项默认关闭。
- 在 Ports 游戏详情或批量卸载中，确认框会列出要移入回收站的启动脚本、游戏目录和封面。其他游戏仍在使用的目录会保留，未识别到游戏目录时会明确提示只移除入口。
- 复制、解压和安装会显示当前阶段的进度。移动、重命名或无法计算百分比的阶段会显示活动进度条。
