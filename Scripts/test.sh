#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TEST_BIN="/tmp/pdm-test-bin-$$"
VERIFY_DIR="/tmp/pdm-verify-$$"
APP_BUNDLE="$VERIFY_DIR/个人数字记忆.app"
test -f "$ROOT_DIR/dist/个人数字记忆.app.zip" || { echo "请先运行 Scripts/build.sh"; exit 1; }
mkdir -p "$VERIFY_DIR"
trap 'rm -rf "$VERIFY_DIR" "$TEST_BIN"' EXIT
ditto -x -k "$ROOT_DIR/dist/个人数字记忆.app.zip" "$VERIFY_DIR"
export PYTHONDONTWRITEBYTECODE=1
# 保留显式禁用 Restic 的降级用例，仅第 6 步强制内置工具。
unset PDM_FORCE_BUNDLED PDM_RESTIC_BIN PDM_RCLONE_BIN
for suite in test_m6_performance test_m6_audit; do test -s "$ROOT_DIR/Backend/$suite.py"; done
mkdir -p "/tmp/m6_verify_tmp"
export TMPDIR="/tmp/m6_verify_tmp"
PYTHON="$APP_BUNDLE/Contents/Resources/runtime/python/bin/python3"
export PDM_BUNDLED_BIN_DIR="$APP_BUNDLE/Contents/Resources/bin"
mkdir -p "$ROOT_DIR/build"

echo "==> 1. 运行后端全量 Python 单元测试（M1–M5 基线 76 + M6 性能 5 + 审计 5）..."
"$PYTHON" -B -m unittest discover -s "$ROOT_DIR/Backend" -p "test_*.py" -v

echo "==> 2. 编译 Swift 端到端桥接与 UI 自测程序（arm64）..."
swiftc \
  -swift-version 5 \
  -target arm64-apple-macosx13.0 \
  -framework AppKit \
  -framework Foundation \
  -framework Security \
  -framework IOKit \
  -framework Network \
  -framework WebKit \
  -framework CoreServices \
  "$ROOT_DIR/Sources/Models.swift" \
  "$ROOT_DIR/Sources/PythonBridgeBackend.swift" \
  "$ROOT_DIR/Sources/MarkdownPreviewView.swift" \
  "$ROOT_DIR/Sources/SearchableModelPicker.swift" \
  "$ROOT_DIR/Sources/SmartReviewView.swift" \
  "$ROOT_DIR/Sources/FileHistoryView.swift" \
  "$ROOT_DIR/Sources/CloudArchiveView.swift" \
  "$ROOT_DIR/Sources/ImportSettingsView.swift" \
  "$ROOT_DIR/Sources/ModelBudgetSettingsView.swift" \
  "$ROOT_DIR/Sources/MCPSettingsView.swift" \
  "$ROOT_DIR/Sources/SearchWindowController.swift" \
  "$ROOT_DIR/Tests/SelfTestMain.swift" \
  -o "$TEST_BIN"

BRIDGE_PATH="$ROOT_DIR/Backend/bridge.py"
if [ -f "$APP_BUNDLE/Contents/Resources/backend/bridge.py" ]; then
  BRIDGE_PATH="$APP_BUNDLE/Contents/Resources/backend/bridge.py"
  echo "==> 3. 检测到已打包应用，直接验证 .app 内嵌真实 bridge.py：$BRIDGE_PATH"
else
  echo "==> 3. 验证源码目录 bridge.py：$BRIDGE_PATH"
fi

"$TEST_BIN" "$BRIDGE_PATH"

echo "==> 4. 检查已打包的 .app 结构、arm64 架构、签名、15 个真实后端模块完整性与缓存清洁度..."
if [ -d "$APP_BUNDLE" ]; then
  codesign --verify --deep --strict "$APP_BUNDLE"
  ARCH_INFO="$(file "$APP_BUNDLE/Contents/MacOS/PersonalDigitalMemory")"
  echo "$ARCH_INFO"
  echo "$ARCH_INFO" | grep -q "arm64"
  for pyfile in bridge.py offline.py build_demo.py collector.py source_plugins.py project_timeline.py smart_search.py model_budget.py smart_review.py mcp_server.py version_store.py version_diff.py cloud_archive.py cloud_proxy.py tier_search.py bundled_tools.py; do
    test -f "$APP_BUNDLE/Contents/Resources/backend/$pyfile"
  done
  test ! -f "$APP_BUNDLE/Contents/Resources/backend/m2_store.py"
  test ! -d "$APP_BUNDLE/Contents/Resources/backend/__pycache__"
  echo "==> 5. 端到端校验 .app 内嵌真实 mcp_server.py 启动参数兼容性..."
  "$PYTHON" -B "$APP_BUNDLE/Contents/Resources/backend/mcp_server.py" --help >/dev/null
  echo "APP BUNDLE CHECK PASSED"
else
  echo "提示：尚未运行 Scripts/build.sh，跳过 .app 校验"
fi


echo "==> 6. 剥离 PATH 并强制验证内置 Python / Restic / Rclone..."
env -i HOME="$ROOT_DIR/build/test-home" TMPDIR="$TMPDIR" PATH=/usr/bin:/bin \
  PYTHONDONTWRITEBYTECODE=1 PDM_FORCE_BUNDLED=1 \
  "$PYTHON" -B "$ROOT_DIR/Scripts/test_bundled.py" "$APP_BUNDLE"
"$PYTHON" -B "$ROOT_DIR/Scripts/audit_bundle.py" "$APP_BUNDLE"
codesign --verify --deep --strict "$APP_BUNDLE"
test ! -d "$ROOT_DIR/build/个人数字记忆.app"
echo "M6 SELF-CONTAINED CHECK PASSED"
