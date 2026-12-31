# AI Agent 一键安装与配置指南（AGENT_SETUP.md）

## M8.4 安装与升级说明

GitHub 版本 v0.8.4，应用内显示 2.2.0（Build 10），适用于 macOS 26 或更高版本的 Apple Silicon Mac。下载 `PersonalDigitalMemory-M8.4-arm64.dmg` 和 `SHA256SUMS.txt`，在同一目录执行 `shasum -a 256 -c SHA256SUMS.txt`。升级前备份本地库和版本仓，退出旧应用后在原位置替换，不要同时运行磁盘镜像内的副本。

主窗口升级为苹果风首页与带 Hover 高亮的侧栏，⌘O 打开检索，⌘, 秒开独立设置窗。首页支持带图标的「智能复盘 / 记忆检索」模式与快捷胶囊联动；七个设置分区包含「外观与个性化」，支持 7 种主题、自定义配色，以及一键导入本机 Codex 动态宠物（`~/.codex/pets/`）或 Muse 头像/动图并在干活时联动动效。[M8.4 改版说明](Docs/M8.4.md)。保留 M8.3.1 的压缩会话导入、预算保护及云归档策略。

> **本文档专门写给具备本机终端/工具能力的 AI Agent（Claude Code、Cursor、Antigravity、OpenClaw、Windsurf 等）阅读并执行。**  
> 当用户把本仓库或本文档交给你，要求「帮我安装配置好个人数字记忆」时，请严格按照下面的分阶段协议执行：  
> **能自动完成的全部自动完成并验证；凡涉及用户个人 API Key、网盘账号、或 macOS 系统隐私弹窗的环节，严禁伪造或跳过，应在最后集中列出清晰的待办清单引导用户填写/点击。**

---

## 0. 执行红线（Agent 必读）

1. **禁止要求用户安装 Python / Homebrew / Xcode**：Release 中的 `.dmg` 已自包含 Python `3.12.16`、Restic `0.20.0` 与 Rclone `1.76.1`，下载安装即可运行。
2. **严禁伪造或写入任何 API Key / Token / 密码**：云端模型 Key 与云盘账号必须留给用户在应用界面自行填写。
3. **严禁修改或关闭 macOS SIP / Gatekeeper 全局安全开关**（禁止执行 `spctl --master-disable`）：仅对 `/Applications/个人数字记忆.app` 单独清理下载隔离属性 `xattr -cr`。
4. **先清旧进程再覆盖安装**：若用户本机已安装旧版，覆盖前必须先退出旧应用并清理 `serve_web_clipper` 残留子进程，避免占用 `127.0.0.1:18766` 端口。
5. **每一步均需校验结果**：不要假设命令成功，确认 `.app` 签名完整、进程拉起、本地服务端口在线后再向用户汇报。

---

## Phase 1：系统环境预检

执行以下命令检查本机架构与系统环境：

```bash
uname -m && sw_vers
```

- **必须满足**：`uname -m` 输出 `arm64`（Apple Silicon Mac）。若为 `x86_64`（Intel Mac），请立即告知用户当前预编译 DMG 仅支持 Apple Silicon，并停止安装。
- 检查是否已有旧版正在运行：
  ```bash
  pgrep -fl "个人数字记忆|serve_web_clipper" || true
  ```

---

## Phase 2：自动下载最新 Release 并安装到 `/Applications`

优先通过 GitHub API 获取最新 Release 中的 `arm64.dmg` 下载链接（不依赖用户是否登录 `gh` CLI，纯 `curl` + `python3` 即可工作）：

```bash
set -euo pipefail

TMP_DIR="$(mktemp -d /tmp/pdm_install.XXXXXX)"
REPO="JAYDJY/personal-digital-memory"

# 1. 解析最新 Release 的 .dmg 下载地址
DMG_URL="$(curl -fsSL "https://api.github.com/repos/${REPO}/releases/latest" \
  | python3 -c 'import sys, json; assets = json.load(sys.stdin).get("assets", []); print(next((a["browser_download_url"] for a in assets if a["name"].endswith(".dmg")), ""))')"

if [ -z "$DMG_URL" ]; then
  echo "ERROR: 未找到最新 Release 的 DMG 资产，请检查网络或仓库 Releases 页面。" >&2
  exit 1
fi

DMG_PATH="${TMP_DIR}/${DMG_URL##*/}"
echo "正在下载: ${DMG_URL}"
curl -fL --progress-bar -o "${DMG_PATH}" "${DMG_URL}"

curl -fsSL "${DMG_URL%/*}/SHA256SUMS.txt" -o "${TMP_DIR}/SHA256SUMS.txt"
(cd "$TMP_DIR" && shasum -a 256 -c SHA256SUMS.txt)

# 2. 若存在旧版本，先优雅退出并清理残留后台剪藏服务
osascript -e 'tell application "个人数字记忆" to quit' 2>/dev/null || true
sleep 1
pkill -f "[s]erve_web_clipper" 2>/dev/null || true

# 3. 挂载 DMG 并拷贝 .app 到 /Applications
MOUNT_DIR="${TMP_DIR}/mnt"
mkdir -p "${MOUNT_DIR}"
hdiutil attach "${DMG_PATH}" -nobrowse -readonly -mountpoint "${MOUNT_DIR}"

APP_SRC="$(find "${MOUNT_DIR}" -maxdepth 2 -name "*.app" -print -quit)"
if [ -z "$APP_SRC" ]; then
  hdiutil detach "${MOUNT_DIR}" -force || true
  echo "ERROR: DMG 内未找到 .app 文件" >&2
  exit 1
fi

rm -rf "/Applications/个人数字记忆.app"
ditto "${APP_SRC}" "/Applications/个人数字记忆.app"
hdiutil detach "${MOUNT_DIR}" -force

# 4. 清理下载隔离属性并校验签名完整性
xattr -cr "/Applications/个人数字记忆.app"
codesign --verify --deep --strict "/Applications/个人数字记忆.app"

# 5. 清理临时下载文件
rm -rf "${TMP_DIR}"
echo "INSTALL_OK: /Applications/个人数字记忆.app"
```

---

## Phase 3：首次启动与健康自检

启动应用并验证主进程和本地网页剪藏端口（`127.0.0.1:18766`）已就绪：

```bash
open "/Applications/个人数字记忆.app"
sleep 3
pgrep -fl "个人数字记忆"
curl -fsS "http://127.0.0.1:18766/health" 2>/dev/null || echo "NOTE: 剪藏端口将在打开过程记忆功能后启动"
```

---

## Phase 4：自动就绪 Chrome 正文剪藏扩展目录

将内置的 Chrome Manifest V3 扩展复制到一个稳定路径（避免以后升级 `.app` 导致扩展路径失效）：

```bash
EXT_SRC="/Applications/个人数字记忆.app/Contents/Resources/ChromeExtension"
EXT_DST="$HOME/Library/Application Support/个人数字记忆/ChromeExtension"

if [ -d "$EXT_SRC" ]; then
  mkdir -p "$(dirname "$EXT_DST")"
  rm -rf "$EXT_DST"
  ditto "$EXT_SRC" "$EXT_DST"
  echo "CHROME_EXT_READY: $EXT_DST"
fi
```

若用户本机装有 Google Chrome，可以顺手帮用户打开扩展管理页（不要强行杀 Chrome 进程）：
```bash
open -a "Google Chrome" "chrome://extensions/" 2>/dev/null || true
```

---

## Phase 5：可选 —— 为用户生成 MCP 接入配置（先征求用户确认）

如果用户希望让当前 AI 助手（Claude Desktop / Cursor / Antigravity / Claude Code）直接只读查询「个人数字记忆」中的知识，**先询问用户要接入哪个客户端**，确认后将以下标准配置（把 `<USER>` 替换为本机实际 `$USER`）写入对应客户端的 MCP 配置文件：

```json
{
  "mcpServers": {
    "personal-digital-memory": {
      "command": "/Applications/个人数字记忆.app/Contents/Resources/runtime/python/bin/python3",
      "args": [
        "-B",
        "/Applications/个人数字记忆.app/Contents/Resources/backend/mcp_server.py",
        "--db",
        "/Users/<USER>/Library/Application Support/个人数字记忆/demo.db",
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

> 提醒用户：写入 MCP 配置后，还需在应用内 **「MCP 共享」** 标签页打开总开关并勾选允许共享的项目白名单，外部 AI 才能读到数据。

---

## Phase 6：向用户汇报并列出「需要您亲自填/点」的清单

完成上述自动化步骤后，请用简洁的中文向用户汇报安装已完成，并把下面几项**需要用户自己填写或授权的配置**清晰列出来（用户按需挑选，不需要的全都可以跳过）：

1. **大模型 API Key（可选，仅「智能复盘」和云端语义兜底需要）**
   - 在应用内切换到 **「模型预算」** 标签页，选择你常用的供应商（DeepSeek / Gemini / OpenAI / Anthropic）填入自己的 API Key，或选择本机免费的 **Ollama**。
2. **加载 Chrome 网页剪藏扩展（可选，推荐）**
   - 在已打开的 `chrome://extensions/` 页面开启右上角 **「开发者模式」** → 点击 **「加载已解压的扩展程序」** → 选择目录：
     `~/Library/Application Support/个人数字记忆/ChromeExtension`
3. **勾选要自动守护的文件夹（可选，推荐）**
   - 在应用内切换到 **「文件历史」** 标签页，勾选 **桌面** / **文稿** 即可开启后台无感版本保护。
4. **授予 macOS 系统隐私权限（可选，仅开启浏览器同步 / 窗口标题记录时需要）**
   - **完全磁盘访问权限**（用于只读同步 Chrome/Safari/Edge 历史）：可在终端运行 `open "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"` 直达设置页，点 `+` 添加 `/Applications/个人数字记忆.app`。
   - **辅助功能权限**（用于记录窗口具体文档名与网页标题）：可在终端运行 `open "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"` 直达设置页，点 `+` 添加 `/Applications/个人数字记忆.app`。
5. **多云加密归档（可选，默认关闭）**
   - 原生支持 **夸克网盘（国内直连）**、**百度网盘（开放平台国内直连）** 与 **Google Drive**，且支持任意勾选三云同时上传实现 3-2-1 异地多活冗余与 SVIP 智能择优取回；在 **「云归档」** 标签页按引导完成授权并勾选上传白名单目录即可（凭据仅存本机 `0600` 独立安全文件，绝不入库）。
6. **微信轻量协同（可选，隐私合规只读模式）**
   - 在 **「文件历史」** 标签页可一键勾选 **微信接收文档**（仅追踪 13 种办公文档白名单，绝不触碰微信加密数据库）；在 **「授权导入」** 标签页可开启 **微信导出记录（只读）**，支持 `pdf/docx/doc/xlsx/pptx/rtf/md/txt/json/csv/html` 全格式脱敏导入。

---

## 常见问题（Agent 排障参考）

- **问题 1：双击提示「已损坏」或「无法验证开发者」**  
  原因：应用采用本地证书签名，未经 Apple 公证，浏览器下载带 quarantine 标记。
  解决：重新执行 `xattr -cr "/Applications/个人数字记忆.app"`。
- **问题 2：Chrome 扩展提示连接不到本地服务**  
  原因：应用未启动或残留旧进程。  
  解决：确认 `/Applications/个人数字记忆.app` 正在运行，切到「过程记忆」页查看顶部状态栏的 `127.0.0.1:18766` 端口状态。
- **问题 3：如何彻底卸载**  
  退出应用 → 删除 `/Applications/个人数字记忆.app`；本地数据库与历史记录默认位于 `~/Library/Application Support/个人数字记忆/`，确认不再需要时可一并删除。
