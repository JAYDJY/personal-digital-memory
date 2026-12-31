# 安装个人数字记忆

适用于搭载 Apple Silicon 的 Mac，要求 macOS 26 或更新版本。安装包已内置 Python、Restic 和 Rclone，无需安装开发工具。

## 下载与校验

1. 从 [GitHub 最新发行版](https://github.com/JAYDJY/personal-digital-memory/releases/latest) 的 Assets 下载 arm64 DMG 和同版 SHA256SUMS.txt，放在同一目录。Source code 是源码包。
2. 在该目录打开终端，运行以下命令。

    shasum -a 256 -c SHA256SUMS.txt

3. 确认对应 DMG 显示 OK。若文件缺失或摘要不符，请停止安装，检查是否下载了同一版本的两个文件。

## 安装与升级

升级前先备份数据并退出旧版。双击 DMG，将「个人数字记忆.app」拖入「应用程序」，升级时替换原应用，保留原数据目录。推出镜像，再从「应用程序」启动。点击菜单栏图标可打开主窗口。

当前版本未经 Apple 公证。校验只能核对文件与清单是否一致。若系统阻止启动，请先确认来源可信，查看「系统设置 → 隐私与安全性」中的提示。若提示文件已损坏或存在恶意软件，请停止安装。

## 卸载与数据

退出应用后，将应用移到废纸篓。默认数据保留在 ~/Library/Application Support/个人数字记忆/。自定义目录、备份和云端仓库需单独管理。清理数据前请确认备份可以恢复。
