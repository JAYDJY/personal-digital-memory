<p align="center">
  <img src="Docs/AppIcon.png" width="84" height="84" alt="个人数字记忆应用图标">
</p>
<h1 align="center">个人数字记忆 · Personal Digital Memory</h1>
<p align="center">在 Mac 上找回讨论过的方案、改过的文档和读过的网页，沿着时间线回看原文。</p>
<p align="center">
  <a href="https://github.com/JAYDJY/personal-digital-memory/releases/latest"><strong>下载最新版</strong></a>　·　
  <a href="#安装与上手">安装指南</a>　·　
  <a href="https://github.com/JAYDJY/personal-digital-memory/releases">更新记录</a>　·　
  <a href="https://github.com/JAYDJY/personal-digital-memory/issues">反馈问题</a>
</p>
<p align="center"><sub>macOS 26+　 ·　 Apple Silicon　 ·　 原生 Swift / AppKit 质感　 ·　 本地检索无需 API Key　 ·　 MIT</sub></p>

![个人数字记忆首页，展示智能复盘、快捷提问和虚构的星河观测计划记录](Docs/Media/home.png)

<p align="center"><sub>首页 · 演示数据</sub></p>

## 能帮你做什么

| 想做什么 | 打开哪里 | 可以看到什么 |
| --- | --- | --- |
| 找回一次讨论 | 记忆检索 | 跨来源搜索对话和文档，并排查看结果与原文 |
| 回顾一周进展 | 智能复盘 | 按时间整理记录，逐条查看总结引用的证据 |
| 找回改动前的稿子 | 文件历史 | 预览已监听目录的历史版本，对比差异或恢复文件 |
| 接上中断的工作 | 过程记忆 | 在时间线上串起网页、窗口、剪贴板和手记 |
| 给历史版本留份备份 | 云归档 | 加密归档到百度网盘、夸克网盘或 Google Drive，逐个回读校验 |

## 从一段对话找回旧稿

**“湖面起雾的话，原来约好在哪儿集合？”** 搜索「星河观测计划」，从讨论记录里找到“按第二版手册执行”。复盘引用的证据指向西侧山坡。打开文件历史，把第二版另存一份，就能带着备用方案出发，同时保留最新稿。

![操作演示，搜索项目名、查看对话、核对复盘证据、另存第二版观测手册](Docs/Media/walkthrough.gif)

<sub>约 19 秒 · 使用应用界面和虚构数据分步演示。检索与复盘结果为预设示例，文件恢复已用临时样本独立验证。</sub>

## 安装与上手

适用于 **Apple Silicon Mac，macOS 26 或更新版本**。安装包内置 Python、Restic 和 Rclone，无需安装 Homebrew 或 Xcode。

1. 从[最新发行版](https://github.com/JAYDJY/personal-digital-memory/releases/latest)的 **Assets** 下载 `.dmg` 和 `SHA256SUMS.txt`，放在同一个目录。
2. 在该目录打开终端，运行下面的命令。确认对应 DMG 显示 `OK`，校验失败请停止安装。

   ```bash
   shasum -a 256 -c SHA256SUMS.txt
   ```

3. 双击 DMG，把「个人数字记忆」拖入「应用程序」，推出镜像后从「应用程序」启动。升级前请备份数据并退出旧版。
4. 按 <kbd>⌘</kbd> + <kbd>,</kbd> 打开「设置 → 数据来源与授权」，先选一个项目。也可以只在「文件历史」里监听一个测试目录，修改并保存两版文档，试试「两版对比」。

> **首次打开**　应用尚未经过 Apple 公证。若 macOS 阻止启动，请确认下载来源可信，并查看「系统设置 → 隐私与安全性」中的提示。若提示文件损坏或存在恶意软件，请停止安装。

<details>
<summary><strong>用 AI 助手协助安装</strong> · 复制这段话给能操作本机终端的助手</summary>

> 请先阅读 https://github.com/JAYDJY/personal-digital-memory/blob/main/AGENT_SETUP.md ，检查我的 Mac 是否兼容，下载并校验最新版安装包。替换旧应用、改变安全设置或开启采集前先征得我的同意。账号、密钥和系统授权由我亲自处理。

</details>

## 可以接入哪些内容

| 来源 | 接入方式 |
| --- | --- |
| AI 对话 | 在「数据来源与授权」配置 Codex、Claude Code、Antigravity、DSH 等来源。ChatGPT、DeepSeek 等可通过导出文件导入 |
| 本地文档 | 监听选定目录中的 Word、Excel、PPT、WPS、PDF、Markdown 等文件。从启用监听后开始积累版本 |
| 微信资料 | 导入导出文件或监听接收文档目录，不读取加密聊天库 |
| 浏览器 | 同步 Chrome、Safari、Edge 浏览历史。需要保存网页正文时，可单独安装 Chrome 扩展 |
| 日常操作 | 按需记录窗口标题和剪贴板内容，或按 <kbd>⌘</kbd> + <kbd>N</kbd> 写快速手记 |

<details>
<summary><strong>安装 Chrome 网页剪藏扩展，检查系统权限</strong></summary>

打开 `chrome://extensions/`，开启「开发者模式」，点击「加载已解压的扩展程序」。如果应用装在「应用程序」，按 ⇧⌘G 输入以下路径并选择该目录。

```text
/Applications/个人数字记忆.app/Contents/Resources/ChromeExtension
```

先用公开网页测试手动剪藏，再决定是否开启自动剪藏。浏览历史读取可能需要「完全磁盘访问权限」，记录窗口标题可能需要「辅助功能」。在「设置 → 权限与关于」查看状态，只为需要的功能授权。

</details>

<details>
<summary><strong>选择本地或云端模型，配置 MCP 只读共享</strong></summary>

- 在「设置 → 模型与预算」选择本地 Ollama，或配置 DeepSeek、Gemini、OpenAI、Anthropic 等云端服务及预算。只用本地检索和文件历史可以跳过此步。
- 在「设置 → MCP 跨工具共享」开启只读共享，勾选允许访问的项目，复制 JSON 配置并合并到客户端的 `mcpServers`。先用一个测试项目确认可见范围。

</details>

<details>
<summary><strong>备份到网盘，验证能否取回</strong></summary>

在「云归档」选择并授权百度网盘、夸克网盘或 Google Drive，可同时选多个目标。在「设置 → 云归档策略」保留上传后自动回读校验，先取回一个测试版本并核对内容，再考虑释放本地副本。

</details>

<details>
<summary><strong>自定义首页、主题、原生质感与动态伴侣</strong></summary>

M9.1.1.1（v2.4.2）全面升级了原生 Swift / AppKit 界面：冷灰毛玻璃侧栏、纯白浮雕阅读纸面、轻量胶囊筛选栏与分组设置卡片，保持全站统一克制的 Apple 质感。

首页可直接选择「近 24 小时做了什么」「近 7 天复盘」或「本周文档变化」。切换到「记忆检索」后，快捷入口会显示最近项目。

点击首页伴侣或侧栏「外观与个性化」，可切换 7 种主题、自定义配色，或导入本机 Codex 动态宠物、Muse 头像和 GIF / APNG 动图。

</details>

## 哪些数据会离开 Mac？

本地检索和文件历史可以离线使用。默认数据目录为 `~/Library/Application Support/个人数字记忆/`。浏览器历史、窗口标题和剪贴板可能包含私密内容，请按需开启。

- **模型**　可使用本地 Ollama。调用云端模型时，问题和相关内容可能发给所选服务商。
- **归档**　云归档默认关闭。启用后，加密副本会上传至你选择的网盘。
- **共享**　通过 MCP 授权的客户端可以读取白名单项目的内容。只读权限仍允许客户端获取原文。

## 开发与评测

界面由 Swift、AppKit 和 SwiftUI 构建，Python 后端负责采集、索引、检索、复盘和文件版本管理。

<details>
<summary><strong>查看离线检索性能与本地测试命令</strong></summary>

M6 阶段在 Apple Silicon 上使用 10,000 条隔离测试记录，关闭模型后测得以下稳态检索延迟。数据仅反映该次实验，不包含模型生成时间。

| 中位数 P50 | P95 | P99 |
| --- | --- | --- |
| 1.21 ms | 35.57 ms | 44.75 ms |

在仓库根目录运行 Python 后端测试，无需先打包应用。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=Backend python3 -B -m unittest discover -s Backend -p "test_*.py" -v
```

打包 macOS 应用还需要包含运行时的应用 ZIP，详见[构建与测试](Docs/Development.md)。

</details>

[安装与卸载](Docs/INSTALL.md) · [使用指南](Docs/Guide.md) · [性能与盲测报告](Docs/M6_Eval/performance_and_blind_eval_report.md) · [归档验收与已知限制](Docs/M8.1-ACCEPTANCE.md) · [MIT 许可](LICENSE)
