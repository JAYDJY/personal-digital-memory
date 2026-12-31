import AppKit
import Foundation

public final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem?
    private var searchWindowController: SearchWindowController?
    private var config = BridgeConfig.loadInitial()

    public func applicationDidFinishLaunching(_ notification: Notification) {
        setupMainMenu()
        setupStatusBarItem()

        let controller = SearchWindowController(config: config)
        controller.onConfigChanged = { [weak self] newConfig in
            self?.config = newConfig
        }
        self.searchWindowController = controller

        // 首开即见中文搜索与时间线窗
        controller.showAndFocus()
    }

    public func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        searchWindowController?.showAndFocus()
        return true
    }

    private func setupStatusBarItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = item.button {
            if let image = NSImage(systemSymbolName: "doc.text.magnifyingglass", accessibilityDescription: "个人数字记忆") {
                image.isTemplate = true
                button.image = image
                button.title = " 记忆"
                button.imagePosition = .imageLeading
            } else {
                button.title = "记忆"
            }
            button.toolTip = "个人数字记忆（点击打开菜单）"
        }

        let menu = NSMenu()

        let openItem = NSMenuItem(title: "打开搜索与时间线窗口", action: #selector(handleOpenSearchWindow), keyEquivalent: "o")
        openItem.target = self
        menu.addItem(openItem)

        let historyItem = NSMenuItem(title: "文件历史与版本恢复...", action: #selector(handleOpenFileHistory), keyEquivalent: "h")
        historyItem.target = self
        menu.addItem(historyItem)

        let activityItem = NSMenuItem(title: "过程记忆（行为时间线）...", action: #selector(handleOpenActivityTimeline), keyEquivalent: "t")
        activityItem.target = self
        menu.addItem(activityItem)

        let quickNoteItem = NSMenuItem(title: "一键快速手记...", action: #selector(handleOpenQuickNote), keyEquivalent: "n")
        quickNoteItem.target = self
        menu.addItem(quickNoteItem)

        let importItem = NSMenuItem(title: "授权导入与隐私设置...", action: #selector(handleOpenImportSettings), keyEquivalent: "i")
        importItem.target = self
        menu.addItem(importItem)

        let modelItem = NSMenuItem(title: "模型与预算设置...", action: #selector(handleOpenModelBudgetSettings), keyEquivalent: "m")
        modelItem.target = self
        menu.addItem(modelItem)

        let mcpItem = NSMenuItem(title: "MCP 只读共享设置...", action: #selector(handleOpenMCPSettings), keyEquivalent: "")
        mcpItem.target = self
        menu.addItem(mcpItem)

        let cloudItem = NSMenuItem(title: "云归档与按需取回...", action: #selector(handleOpenCloudArchive), keyEquivalent: "k")
        cloudItem.target = self
        menu.addItem(cloudItem)

        menu.addItem(NSMenuItem.separator())

        let versionLabel = SearchWindowController.appVersionString
        let backendStatus = NSMenuItem(title: "版本：v\(versionLabel) · 本地 SQLite（默认纯本地离线）", action: nil, keyEquivalent: "")
        backendStatus.isEnabled = false
        menu.addItem(backendStatus)

        let revealItem = NSMenuItem(title: "在 Finder 中打开证据目录", action: #selector(handleRevealEvidenceDir), keyEquivalent: "")
        revealItem.target = self
        menu.addItem(revealItem)

        let bridgeItem = NSMenuItem(title: "路径配置...", action: #selector(handleOpenBridgeSettings), keyEquivalent: ",")
        bridgeItem.target = self
        menu.addItem(bridgeItem)

        let resetItem = NSMenuItem(title: "重建虚构演示库...", action: #selector(handleRebuildDemoStore), keyEquivalent: "")
        resetItem.target = self
        menu.addItem(resetItem)

        menu.addItem(NSMenuItem.separator())

        let quitItem = NSMenuItem(title: "退出 个人数字记忆", action: #selector(handleQuit), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        item.menu = menu
        self.statusItem = item
    }

    /// 配置基础应用与编辑菜单，确保 LSUIElement 模式下 Cmd+C/V/X/A/Z/Q 均可用
    private func setupMainMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        let appMenu = NSMenu(title: "个人数字记忆")
        appMenu.addItem(withTitle: "打开搜索与时间线窗口", action: #selector(handleOpenSearchWindow), keyEquivalent: "o")
        appMenu.addItem(withTitle: "智能复盘与问答...", action: #selector(handleOpenSmartReview), keyEquivalent: "r")
        appMenu.addItem(withTitle: "文件历史与版本恢复...", action: #selector(handleOpenFileHistory), keyEquivalent: "h")
        appMenu.addItem(withTitle: "过程记忆（行为时间线）...", action: #selector(handleOpenActivityTimeline), keyEquivalent: "t")
        appMenu.addItem(withTitle: "一键快速手记...", action: #selector(handleOpenQuickNote), keyEquivalent: "n")
        appMenu.addItem(withTitle: "授权导入与隐私设置...", action: #selector(handleOpenImportSettings), keyEquivalent: "i")
        appMenu.addItem(withTitle: "模型与预算设置...", action: #selector(handleOpenModelBudgetSettings), keyEquivalent: "m")
        appMenu.addItem(withTitle: "MCP 只读共享设置...", action: #selector(handleOpenMCPSettings), keyEquivalent: "")
        appMenu.addItem(withTitle: "云归档与按需取回...", action: #selector(handleOpenCloudArchive), keyEquivalent: "k")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "退出 个人数字记忆", action: #selector(handleQuit), keyEquivalent: "q")
        appMenuItem.submenu = appMenu
        mainMenu.addItem(appMenuItem)

        let editMenuItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu
        mainMenu.addItem(editMenuItem)

        NSApp.mainMenu = mainMenu
    }

    @objc private func handleOpenSearchWindow() {
        searchWindowController?.showAndFocus()
    }

    @objc private func handleOpenSmartReview() {
        searchWindowController?.openSmartReview()
    }

    @objc private func handleOpenFileHistory() {
        searchWindowController?.openFileHistory()
    }

    @objc private func handleOpenActivityTimeline() {
        searchWindowController?.openActivityTimeline()
    }

    @objc private func handleOpenQuickNote() {
        searchWindowController?.openQuickNotePanel()
    }

    public func applicationWillTerminate(_ notification: Notification) {
        searchWindowController?.shutdownBackgroundServices()
    }

    @objc private func handleOpenImportSettings() {
        searchWindowController?.openImportSettings()
    }

    @objc private func handleOpenModelBudgetSettings() {
        searchWindowController?.openModelBudgetSettings()
    }

    @objc private func handleOpenMCPSettings() {
        searchWindowController?.openMCPSettings()
    }

    @objc private func handleOpenCloudArchive() {
        searchWindowController?.openCloudArchive()
    }

    @objc private func handleRevealEvidenceDir() {
        searchWindowController?.revealEvidenceDirectory()
    }

    @objc private func handleOpenBridgeSettings() {
        searchWindowController?.openBridgeSettings()
    }

    @objc private func handleRebuildDemoStore() {
        searchWindowController?.confirmAndRebuildDemoDatabase()
    }

    @objc private func handleQuit() {
        NSApp.terminate(nil)
    }
}
