# M6-A 独立打包增量

仅基于 M5 最终封板源码，不含其他执行者的 M6 增量，不是 M6-Final。
基线 SHA-256：1a49462dec960fac96f5b83ccf02406a1f470c2cd82e0c6918e5823db197729f。

## 变更与复现

- Scripts/build.sh：内置便携 Python、Restic、Rclone；裁剪指定标准库目录和缓存；逐文件签名后签应用；生成 ZIP 和 UDZO DMG；退出时清理暂存应用。
- PythonBridgeBackend.swift / Models.swift：Bundle Python 优先，-B，透传内置工具目录；仅无运行时的开发态使用系统 Python。
- bundled_tools.py 统一默认发现顺序：环境指定的 Bundle bin、相邻 bin、用户预置工具目录、PATH。PDM_FORCE_BUNDLED=1 时禁止后两种回退，且忽略宿主工具覆盖。普通开发测试保留显式禁用/指定工具参数的原有语义。
- cloud_proxy.py 和 Google Drive 授权界面也使用内置 rclone。
- MCP 配置的实际生成位置在 Backend/bridge.py；界面的复制按钮直接使用该响应，默认 command 已改为 /Applications 内置 Python。
- Scripts/test.sh：用打包 Python 跑原有 76 项，再跑 Swift 自测与包校验；追加剥离环境的真实检索、快照、Rclone 本地归档、释放与回读，以及全部 Mach-O 的架构/签名/动态依赖审计。
- 不修改原有测试断言。测试临时文件只写工作区中性目录 .m6-test-tmp，避免 PersonalDigitalMemory 目录名干扰原有项目归属推断。

构建：`bash Scripts/build.sh`
验证：`bash Scripts/test.sh`

源码中未重复放置大型运行时资产。开发者须提供任务指定的资产，可使用 PDM_PYTHON_ARCHIVE 与 PDM_TOOLS_DIR。
便携 Python SHA-256：608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255。
预置 Restic SHA-256：9263cc41641f056b32a09ac133974bed8359d3310d2f42f9e9e46b19760d80bf。
预置 Rclone SHA-256：51a57a38e5f45fab1ab3e0b90f97674b3d66180719bc89018ace9b99d78761f5。
二进制经 ad-hoc 重签后哈希会变化。

## 已知边界

- 仅 Apple Silicon / macOS 26+，未做 Intel 包。预置 Rclone 的 LC_BUILD_VERSION minos=26.0（Restic=13.0，Python=11.0），因此 Info.plist 与安装文档将最低系统声明为 26.0；没有修改预置二进制来伪装低版本兼容。
- ad-hoc 签名，未做 Developer ID 公证；首次打开按 INSTALL.md 处理 Gatekeeper。
- 验证是当前 Mac 的隔离环境模拟，不等于独立全新 Mac 的 GUI 安装实测。
- 云归档验证仅使用虚构文件和 Rclone local，没有访问真实云仓库。
- MCP 默认安装位置为 /Applications；自定义位置需调整复制配置的 command。
- 没有写入 ~/Applications 或桌面解压应用；测试解包在当前工作区，测试退出即清理。
