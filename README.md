<p align="center">
  <img src="Docs/AppIcon.png" width="100" height="100" alt="个人数字记忆应用图标">
</p>
<h1 align="center">个人数字记忆 · Personal Digital Memory</h1>
<p align="center">在 Mac 上找回讨论过的方案、改过的文档和读过的网页，沿着时间线回看原文。</p>
<p align="center">
  <a href="https://github.com/JAYDJY/personal-digital-memory/releases/latest"><strong>下载最新版</strong></a>　·　
  <a href="Docs/INSTALL.md">安装指南</a>　·　
  <a href="https://github.com/JAYDJY/personal-digital-memory/releases">更新记录</a>　·　
  <a href="https://github.com/JAYDJY/personal-digital-memory/issues">反馈问题</a>
</p>
<p align="center"><sub>macOS 26+　 ·　 Apple Silicon　 ·　 本地检索无需 API Key　 ·　 MIT</sub></p>

## 从一个问题开始

**“上周为什么改了检索方案？”** 在首页选择「记忆检索」，搜项目名或关键词，打开命中的 AI 对话核对原话。想看前后经过，切到「智能复盘」选近 7 天，再到「文件历史」对比修改前后的文档。

| 想做什么 | 打开哪里 | 可以看到什么 |
| --- | --- | --- |
| 找回一次讨论 | 记忆检索 | 跨来源搜索对话和文档，并排查看结果与原文 |
| 回顾一周进展 | 智能复盘 | 按时间整理记录，逐条查看总结引用的证据 |
| 找回改动前的稿子 | 文件历史 | 预览已监听目录的历史版本，对比差异或恢复文件 |
| 接上中断的工作 | 过程记忆 | 在时间线上串起网页、窗口、剪贴板和手记 |
| 给历史版本留份备份 | 云归档 | 加密归档到百度网盘、夸克网盘或 Google Drive，逐个回读校验 |

## 第一次使用

1. **安装。** 在[最新版附件](https://github.com/JAYDJY/personal-digital-memory/releases/latest)下载 `.dmg` 和 `SHA256SUMS.txt`，按[安装指南](Docs/INSTALL.md)校验后拖入「应用程序」。安装包已包含运行环境，尚未经过 Apple 公证。
2. **选一个来源。** 按 <kbd>⌘</kbd> + <kbd>,</kbd> 打开「设置 → 数据来源与授权」，从一个熟悉的项目开始。也可以在「文件历史」里只监听一个测试目录。
3. **核对一次结果。** 搜一段你记得的原话，打开原文确认上下文。要记录此刻的想法，按 <kbd>⌘</kbd> + <kbd>N</kbd> 写一条快速手记。

## 哪些数据会离开 Mac？

本地检索和文件历史可以离线使用。默认数据目录为 `~/Library/Application Support/个人数字记忆/`。浏览器历史、窗口标题和剪贴板可能包含私密内容，请按需开启。

- **模型**　可使用本地 Ollama。调用云端模型时，问题和相关内容可能发给所选服务商。
- **归档**　云归档默认关闭。启用后，加密副本会上传至你选择的网盘。
- **共享**　通过 MCP 授权的客户端可以读取白名单项目的内容。只读权限仍允许客户端获取原文。

## 继续了解

- **使用指南**　[数据来源、浏览器扩展与 MCP](Docs/Guide.md) · [首页与外观](Docs/M8.4.md) · [AI 助手安装说明](AGENT_SETUP.md)
- **开发与评测**　[构建与测试](Docs/Development.md) · [性能与盲测报告](Docs/M6_Eval/performance_and_blind_eval_report.md) · [归档验收与已知限制](Docs/M8.1-ACCEPTANCE.md)
- **项目**　[早期开发记录](https://github.com/JAYDJY/personal-digital-memory/blob/b65cd0a034bf8c06f171a9da034fab4ea73255dc/README.md) · [MIT 许可](LICENSE)
