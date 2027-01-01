# App and self-test supply their own entry points.
SWIFT_INPUTS=(
  -swift-version 5
  -target arm64-apple-macosx13.0
  -framework AppKit
  -framework Foundation
  -framework Security
  -framework IOKit
  -framework Network
  -framework WebKit
  -framework CoreServices
  -framework Quartz
  "$ROOT_DIR/Sources/Models.swift"
  "$ROOT_DIR/Sources/PDMDesign.swift"
  "$ROOT_DIR/Sources/Studio.swift"
  "$ROOT_DIR/Sources/PythonBridgeBackend.swift"
  "$ROOT_DIR/Sources/MarkdownPreviewView.swift"
  "$ROOT_DIR/Sources/SearchableModelPicker.swift"
  "$ROOT_DIR/Sources/SmartReviewView.swift"
  "$ROOT_DIR/Sources/FileHistoryView.swift"
  "$ROOT_DIR/Sources/ActivityMonitors.swift"
  "$ROOT_DIR/Sources/QuickNotePanel.swift"
  "$ROOT_DIR/Sources/ActivityTimelineView.swift"
  "$ROOT_DIR/Sources/CloudArchiveView.swift"
  "$ROOT_DIR/Sources/ImportSettingsView.swift"
  "$ROOT_DIR/Sources/ModelBudgetSettingsView.swift"
  "$ROOT_DIR/Sources/MCPSettingsView.swift"
  "$ROOT_DIR/Sources/SettingsWindowController.swift"
  "$ROOT_DIR/Sources/SearchWindowController.swift"
)
