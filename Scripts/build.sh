#!/usr/bin/env bash
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="个人数字记忆"
EXEC_NAME="PersonalDigitalMemory"
BUILD_DIR="/tmp/pdm-build-$$"
DIST_DIR="${PDM_DIST_DIR:-$ROOT_DIR/dist}"
APP_BUNDLE="$BUILD_DIR/${APP_NAME}.app"
CONTENTS_DIR="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"
BACKEND_RES_DIR="$RESOURCES_DIR/backend"

SEED="${PDM_RUNTIME_SEED_ZIP:-$ROOT_DIR/../个人数字记忆.app.zip}"
if [ ! -f "$SEED" ] && [ -f "/Users/dingjinyu/Desktop/毕设/成品/M6/个人数字记忆.app.zip" ]; then
  SEED="/Users/dingjinyu/Desktop/毕设/成品/M6/个人数字记忆.app.zip"
fi
if [ ! -f "$SEED" ]; then
  echo "请提供含 runtime/bin 的种子 ZIP（设置 PDM_RUNTIME_SEED_ZIP 或放置 ../个人数字记忆.app.zip）" >&2
  exit 1
fi
STAGE="$BUILD_DIR/dmg-stage"
cleanup() { rm -rf "$BUILD_DIR"; }
trap cleanup EXIT
echo "==> 清理旧构建产物与 Python 缓存..."
rm -rf "$APP_BUNDLE" "$ROOT_DIR/Backend/__pycache__"
mkdir -p "$MACOS_DIR" "$BACKEND_RES_DIR" "$DIST_DIR"

echo "==> 使用本机 swiftc 编译 arm64 原生 AppKit 应用（纯系统框架，无第三方依赖）..."
source "$ROOT_DIR/Scripts/swift-inputs.sh"
swiftc "${SWIFT_INPUTS[@]}" -O \
  "$ROOT_DIR/Sources/AppDelegate.swift" \
  "$ROOT_DIR/Sources/main.swift" \
  -o "$MACOS_DIR/$EXEC_NAME"

echo "==> 写入 Info.plist 并打包全部 20 个真实后端模块与 Chrome 扩展（无模拟桩、无 __pycache__）..."
cp "$ROOT_DIR/Resources/Info.plist" "$CONTENTS_DIR/Info.plist"
for pyfile in bridge.py offline.py build_demo.py collector.py source_plugins.py project_timeline.py smart_search.py model_budget.py smart_review.py mcp_server.py version_store.py version_diff.py cloud_archive.py cloud_proxy.py baidu_netdisk.py quark_netdisk.py tier_search.py bundled_tools.py activity_store.py workflow_timeline.py; do
  if [ ! -f "$ROOT_DIR/Backend/$pyfile" ]; then
    echo "错误：缺少必要后端文件 Backend/$pyfile" >&2
    exit 1
  fi
  cp "$ROOT_DIR/Backend/$pyfile" "$BACKEND_RES_DIR/$pyfile"
done
if [ -d "$ROOT_DIR/ChromeExtension" ]; then
  cp -R "$ROOT_DIR/ChromeExtension" "$RESOURCES_DIR/ChromeExtension"
fi
if [ -f "$ROOT_DIR/Resources/AppIcon.icns" ]; then
  cp "$ROOT_DIR/Resources/AppIcon.icns" "$RESOURCES_DIR/AppIcon.icns"
fi
if [ -f "$ROOT_DIR/Resources/Assets.car" ]; then
  cp "$ROOT_DIR/Resources/Assets.car" "$RESOURCES_DIR/Assets.car"
fi
chmod +x "$MACOS_DIR/$EXEC_NAME" "$BACKEND_RES_DIR/bridge.py" "$BACKEND_RES_DIR/mcp_server.py"

echo "==> 内置已校验 Python、Restic/Rclone 与 zstd（DSH 只读解压）..."
unzip -q "$SEED" '*/Contents/Resources/runtime/*' '*/Contents/Resources/bin/*' -d "$STAGE"
for part in runtime bin; do
  mv "$STAGE/$APP_NAME.app/Contents/Resources/$part" "$RESOURCES_DIR/"
done
if [ ! -x "$RESOURCES_DIR/bin/zstd" ] && [ -x "/opt/homebrew/bin/zstd" ]; then
  cp "/opt/homebrew/bin/zstd" "$RESOURCES_DIR/bin/zstd"
  chmod 755 "$RESOURCES_DIR/bin/zstd"
fi
rm -rf "$STAGE"
echo "==> 清理扩展属性并由内到外签名全部 Mach-O..."
xattr -cr "$APP_BUNDLE"
SIGN_ID="${PDM_CODESIGN_IDENTITY:-}"
SIGN_KC_ARGS=()
LOGIN_KC="/Users/dingjinyu/Library/Keychains/login.keychain-db"
if [ -z "$SIGN_ID" ]; then
  if security find-identity -v -p codesigning 2>/dev/null | grep -q "PersonalDigitalMemory Local Signer"; then
    SIGN_ID="PersonalDigitalMemory Local Signer"
  elif [ -f "$LOGIN_KC" ] && security find-identity -v -p codesigning "$LOGIN_KC" 2>/dev/null | grep -q "PersonalDigitalMemory Local Signer"; then
    SIGN_ID="PersonalDigitalMemory Local Signer"
    SIGN_KC_ARGS=(--keychain "$LOGIN_KC")
  else
    SIGN_ID="-"
  fi
fi
echo "    使用签名身份: $SIGN_ID"
while IFS= read -r -d '' binary; do
  if file -b "$binary" | grep -q 'Mach-O'; then
    codesign --force --sign "$SIGN_ID" "${SIGN_KC_ARGS[@]}" "$binary"
  fi
done < <(find "$CONTENTS_DIR" -type f -print0)
codesign --force --sign "$SIGN_ID" "${SIGN_KC_ARGS[@]}" "$APP_BUNDLE"
codesign --verify --deep --strict "$APP_BUNDLE"

echo "==> 打包 ZIP 与拖拽安装 DMG..."
ditto -c -k --sequesterRsrc --keepParent "$APP_BUNDLE" "$DIST_DIR/${APP_NAME}.app.zip"
mkdir -p "$STAGE"
mv "$APP_BUNDLE" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
cp "$ROOT_DIR/Docs/INSTALL.md" "$STAGE/安装说明.txt"
hdiutil create -volname "个人数字记忆" -srcfolder "$STAGE" -format UDZO -ov "$DIST_DIR/个人数字记忆-M8.3-arm64.dmg"
rm -rf "$STAGE"

echo "==> 打包完整 M8.3 源码压缩包（Swift 原生前端 + 20 个完整真实后端模块 + Chrome 扩展 + 全量测试 + 构建脚本）..."
(
  cd "$ROOT_DIR/.."
  zip -r -q "$DIST_DIR/PersonalDigitalMemory-M8.3-src.zip" \
    PersonalDigitalMemory/Sources \
    PersonalDigitalMemory/Backend \
    PersonalDigitalMemory/ChromeExtension \
    PersonalDigitalMemory/Tests \
    PersonalDigitalMemory/Scripts \
    PersonalDigitalMemory/Docs \
    PersonalDigitalMemory/Resources \
    PersonalDigitalMemory/README.md \
    -x '*/__pycache__/*' '*.pyc' '*/.DS_Store'
)

echo "==> 构建完成："
ls -lh "$DIST_DIR"
