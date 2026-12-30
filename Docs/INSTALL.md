个人数字记忆 M6 · Apple Silicon 安装说明

1 分钟安装
1. 需要 Apple Silicon（arm64）Mac，macOS 26 或更新版本。
2. 双击「个人数字记忆-M6-arm64.dmg」。
3. 将「个人数字记忆.app」拖到同一窗口的 Applications 快捷方式。
4. 推出磁盘镜像，从「应用程序」打开应用。菜单栏图标可打开搜索窗口。
无需 Python、Homebrew、Xcode 或命令行开发工具；运行时、Restic 与 Rclone 已内置。

首次打开与 Gatekeeper
此增量使用 ad-hoc 签名，未经过 Apple Developer ID 公证。
确认来源可信后，若系统阻止打开，可在「系统设置 → 隐私与安全性」
查看阻止记录并选择「仍要打开」，随后确认。不要关闭系统安全保护。
首次检索可使用虚构演示记录；真实导入与云端连接均需另行授权。

卸载
先从菜单栏退出应用，再从「应用程序」将应用移到废纸篓。
数据默认保留在 ~/Library/Application Support/个人数字记忆/。
如需彻底清除，先导出并确认备份可恢复，再手动删除该数据目录。
用户自行设置的库、备份、云端仓库以及钥匙串凭据不随卸载自动删除。

FAQ
• Intel Mac 或旧版 macOS？本包仅支持 arm64 / macOS 26+；预置 Rclone 要求 macOS 26。
• 可以离线运行？本地检索与版本功能可离线；真实云归档需要用户授权及网络。
• 找不到菜单栏图标？确认应用没有被 Gatekeeper 阻止，菜单栏空间足够。
• MCP 如何配置？安装到 /Applications 后复制应用内配置；其他安装位置须修改 command。
• 签名是否等于公证？不是。ad-hoc 仅用于本包完整性验证，未承诺干净 Mac 无提示启动。
• 云服务配置？内置工具不会自动取得用户授权，也不会自动上传数据。

从源码构建（仅开发者）
需要 macOS Swift 编译器和系统 hdiutil/codesign/ditto/zip。
运行 bash Scripts/build.sh，然后 bash Scripts/test.sh。
PDM_PYTHON_ARCHIVE 可指定已校验的便携 Python 压缩包，
PDM_TOOLS_DIR 可指定包含 arm64 restic/rclone 的目录；默认使用任务指定预置路径。
构建不下载依赖，输出位于 dist/，完成后不保留解压 .app。
源码包不重复包含运行时资产；重建须提供相同预置资产。
