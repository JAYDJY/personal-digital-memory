# 个人数字记忆（Personal Digital Memory）

> **本地优先、隐私可控、极低占用的 macOS 个人数字记忆系统**  
> 跨 AI 对话记忆 · 全自动文档版本监听与原版预览 · 浏览器/剪贴板/窗口行为过程记忆 · 证据优先智能复盘 · MCP 只读共享 · 多云加密归档

![macOS](https://img.shields.io/badge/macOS-Apple%20Silicon%20(arm64)-000000?logo=apple)
![Version](https://img.shields.io/badge/Release-v0.7.3%20(M7--3)-2563EB)
![Stack](https://img.shields.io/badge/Stack-Swift%20AppKit%20%2B%20Python%203.12-0EA5E9)
![License](https://img.shields.io/badge/License-MIT-10B981)

---

## 🤖 懒人福利：交给你的 AI 助手一键安装配置

如果你正在使用 **Claude Code / Cursor / Antigravity / OpenClaw** 等具备终端能力的 AI Agent，**不需要自己折腾命令**，直接把下面这句话发给你的 AI 助手即可全自动下载、安装、清隔离、配扩展，并在需要你填 API Key 或点系统权限时提醒你：

> 请阅读这个仓库的 `AGENT_SETUP.md`（`https://raw.githubusercontent.com/JAYDJY/personal-digital-memory/main/AGENT_SETUP.md`），按里面的步骤帮我在本机 macOS 一键下载安装并配置好「个人数字记忆」应用，需要我填 Key 或点权限的时候直接告诉我。

详细自动化协议见 👉 **[AGENT_SETUP.md](./AGENT_SETUP.md)**。

---

## ✨ 核心功能一览（v0.7.3）

应用采用 **macOS 原生 AppKit（Swift）+ 自包含 Python 3.12 引擎**，内置 Restic `0.20.0` 与 Rclone `1.76.1`，**无需安装 Python、Homebrew 或 Xcode，下载 DMG 拖进「应用程序」即可运行**。

| 模块标签页 | 核心能力 |
|---|---|
| **1. 检索时间线** | 毫秒级本地混合检索（词法 + 拼音 + 模糊匹配），按时间线回溯项目演变；平时纯本地秒搜、零云端费用，未命中时可选本地 Ollama 或云端兜底。 |
| **2. 智能复盘** | **证据先行 → AI 复盘**。支持自定义时间范围与项目，内置多供应商现代模型选择器（DeepSeek / Gemini / OpenAI / Anthropic / 本地 Ollama，支持二级推理档位侧拉选择）、SSE 实时思考流式进度、GitHub 风格渲染预览与 Markdown 源码切换。 |
| **3. 文件历史** | 一键勾选监听桌面 / 文稿等目录（macOS 原生 `FSEvents` 递归监听），默认聚焦 13 种常用文档（含 Word/Excel/PPT/WPS/PDF/MD/TXT/CSV）；后台能效核批量快照压缩，零打扰前台；内置 macOS 原生 **QuickLook 原版排版预览**、纯文本对比与一键安全恢复。 |
| **4. 过程记忆** | 全行为过程串联：只读增量同步 Chrome/Safari/Edge 浏览历史 + 自研 **Chrome Manifest V3 正文剪藏扩展**（自动 5 秒倒计时剪藏 + 知乎/信息流展开与评论精准聚焦）+ 原生剪贴板智能记忆（自动拦截敏感密钥）+ **白名单/黑名单双模式** App 窗口停留记录 + `⌘N` 一键快速手记，按 30 分钟窗口自动聚合成「做事过程工作流」。 |
| **5. 授权导入** | 显式授权导入跨 AI 对话记录（ChatGPT / Claude / DeepSeek / 本地 Markdown 等），严格遵守“不越权、不静默扫盘”。 |
| **6. 模型预算** | 统一管理本地 Ollama 与主流云端大模型配置、API Key、月度预算上限与实时消耗统计（云端默认关闭，绝不偷偷联网扣费）。 |
| **7. MCP 共享** | 内置标准 `stdio` 只读 MCP Server，按逻辑项目白名单细粒度授权给 Claude Desktop / Cursor / Antigravity / Claude Code 等外部 AI 工具，撤权秒级生效。 |
| **8. 云归档** | 可选冷热分层加密归档（Restic + Rclone），严格实行「先云端 SHA-256 校验，再安全释放本地热副本」，支持电量/断网自动续传队列与冷数据离线检索。 |

---

## 🚀 普通 Mac 用户 3 分钟上手教程

### 第一步：下载并安装
1. **系统要求**：Apple Silicon（M1 / M2 / M3 / M4 / M5，arm64）Mac，macOS 15 / 26 及以上。
2. 前往本仓库右侧 **[Releases 页面](https://github.com/JAYDJY/personal-digital-memory/releases/latest)**，下载最新的 **`个人数字记忆-M7-3-arm64.dmg`**。
3. 双击打开 DMG，把 **`个人数字记忆.app`** 拖入右侧的 **`Applications`（应用程序）** 文件夹。
4. 推出磁盘镜像。

### 第二步：首次打开（绕过未公证提示）
本应用为开源项目，当前采用本机 ad-hoc 签名（未向 Apple 购买付费公证证书），首次打开若遇到 macOS 提示“无法验证开发者 / 已损坏”属于正常现象，**二选一**即可放行：

- **方式 A（推荐，一行终端命令 2 秒搞定）**：打开「终端」，执行：
  ```bash
  xattr -cr /Applications/个人数字记忆.app
  open /Applications/个人数字记忆.app
  ```
- **方式 B（纯图形界面）**：双击应用触发提示后，打开 **系统设置 → 隐私与安全性**，滑到底部找到「个人数字记忆」，点击 **「仍要打开」** 并输入密码确认。

启动后，屏幕顶部菜单栏会出现「个人数字记忆」图标，点击即可打开主窗口。

### 第三步：推荐开启的 4 项进阶能力（全部按需开启，不强制）

1. **配置大模型（用于「智能复盘」与语义兜底）**
   - 切到 **「模型预算」** 标签页，可选择本机免费的 **Ollama**，或填入自己的 DeepSeek / Gemini / OpenAI / Anthropic API Key。
   - 仅使用本地检索、文件历史与过程记忆时，**完全不需要 API Key**。

2. **开启「文件历史」自动保护**
   - 切到 **「文件历史」** 标签页，直接勾选 **桌面** / **文稿**（或添加自定义目录），系统会在后台能效核静默建档，改坏文件随时原版预览对比并一键恢复。

3. **安装 Chrome 网页正文剪藏扩展（推荐）**
   - 切到 **「过程记忆」** 标签页，点击 **「Chrome 插件指引」**，或直接打开 Chrome 访问 `chrome://extensions/`：
   - 开启右上角 **「开发者模式」** → 点击 **「加载已解压的扩展程序」** → 选择应用包内的扩展目录（或本仓库的 `ChromeExtension/` 文件夹）：
     ```text
     /Applications/个人数字记忆.app/Contents/Resources/ChromeExtension
     ```
   - 安装后浏览网页右下角会出现 `5→4→3→2→1→✓` 自动剪藏徽章，点击图标也可随时切换自动/手动模式。

4. **按需授予 macOS 隐私权限（用于浏览器历史与窗口标题）**
   - **完全磁盘访问权限**（用于只读同步 Chrome / Safari / Edge 历史）：打开 **系统设置 → 隐私与安全性 → 完全磁盘访问权限**，点 `+` 添加 `/Applications/个人数字记忆.app` 并开启开关。
   - **辅助功能权限**（用于记录窗口内具体文档名 / 网页标题）：打开 **系统设置 → 隐私与安全性 → 辅助功能**，点 `+` 添加 `/Applications/个人数字记忆.app` 并开启开关。

---

## 🔌 MCP 跨工具只读接入（给外部 AI 喂记忆）

1. 打开 `个人数字记忆.app` → 切换到 **「MCP 共享」** 标签页。
2. 开启只读 MCP 总开关，勾选允许共享的项目白名单。
3. 点击 **「一键复制 JSON 配置」**，粘贴到 Claude Desktop / Cursor / Antigravity / Claude Code 的 MCP 配置文件中即可：

```json
{
  "mcpServers": {
    "personal-digital-memory": {
      "command": "/Applications/个人数字记忆.app/Contents/Resources/runtime/python/bin/python3",
      "args": [
        "-B",
        "/Applications/个人数字记忆.app/Contents/Resources/backend/mcp_server.py",
        "--db",
        "/Users/<你的用户名>/Library/Application Support/个人数字记忆/demo.db",
        "--read-only"
      ],
      "env": {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "PDM_MCP_READ_ONLY": "1"
      }
    }
  }
}
```

---

## 📊 实测性能与资源表现（Apple Silicon）

| 测试项 | 实测指标 |
|---|---|
| 万条本地检索延迟 | P50 `1.21 ms`，P95 `35.57 ms`，P99 `44.75 ms` |
| 200 份真实文档批量建档（224 MB） | `4.44 s`（能效核低打扰模式，压缩至原体积 `70.9%`，单文件恢复 `0.74 s`） |
| 浏览器历史增量同步（500 条 / 空增量） | `26–42 ms` / `1.2 ms` |
| 千条混合行为事件聚类工作流 | `10.5 ms` |
| 空闲态资源占用 | 平均 CPU `0.0%`，常驻内存约 `220–300 MB`，离线费用 `¥0` |

---

## 📂 项目目录结构

```text
personal-digital-memory/
├── AGENT_SETUP.md       # 给 AI Agent 读的一键自动安装配置协议
├── README.md            # 本使用与开发文档
├── Sources/             # macOS 原生 AppKit 前端（Swift）
├── Backend/             # Python 3.12 引擎（检索、复盘、文档监听、过程记忆、MCP、云归档及全量单测）
├── ChromeExtension/     # Chrome Manifest V3 网页正文剪藏与信息流聚焦扩展
├── Resources/           # 应用图标与静态资源
├── Scripts/             # 一键构建（build.sh）、全量测试（test.sh）与产物审计脚本
├── Tests/               # Swift 桥接与 UI 自测入口
└── Docs/                # 安装说明、基准评测与论文实验资料
```

---

## 🛠️ 开发者从源码构建与测试

需要 macOS（Apple Silicon）及 Xcode Command Line Tools（`swiftc`、`codesign`、`hdiutil`）。

```bash
git clone https://github.com/JAYDJY/personal-digital-memory.git
cd personal-digital-memory

# 运行 Python 后端单元测试（无需打包即可直接跑）
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=Backend python3 -B -m unittest discover -s Backend -p "test_*.py" -v

# 如需完整打包自包含 .app 与 .dmg（需准备便携 Python 与 arm64 restic/rclone 资产，见 Docs/INSTALL.md）
bash Scripts/build.sh
bash Scripts/test.sh
```

---

## 🔒 隐私与安全设计原则

- **数据 100% 留在本机**：默认数据目录为 `~/Library/Application Support/个人数字记忆/`，绝不回传任何遥测或用户数据。
- **敏感内容自动拦截**：剪贴板与网页剪藏内置金融/银行/支付域名拦截与 `sk-` / `ghp_` / API Key 等凭据正则拦截，拒绝落盘。
- **采集与云上传严格隔离**：云归档默认关闭；所有网络请求均需用户显式开启并自主配置目标账号。

---

## 🗺️ 路线图

- [x] **M1 – M6**：原生 Mac 应用、本地混合检索、预算控制、文档历史版本、MCP 只读共享、Google Drive 云归档
- [x] **M7-1**：独立「智能复盘」工作台 + 多供应商现代模型选择器 + SSE 流式思考
- [x] **M7-2**：`FSEvents` 全自动文档监听 + 能效核 35× 批量快照 + 原生 QuickLook 原版预览
- [x] **M7-3**：电脑全行为过程记忆（浏览器同步 + Chrome 剪藏扩展 + 剪贴板 + 双模式窗口监听 + 工作流串联）
- [ ] **M7-4**：国内网盘首站（百度网盘真实加密归档与真机实测）
- [ ] **M8**：夸克网盘与微信轻量协同接入

---

## 📄 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
