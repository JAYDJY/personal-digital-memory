import SwiftUI
import AppKit
import Darwin
import Foundation

public final class SearchWindowController: NSWindowController, NSTextFieldDelegate, NSWindowDelegate {
    public static var appVersionString: String {
        if let v = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String,
           !v.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return v.trimmingCharacters(in: .whitespacesAndNewlines) + " · " + (Bundle.main.infoDictionary?["PDMMilestone"] as? String ?? "")
        }
        return "2.4.1 · M9.1"
    }

    private var config: BridgeConfig
    private var lastQuery: String = ""
    private var lastAskResponse: BridgeResponse?
    private var currentSelectedId: String?
    private var isConfigPanelVisible = false
    private var selectedProject: String = "全部项目"
    private var availableProjects: [String] = []
    private var timelineOrder: String = "desc"
    private var dataVersion: Int = 0
    private var pendingSearch: PythonBridgeBackend?
    private var searchRequestSeq: Int = 0
    private var timelineRequestSeq: Int = 0
    private var activityRequestSeq: Int = 0

    private let studio = StudioState()
    private let pageTitle = NSTextField(labelWithString:"")
    private let headerRow = NSStackView()
    private let bottomRow = NSStackView()
    private var timelineInset: NSLayoutConstraint!
    private let railMaterialView: NSVisualEffectView = {
        let view = NSVisualEffectView()
        view.material = .sidebar
        view.blendingMode = .behindWindow
        view.state = .active
        view.wantsLayer = true
        return view
    }()
    private var railMaterialWidth: NSLayoutConstraint!
    private lazy var rail = NSHostingView(rootView: StudioRail(state:studio))
    private let narrowMenu = NSPopUpButton()
    private var railWidth: NSLayoutConstraint!
    private lazy var home = NSHostingView(rootView: StudioHome(state:studio))
    private let modeBadge = NSTextField(labelWithString: "")

    // Five Main Tabs + Standalone Settings Window
    private let searchTabContainer = NSView()
    public let smartReviewView: SmartReviewView
    public let fileHistoryView: FileHistoryView
    public let activityTimelineView = ActivityTimelineView()
    private let importSettingsView: ImportSettingsView
    private let modelBudgetSettingsView: ModelBudgetSettingsView
    private let mcpSettingsView: MCPSettingsView
    public let cloudArchiveView: CloudArchiveView
    private lazy var settingsWindowController: SettingsWindowController = {
        let ctrl = SettingsWindowController(
            bridgeConfig: config,
            importSettingsView: importSettingsView,
            modelBudgetSettingsView: modelBudgetSettingsView,
            mcpSettingsView: mcpSettingsView
        )
        ctrl.onShowResourcePillChanged = { [weak self] visible in
            self?.resourceMonitorPill?.isHidden = !visible
        }
        ctrl.onShowBottomTimelineChanged = { [weak self] visible in
            self?.timelineBox.isHidden = !visible
            self?.timelineInset.constant = visible ? -146 : 0
            self?.window?.contentView?.layoutSubtreeIfNeeded()
        }
        ctrl.onOpenEvidenceDir = { [weak self] in
            self?.revealEvidenceDirectory()
        }
        ctrl.onOpenPathConfig = { [weak self] in
            self?.openBridgeSettings()
        }
        ctrl.onCloudPolicyChanged = { [weak self] autoVerify, allowSkip in
            self?.cloudArchiveView.applyPolicyFromSettings(
                autoVerify: autoVerify,
                allowUnverifiedRelease: allowSkip
            )
        }
        return ctrl
    }()
    private var tabHostConstraints: [Int: [NSLayoutConstraint]] = [:]

    // M7-3 原生行为监听、快速手记弹窗与 Chrome 扩展本机接收端
    private let clipboardMonitor = ClipboardMonitor()
    private let windowActivityMonitor = WindowActivityMonitor()
    private lazy var quickNotePanel = QuickNotePanelController()
    private var currentActivityPrivacy = ActivityPrivacyState()
    private var browserSyncTimer: Timer?
    private var webClipperProcess: Process?

    // Search UI Elements
    private let searchField = NSTextField()
    private let searchButton = NSButton(title: "搜索", target: nil, action: nil)
    private let searchBarBox = NSBox()
    private let projectPopup = NSPopUpButton()
    private let projectChipsStack = NSStackView()
    private let filterEngineBadge = NSTextField(labelWithString: "")

    private let resultCardBox = NSBox()
    private let emptySourceCard = NSBox()
    private var emptySourceTile: NSImageView?
    private var emptySourceAddButton: NSButton?
    private let resultStack = NSStackView()
    private let statusHeaderStack = NSStackView()
    private let searchSpinner = NSProgressIndicator()
    private var searchElapsedTimer: Timer?
    private var searchStartWallTime: CFAbsoluteTime = 0
    private var searchActiveForceAI: Bool = false
    private var collapsedCodeCandidates: [CandidateMeta] = []
    private var showAllCodeCandidates: Bool = false
    private let statusBadge = NSTextField(labelWithString: "")
    private let metaLabel = NSTextField(labelWithString: "")
    private let resultEngineBadge = NSTextField(labelWithString: "")
    private var currentModelConfig = ModelBudgetConfig()
    private let budgetNoticeLabel = NSTextField(wrappingLabelWithString: "")
    private let messageLabel = NSTextField(wrappingLabelWithString: "")
    private let candidatesScrollView = NSScrollView()
    private var pairedWidth: NSLayoutConstraint!
    private let candidatesStack = NSStackView()
    private let quotePreviewView = MarkdownPreviewView()
    private let quoteViewModeSegmented = NSSegmentedControl(
        labels: ["预览", "源码"],
        trackingMode: .selectOne,
        target: nil,
        action: nil
    )
    private let resultActionStack = NSStackView()
    private let copyQuoteButton = NSButton(title: "复制原文引用", target: nil, action: nil)
    private let revealInFinderButton = NSButton(title: "在 Finder 中显示", target: nil, action: nil)
    private let openFileButton = NSButton(title: "打开文件", target: nil, action: nil)
    private let moreFileActionsButton = NSButton(title: "更多 ▾", target: nil, action: nil)
    private let deepAISearchButton = NSButton(title: "用 AI 深搜重查", target: nil, action: nil)
    private let jumpToReviewButton = NSButton(title: "✨ 转到智能复盘（按时间汇总）", target: nil, action: nil)
    private let backToCandidatesButton = NSButton(title: "返回候选来源", target: nil, action: nil)
    private let aiSummarySpinner = NSProgressIndicator()
    private let showOriginalQuoteCheckbox = NSButton(checkboxWithTitle: "查看原文", target: nil, action: nil)
    private let aiSummaryButton = NSButton(title: "✨ AI 总结", target: nil, action: nil)
    private var aiSummaryTimer: Timer?
    private var aiSummaryStartWallTime: CFAbsoluteTime = 0
    private var aiSummaryRequestSeq: Int = 0
    private var currentAISummaryMarkdown: String = ""
    private var currentSourceFile: String?
    private var currentCwd: String?
    private var currentSessionId: String?
    private var currentSourceName: String?
    private var currentProjectName: String?
    private var currentTimestampStr: String?

    // Timeline Box
    private let timelineBox = NSBox()
    private let timelineCountLabel = NSTextField(labelWithString: "")
    private let timelineOrderButton = NSButton(title: "倒序 ↓", target: nil, action: nil)
    private let timelineListStack = NSStackView()

    // Path config panel (real bridge only, no mock)
    private let bridgeConfigBox = NSBox()
    private let pythonPathField = NSTextField()
    private let bridgePathField = NSTextField()
    private let dbPathField = NSTextField()
    private let bridgeHintLabel = NSTextField(wrappingLabelWithString: "")

    // Bottom bar
    private let openEvidenceDirButton = NSButton(title: "打开证据目录", target: nil, action: nil)
    private let toggleBridgeButton = NSButton(title: "路径配置", target: nil, action: nil)
    private let quitButton = NSButton(title: "退出", target: nil, action: nil)

    // Titlebar Live Resource Monitor
    private let resourceMonitorLabel = NSTextField(labelWithString: "CPU -- · 内存 -- · 磁盘 -- · 本月 ¥0.00")
    private var resourceMonitorPill: NSView?
    private var resourceMonitorTimer: Timer?
    private var lastCpuSeconds: Double = 0
    private var lastCpuSampleWallTime: CFAbsoluteTime = 0
    private var lastDiskScanWallTime: CFAbsoluteTime = 0
    private var cachedDiskBytes: UInt64 = 0
    private var cachedMonthlySpendCny: Double = 0.0
    private var themeObserver: NSObjectProtocol?

    private var currentQuoteText: String = ""

    public var onConfigChanged: ((BridgeConfig) -> Void)?

    public init(config: BridgeConfig) {
        self.config = config
        self.smartReviewView = SmartReviewView(bridgeConfig: config)
        self.fileHistoryView = FileHistoryView(bridgeConfig: config)
        self.importSettingsView = ImportSettingsView(bridgeConfig: config)
        self.modelBudgetSettingsView = ModelBudgetSettingsView(bridgeConfig: config)
        self.mcpSettingsView = MCPSettingsView(bridgeConfig: config)
        self.cloudArchiveView = CloudArchiveView(bridgeConfig: config)

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1220, height: 820),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "个人数字记忆 · v\(Self.appVersionString)"
        window.minSize = NSSize(width: 720, height: 560)
        window.isReleasedWhenClosed = false
        window.center()

        super.init(window: window)
        window.delegate = self
        themeObserver = NotificationCenter.default.addObserver(
            forName: Notification.Name("PDMThemeDidChange"),
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.applyStudioStyle()
        }

        setupTitlebarResourceMonitor()

        smartReviewView.onOpenFileHistory = { [weak self] filePath, versionId in
            self?.openFileHistory(selectingFilePath: filePath, versionId: versionId)
        }
        smartReviewView.onMonthlySpendUpdated = { [weak self] spend in
            self?.cachedMonthlySpendCny = spend
            self?.sampleAndRenderResourceMonitor(forceDiskRescan: false)
        }
        fileHistoryView.onVersionDataMutated = { [weak self] in
            self?.smartReviewView.invalidateStaleResults()
            self?.refreshTimelineAndProjects()
            self?.cloudArchiveView.reloadFromBackend()
        }
        // 启动即挂载文件历史 kqueue 无痕自动监听（无需先点进「文件历史」标签页）
        fileHistoryView.reloadFromBackend()
        importSettingsView.onDataMutated = { [weak self] in
            self?.handleDataMutated(invalidateSearchResults: true)
        }
        modelBudgetSettingsView.onModelConfigChanged = { [weak self] cfg in
            self?.updateModeBadge(modelConfig: cfg)
            self?.smartReviewView.applyModelConfig(cfg)
        }
        modelBudgetSettingsView.onMonthlySpendUpdated = { [weak self] spend in
            self?.cachedMonthlySpendCny = spend
            self?.sampleAndRenderResourceMonitor(forceDiskRescan: false)
        }
        cloudArchiveView.onCloudArchiveMutated = { [weak self] in
            self?.refreshTimelineAndProjects()
        }
        setupActivityTimelineIntegration()

        setupUI()
        refreshConfigUI()
        renderIdleState()
        switchTab(index: 5, refresh: false)
        bootstrapDatabaseInBackground()
        startResourceMonitoring()
    }

    deinit {
        if let themeObserver { NotificationCenter.default.removeObserver(themeObserver) }
        shutdownBackgroundServices()
    }

    public func shutdownBackgroundServices() {
        stopSearchProgressUI()
        stopAISummaryProgressUI()
        clipboardMonitor.stop()
        windowActivityMonitor.stop()
        browserSyncTimer?.invalidate()
        browserSyncTimer = nil
        if let proc = webClipperProcess, proc.isRunning {
            proc.terminate()
        }
        webClipperProcess = nil
        fileHistoryView.clearSelectionAndPreview()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    public func showAndFocus() {
        guard let window else { return }
        if !window.isVisible {
            window.center()
        }
        window.makeKeyAndOrderFront(nil)
        StudioCompanion.shared.windowVisible = true
        startResourceMonitoring()
        NSApp.activate(ignoringOtherApps: true)
        if studio.page == 0 {
            window.makeFirstResponder(searchField)
        }
    }

    public func openSearch() {
        showAndFocus()
        switchTab(index: 0)
    }

    public func openSmartReview() {
        showAndFocus()
        switchTab(index: 1)
    }

    public func openFileHistory() {
        showAndFocus()
        switchTab(index: 2)
    }

    public func openFileHistory(selectingFilePath filePath: String, versionId: String?) {
        showAndFocus()
        switchTab(index: 2)
        fileHistoryView.selectFileAndVersionAfterReload(filePath: filePath, versionId: versionId)
    }

    /// 数据变更/清理/撤权后统一通知搜索、候选、时间线、复盘和预览，废弃所有在途旧请求
    public func handleDataMutated(invalidateSearchResults: Bool = true) {
        stopSearchProgressUI()
        stopAISummaryProgressUI()
        pendingSearch?.cancelSearch()
        pendingSearch = nil
        dataVersion += 1
        studio.recent = []
        studio.status = "正在刷新记忆…"
        searchRequestSeq += 1
        timelineRequestSeq += 1
        activityRequestSeq += 1

        if invalidateSearchResults {
            lastAskResponse = nil
            currentSelectedId = nil
            currentQuoteText = ""
            currentSourceFile = nil
            currentCwd = nil
            currentSessionId = nil
            currentSourceName = nil
            searchButton.isEnabled = true
            deepAISearchButton.isEnabled = true
            renderIdleState()
        }

        smartReviewView.invalidateStaleResults()
        fileHistoryView.invalidateStalePreview()
        refreshTimelineAndProjects()
        reloadActivityTimeline()
        mcpSettingsView.reloadFromBackend()
    }

    /// 供自动化测试验证乱序响应防覆盖：开始新搜索序号
    public func beginSearchRequestForTesting() -> (seq: Int, dataVersion: Int) {
        searchRequestSeq += 1
        return (searchRequestSeq, dataVersion)
    }

    /// 供自动化测试验证乱序响应防覆盖：仅接收最新序号与数据版本的响应，旧结果直接丢弃
    @discardableResult
    public func applySearchResponseForTesting(
        seq: Int,
        dataVersion: Int,
        response: BridgeResponse,
        selectedId: String? = nil
    ) -> Bool {
        guard seq == self.searchRequestSeq && dataVersion == self.dataVersion else {
            return false
        }
        render(response: response, selectedId: selectedId)
        window?.contentView?.layoutSubtreeIfNeeded()
        return true
    }

    public func openActivityTimeline() {
        showAndFocus()
        switchTab(index: 3)
    }

    public func openQuickNotePanel() {
        let proj = (selectedProject == "全部项目") ? nil : selectedProject
        quickNotePanel.showPanel(defaultProject: proj)
    }

    public func openSettings(section: SettingsWindowController.Section = .general) {
        settingsWindowController.showSection(section)
    }

    public func openImportSettings() {
        openSettings(section: .sources)
    }

    public func openModelBudgetSettings() {
        openSettings(section: .models)
    }

    public func openMCPSettings() {
        openSettings(section: .mcp)
    }

    public func openCloudArchive() {
        showAndFocus()
        switchTab(index: 4)
    }

    /// 供自动化 UI 回归自测切换标签页
    public func switchTabForTesting(index: Int) {
        switchTab(index: index)
        window?.contentView?.layoutSubtreeIfNeeded()
    }

    /// 供自动化 UI 回归自测直接触发渲染（验证 200+ 候选滚动不撑爆与长 UUID 不撑宽窗口）
    public func renderForTesting(response: BridgeResponse, selectedId: String? = nil) {
        render(response: response, selectedId: selectedId)
        window?.contentView?.layoutSubtreeIfNeeded()
    }

    public func openBridgeSettings() {
        openSearch()
        if !isConfigPanelVisible {
            toggleConfigPanel()
        }
    }

    public func revealEvidenceDirectory() {
        let evidenceURL = config.evidenceFileURL
        let dirURL = config.dataDirectoryURL
        if FileManager.default.fileExists(atPath: evidenceURL.path) {
            NSWorkspace.shared.activateFileViewerSelecting([evidenceURL])
        } else {
            try? FileManager.default.createDirectory(at: dirURL, withIntermediateDirectories: true)
            NSWorkspace.shared.open(dirURL)
        }
    }

    public func confirmAndRebuildDemoDatabase() {
        showAndFocus()
        let backend = PythonBridgeBackend(config: config)
        let safety = backend.canSafelyRebuildDemoDatabase()
        if !safety.allowed {
            let blockedAlert = NSAlert()
            blockedAlert.messageText = "已拦截重建虚构演示库"
            blockedAlert.informativeText = safety.reason
            blockedAlert.alertStyle = .warning
            blockedAlert.addButton(withTitle: "知道了")
            blockedAlert.runModal()
            return
        }

        let dbPath = (config.databasePath as NSString).expandingTildeInPath
        let jsonlPath = config.evidenceFileURL.path
        let alert = NSAlert()
        alert.messageText = "重建虚构演示库？"
        alert.informativeText = "仅针对默认虚构演示库生效，将删除并重建：\n• \(dbPath)\n• \(jsonlPath)\n（仅用于恢复已手动改动的虚构演示证据文件）"
        alert.alertStyle = .warning
        alert.addButton(withTitle: "重建")
        alert.addButton(withTitle: "取消")
        guard alert.runModal() == .alertFirstButtonReturn else { return }

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let response = backend.rebuildDemoDatabase()
            DispatchQueue.main.async {
                guard let self else { return }
                if case .error = response.normalizedStatus {
                    self.render(response: response, selectedId: nil)
                } else {
                    self.showTransientNotice("已重建本地虚构演示库与原始证据文件。")
                    self.importSettingsView.reloadFromBackend()
                    self.handleDataMutated(invalidateSearchResults: true)
                    if !self.lastQuery.isEmpty {
                        self.runSearch(query: self.lastQuery, selectedId: self.currentSelectedId)
                    }
                }
            }
        }
    }

    private func bootstrapDatabaseInBackground() {
        studio.recent = []
        timelineRequestSeq += 1
        let backend = PythonBridgeBackend(config: config)
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let resp = backend.ensureInitialized()
            DispatchQueue.main.async {
                guard let self else { return }
                if case .error = resp.normalizedStatus {
                    self.switchTab(index:0)
                    self.render(response: resp, selectedId: nil)
                } else {
                    self.refreshConfigUI()
                    self.importSettingsView.reloadFromBackend()
                    self.modelBudgetSettingsView.reloadFromBackend()
                    self.mcpSettingsView.reloadFromBackend()
                    self.refreshTimelineAndProjects()
                    // 启动空闲后轻量预热设置窗骨架，保证首次点击「设置 / 外观与个性化」秒开
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { [weak self] in
                        _ = self?.settingsWindowController
                    }
                }
            }
        }
    }

    // MARK: - UI Setup

    private func setupUI() {
        guard let originalContentView = window?.contentView else { return }
        let contentView: NSView
        if let themedContentView = originalContentView as? PDMThemeContentView {
            contentView = themedContentView
        } else {
            let themedContentView = PDMThemeContentView(frame: originalContentView.bounds)
            themedContentView.autoresizingMask = originalContentView.autoresizingMask
            themedContentView.onEffectiveAppearanceChanged = { [weak self] in
                self?.applyStudioStyle()
            }
            window?.contentView = themedContentView
            contentView = themedContentView
        }

        studio.select = { [weak self] in self?.switchTab(index:$0) }
        studio.settings = { [weak self] in self?.openSettings(section:$0) }
        studio.open = { [weak self] item in
            guard let self else { return }
            self.switchTab(index:0)
            self.lastAskResponse = nil
            self.searchField.stringValue = ""
            self.runSearch(query:"",selectedId:item.id)
        }
        studio.ask = { [weak self] question, days in
            guard let self else { return }
            if days < 0 {
                self.selectedProject = "全部项目"
                self.switchTab(index:0)
                self.projectPopup.selectItem(at:0)
                self.searchField.stringValue = question
                self.runSearch(query:question,selectedId:nil)
            } else {
                self.switchTab(index:1)
                self.smartReviewView.startHomeReview(question,days:days)
            }
        }
        narrowMenu.addItems(withTitles:StudioState.pages + ["设置","外观与个性化"])
        narrowMenu.target = self
        narrowMenu.action = #selector(navigateNarrow)
        narrowMenu.isHidden = true
        rail.sizingOptions = []
        rail.translatesAutoresizingMaskIntoConstraints = false
        railMaterialView.translatesAutoresizingMaskIntoConstraints = false
        contentView.addSubview(railMaterialView)
        railMaterialWidth = railMaterialView.widthAnchor.constraint(equalToConstant: PDMDesign.railWidth)
        NSLayoutConstraint.activate([
            railMaterialView.leadingAnchor.constraint(equalTo: contentView.leadingAnchor),
            railMaterialView.topAnchor.constraint(equalTo: contentView.topAnchor),
            railMaterialView.bottomAnchor.constraint(equalTo: contentView.bottomAnchor),
            railMaterialWidth
        ])
        contentView.addSubview(rail)
        railWidth = rail.widthAnchor.constraint(equalToConstant:PDMDesign.railWidth)
        railWidth.priority = .init(900)
        NSLayoutConstraint.activate([railWidth,rail.leadingAnchor.constraint(equalTo:contentView.leadingAnchor),
            rail.topAnchor.constraint(equalTo:contentView.topAnchor),rail.bottomAnchor.constraint(equalTo:contentView.bottomAnchor)])
        contentView.wantsLayer = true
        setLayerBackground(contentView, color: PDMDesign.canvas)
        let rootStack = NSStackView()
        rootStack.orientation = .vertical
        rootStack.alignment = .leading
        rootStack.spacing = PDMDesign.contentSpacing
        rootStack.translatesAutoresizingMaskIntoConstraints = false
        contentView.addSubview(rootStack)

        NSLayoutConstraint.activate([
            rootStack.topAnchor.constraint(equalTo: contentView.topAnchor, constant: PDMDesign.contentVerticalInset),
            rootStack.leadingAnchor.constraint(equalTo: rail.trailingAnchor, constant: PDMDesign.contentInset),
            rootStack.trailingAnchor.constraint(equalTo: contentView.trailingAnchor, constant: -PDMDesign.contentInset),
            rootStack.bottomAnchor.constraint(equalTo: contentView.bottomAnchor, constant: -PDMDesign.contentVerticalInset)
        ])

        // 1. Header row
        headerRow.orientation = .horizontal
        headerRow.alignment = .centerY
        headerRow.spacing = 6

        pageTitle.font = .systemFont(ofSize:21,weight:.semibold)
        modeBadge.font = NSFont.systemFont(ofSize: 10.5, weight: .medium)
        modeBadge.alignment = .center
        modeBadge.wantsLayer = true
        modeBadge.layer?.cornerRadius = 6
        modeBadge.layer?.masksToBounds = true
        modeBadge.usesSingleLineMode = true
        modeBadge.lineBreakMode = .byTruncatingTail
        modeBadge.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)
        modeBadge.setContentHuggingPriority(.defaultLow, for: .horizontal)
        modeBadge.stringValue = "  无感模式 · 平时纯本地秒搜  "
        modeBadge.backgroundColor = PDMDesign.accentTint.withAlphaComponent(0.10)
        modeBadge.textColor = PDMDesign.accentTint

        let headerSpacer = NSView()
        headerSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        headerRow.addArrangedSubview(narrowMenu)
        headerRow.addArrangedSubview(pageTitle)
        headerRow.addArrangedSubview(headerSpacer)
        headerRow.heightAnchor.constraint(lessThanOrEqualToConstant:32).isActive = true
        headerRow.addArrangedSubview(modeBadge)
        rootStack.addArrangedSubview(headerRow)
        headerRow.widthAnchor.constraint(equalTo: rootStack.widthAnchor).isActive = true

        // 应用已保存的通用显示偏好
        if let showPill = UserDefaults.standard.object(forKey: "PDMShowResourcePill") as? Bool {
            resourceMonitorPill?.isHidden = !showPill
        }

        // 2. Main content host (5 Core Workspace Tabs; 设置类视图已统一收拢至独立设置窗口)
        setupSearchTab()
        if let showTimeline = UserDefaults.standard.object(forKey: "PDMShowBottomTimeline") as? Bool {
            timelineBox.isHidden = !showTimeline
            timelineInset.constant = showTimeline ? -146 : 0
        }
        let allTabs: [NSView] = [
            searchTabContainer,
            smartReviewView,
            fileHistoryView,
            activityTimelineView,
            cloudArchiveView, home
        ]
        rootStack.detachesHiddenViews = true
        headerRow.setContentHuggingPriority(.required, for:.vertical)
        bottomRow.setContentHuggingPriority(.required, for:.vertical)
        for (idx, tabView) in allTabs.enumerated() {
            tabView.translatesAutoresizingMaskIntoConstraints = false
            rootStack.addArrangedSubview(tabView)
            var constraints: [NSLayoutConstraint] = [
                tabView.widthAnchor.constraint(equalTo: rootStack.widthAnchor)
            ]
            tabView.setContentHuggingPriority(.init(1), for:.vertical)
            let fill = tabView.heightAnchor.constraint(equalTo:rootStack.heightAnchor,constant:idx == 5 ? 0 : -34)
            fill.priority = .init(260)
            constraints.append(fill)
            if idx != 0 {
                constraints.append(tabView.heightAnchor.constraint(greaterThanOrEqualToConstant: 420))
                tabView.isHidden = true
            }
            tabHostConstraints[idx] = constraints
            if idx == 0 {
                NSLayoutConstraint.activate(constraints)
            }
        }

        // 3. Collapsible Path Config Box（由设置 → 通用与路径 按需唤起）
        setupConfigBox()
        rootStack.addArrangedSubview(bridgeConfigBox)
        bridgeConfigBox.widthAnchor.constraint(equalTo: rootStack.widthAnchor).isActive = true
        bridgeConfigBox.isHidden = true

        // 4. 底部极简：打开证据目录/路径配置已收拢至「设置 → 通用与路径」，退出使用 ⌘Q / 菜单栏
        bottomRow.isHidden = true
        StudioStyle.shared.refresh = { [weak self] in self?.applyStudioStyle() }
        applyStudioStyle()
        updateRail()
    }

    private func applyStudioStyle() {
        let style = StudioStyle.shared
        window?.appearance = style.appearance
        setWindowBackground(PDMDesign.canvas)
        if let contentView = window?.contentView {
            setLayerBackground(contentView, color: PDMDesign.canvas)
        }
        setLayerBackground(searchTabContainer, color: PDMDesign.canvas)
        configureCard(searchBarBox, fill: PDMDesign.surface, radius: 20, shadowOpacity: 0.10)
        configureCard(resultCardBox, fill: PDMDesign.surface, radius: PDMDesign.cardRadius, shadowOpacity: 0.07)
        configureCard(emptySourceCard, fill: PDMDesign.surface, radius: PDMDesign.cardRadius, shadowOpacity: 0.06)
        configureCard(timelineBox, fill: PDMDesign.surface, radius: PDMDesign.cardRadius, shadowOpacity: 0.06)
        resultCardBox.borderColor = PDMDesign.line
        searchBarBox.borderColor = PDMDesign.line
        setLayerShadow(searchBarBox, color: PDMDesign.cardShadow)
        searchField.controlSize = .regular
        pageTitle.textColor = .labelColor
        searchField.focusRingType = .none
        setLayerBackground(searchButton, color: PDMDesign.accentTint)
        searchButton.contentTintColor = .white
        aiSummaryButton.contentTintColor = PDMDesign.accentTint
        deepAISearchButton.contentTintColor = PDMDesign.accentTint
        jumpToReviewButton.contentTintColor = PDMDesign.accentTint
        modeBadge.backgroundColor = PDMDesign.accentTint.withAlphaComponent(0.10)
        modeBadge.textColor = PDMDesign.accentTint
        if let emptySourceTile {
            emptySourceTile.contentTintColor = PDMDesign.accentTint
            setLayerBackground(emptySourceTile, color: PDMDesign.accentTint.withAlphaComponent(0.10))
        }
        if let emptySourceAddButton {
            emptySourceAddButton.contentTintColor = .white
            emptySourceAddButton.layer?.cornerRadius = 16
            setLayerBackground(emptySourceAddButton, color: PDMDesign.accentTint)
        }
        bridgeConfigBox.borderColor = PDMDesign.line
        bridgeConfigBox.fillColor = PDMDesign.surface
        if let resourceMonitorPill {
            setLayerBorder(resourceMonitorPill, color: PDMDesign.line)
        }
        if railWidth != nil { updateRail() }
        smartReviewView.applyStudioStyle(style)
        fileHistoryView.applyStudioStyle(style)
        cloudArchiveView.applyStudioStyle(style)
        activityTimelineView.applyStudioStyle(style)
    }

    @objc private func navigateNarrow() {
        let index = narrowMenu.indexOfSelectedItem
        if index < 6 { switchTab(index:index) }
        else {
            narrowMenu.selectItem(at:studio.page)
            openSettings(section:index == 6 ? .general : .appearance)
        }
    }

    private func updateRail() {
        let width = window?.frame.width ?? 1200
        cloudArchiveView.adaptStudioHeight(window?.frame.height ?? 820)
        let narrow = width < 820
        if studio.compact != (width < 1040) { studio.compact = width < 1040 }
        railWidth.constant = narrow ? 0 : studio.compact ? PDMDesign.railCompactWidth : PDMDesign.railWidth
        railMaterialWidth.constant = railWidth.constant
        railMaterialView.isHidden = narrow
        if !narrow {
            setLayerBackground(railMaterialView, color: PDMDesign.railTint)
        }
        rail.isHidden = narrow
        narrowMenu.isHidden = !narrow
        narrowMenu.selectItem(at:studio.page)
        pageTitle.isHidden = narrow
        headerRow.isHidden = studio.page == 5 && !narrow
    }

    public func windowDidResize(_ notification: Notification) {
        if railWidth != nil { updateRail() }
    }

    private func setupSearchTab() {
        searchTabContainer.translatesAutoresizingMaskIntoConstraints = false
        searchTabContainer.wantsLayer = true
        setLayerBackground(searchTabContainer, color: PDMDesign.canvas)

        // 1. Search bar. This intentionally follows the large rounded query box on the home page.
        let searchRow = NSStackView()
        searchRow.orientation = .horizontal
        searchRow.alignment = .centerY
        searchRow.spacing = 12
        searchRow.translatesAutoresizingMaskIntoConstraints = false

        searchBarBox.boxType = .custom
        searchBarBox.cornerRadius = 20
        searchBarBox.borderWidth = 1
        searchBarBox.borderColor = PDMDesign.line
        searchBarBox.fillColor = PDMDesign.surface
        searchBarBox.contentViewMargins = NSSize(width: 14, height: 9)
        searchBarBox.translatesAutoresizingMaskIntoConstraints = false
        searchBarBox.wantsLayer = true
        searchBarBox.layer?.masksToBounds = false
        setLayerShadow(searchBarBox, color: PDMDesign.cardShadow)
        searchBarBox.layer?.shadowOpacity = 1
        searchBarBox.layer?.shadowRadius = 12
        searchBarBox.layer?.shadowOffset = CGSize(width: 0, height: 3)

        searchField.placeholderString = "输入中文、拼音、项目名或关键词精准搜索原文…"
        searchField.font = NSFont.systemFont(ofSize: 15.5)
        searchField.delegate = self
        searchField.bezelStyle = .squareBezel
        searchField.isBordered = false
        searchField.drawsBackground = false
        searchField.backgroundColor = .clear
        searchField.focusRingType = .none
        searchField.wantsLayer = true
        searchField.setContentHuggingPriority(.defaultLow, for: .horizontal)

        searchButton.bezelStyle = .regularSquare
        searchButton.isBordered = false
        searchButton.keyEquivalent = "\r"
        searchButton.target = self
        searchButton.action = #selector(handleSearchClicked)
        searchButton.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
        searchButton.contentTintColor = .white
        searchButton.wantsLayer = true
        searchButton.layer?.cornerRadius = 14
        setLayerBackground(searchButton, color: PDMDesign.accentTint)
        searchButton.layer?.masksToBounds = true

        searchRow.addArrangedSubview(searchField)
        searchRow.addArrangedSubview(searchButton)
        searchButton.widthAnchor.constraint(equalToConstant: 82).isActive = true
        searchButton.heightAnchor.constraint(equalToConstant: 38).isActive = true
        if let content = searchBarBox.contentView {
            content.addSubview(searchRow)
            NSLayoutConstraint.activate([
                searchRow.leadingAnchor.constraint(equalTo: content.leadingAnchor),
                searchRow.trailingAnchor.constraint(equalTo: content.trailingAnchor),
                searchRow.topAnchor.constraint(equalTo: content.topAnchor),
                searchRow.bottomAnchor.constraint(equalTo: content.bottomAnchor)
            ])
        }

        // 2. Filter + Quick queries + Engine Badge row
        let filterRow = NSStackView()
        filterRow.orientation = .horizontal
        filterRow.alignment = .centerY
        filterRow.spacing = 8
        filterRow.translatesAutoresizingMaskIntoConstraints = false

        let projLabel = NSTextField(labelWithString: "项目筛选：")
        projLabel.font = NSFont.systemFont(ofSize: 12)
        projLabel.textColor = .secondaryLabelColor

        projectPopup.addItem(withTitle: "全部项目")
        projectPopup.controlSize = .small
        projectPopup.target = self
        projectPopup.action = #selector(handleProjectPopupChanged)
        projectPopup.widthAnchor.constraint(lessThanOrEqualToConstant: 180).isActive = true

        filterRow.addArrangedSubview(projLabel)
        filterRow.addArrangedSubview(projectPopup)
        let filterSpacer = NSView()
        filterSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        filterRow.addArrangedSubview(filterSpacer)

        filterEngineBadge.font = NSFont.systemFont(ofSize: 11, weight: .medium)
        filterEngineBadge.alignment = .center
        filterEngineBadge.wantsLayer = true
        filterEngineBadge.layer?.cornerRadius = 5
        filterEngineBadge.layer?.masksToBounds = true
        filterEngineBadge.setContentHuggingPriority(.required, for: .horizontal)
        filterEngineBadge.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        filterRow.addArrangedSubview(filterEngineBadge)

        // 3. Dynamic project tag chips row
        projectChipsStack.orientation = .horizontal
        projectChipsStack.alignment = .centerY
        projectChipsStack.spacing = 6
        projectChipsStack.translatesAutoresizingMaskIntoConstraints = false

        // 4. Result card (硬约束钉死在项目标签与时间线之间，数学上永不重叠、永不留白)
        resultCardBox.boxType = .custom
        resultCardBox.cornerRadius = PDMDesign.cardRadius
        resultCardBox.borderWidth = 1
        resultCardBox.borderColor = PDMDesign.line
        resultCardBox.fillColor = PDMDesign.surface
        resultCardBox.contentViewMargins = NSSize(width: 16, height: 12)
        resultCardBox.translatesAutoresizingMaskIntoConstraints = false
        resultCardBox.wantsLayer = true
        resultCardBox.layer?.masksToBounds = false

        // 与 Windows M9.1 空状态保持一致，来源为空时显示一张简洁的首份记忆卡片。
        emptySourceCard.boxType = .custom
        emptySourceCard.cornerRadius = PDMDesign.cardRadius
        emptySourceCard.borderWidth = 1
        emptySourceCard.borderColor = PDMDesign.line
        emptySourceCard.fillColor = PDMDesign.surface
        emptySourceCard.contentViewMargins = NSSize(width: 18, height: 14)
        emptySourceCard.translatesAutoresizingMaskIntoConstraints = false
        emptySourceCard.wantsLayer = true
        emptySourceCard.layer?.masksToBounds = false
        if let emptyContent = emptySourceCard.contentView {
            let emptyStack = NSStackView()
            emptyStack.orientation = .horizontal
            emptyStack.alignment = .centerY
            emptyStack.spacing = 14
            emptyStack.translatesAutoresizingMaskIntoConstraints = false

            let tile = NSImageView(image: NSImage(systemSymbolName: "folder.badge.plus", accessibilityDescription: "添加来源") ?? NSImage())
            tile.contentTintColor = PDMDesign.accentTint
            tile.imageScaling = .scaleProportionallyUpOrDown
            tile.wantsLayer = true
            tile.layer?.cornerRadius = 10
            setLayerBackground(tile, color: PDMDesign.accentTint.withAlphaComponent(0.10))
            emptySourceTile = tile
            tile.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                tile.widthAnchor.constraint(equalToConstant: 48),
                tile.heightAnchor.constraint(equalToConstant: 48)
            ])

            let copy = NSStackView()
            copy.orientation = .vertical
            copy.alignment = .leading
            copy.spacing = 4
            let title = NSTextField(labelWithString: "添加第一份记忆")
            title.font = NSFont.systemFont(ofSize: 16, weight: .semibold)
            let detail = NSTextField(labelWithString: "选择一个文档或对话导出目录。只读取你授权的文件。")
            detail.font = NSFont.systemFont(ofSize: 12)
            detail.textColor = .secondaryLabelColor
            copy.addArrangedSubview(title)
            copy.addArrangedSubview(detail)
            copy.setContentHuggingPriority(.defaultLow, for: .horizontal)

            let addButton = NSButton(title: "＋  添加来源", target: self, action: #selector(handleAddFirstSource))
            addButton.isBordered = false
            addButton.controlSize = .regular
            addButton.contentTintColor = .white
            addButton.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
            addButton.wantsLayer = true
            addButton.layer?.cornerRadius = 16
            setLayerBackground(addButton, color: PDMDesign.accentTint)
            addButton.heightAnchor.constraint(equalToConstant: 32).isActive = true
            emptySourceAddButton = addButton
            addButton.setContentHuggingPriority(.required, for: .horizontal)

            emptyStack.addArrangedSubview(tile)
            emptyStack.addArrangedSubview(copy)
            emptyStack.addArrangedSubview(NSView())
            emptyStack.addArrangedSubview(addButton)
            emptyContent.addSubview(emptyStack)
            NSLayoutConstraint.activate([
                emptyStack.topAnchor.constraint(equalTo: emptyContent.topAnchor),
                emptyStack.leadingAnchor.constraint(equalTo: emptyContent.leadingAnchor),
                emptyStack.trailingAnchor.constraint(equalTo: emptyContent.trailingAnchor),
                emptyStack.bottomAnchor.constraint(equalTo: emptyContent.bottomAnchor)
            ])
        }

        resultStack.orientation = .vertical
        resultStack.alignment = .leading
        resultStack.spacing = 8
        resultStack.detachesHiddenViews = true
        resultStack.translatesAutoresizingMaskIntoConstraints = false
        if let boxContent = resultCardBox.contentView {
            boxContent.wantsLayer = true
            boxContent.layer?.masksToBounds = true
            boxContent.addSubview(resultStack)
            NSLayoutConstraint.activate([
                resultStack.topAnchor.constraint(equalTo: boxContent.topAnchor),
                resultStack.leadingAnchor.constraint(equalTo: boxContent.leadingAnchor),
                resultStack.trailingAnchor.constraint(equalTo: boxContent.trailingAnchor),
                resultStack.bottomAnchor.constraint(equalTo: boxContent.bottomAnchor)
            ])
        }

        statusHeaderStack.orientation = .horizontal
        statusHeaderStack.alignment = .centerY
        statusHeaderStack.spacing = 8
        statusHeaderStack.setContentHuggingPriority(.required, for: .vertical)
        statusHeaderStack.setContentCompressionResistancePriority(.required, for: .vertical)

        searchSpinner.style = .spinning
        searchSpinner.controlSize = .small
        searchSpinner.isDisplayedWhenStopped = false
        searchSpinner.isHidden = true

        statusBadge.font = NSFont.systemFont(ofSize: 12, weight: .semibold)
        statusBadge.setContentCompressionResistancePriority(.required, for: .horizontal)
        statusBadge.setContentHuggingPriority(.required, for: .horizontal)

        // 允许截断并降低水平抗压缩优先级，防止长 UUID 单行撑宽窗口
        metaLabel.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        metaLabel.textColor = .secondaryLabelColor
        metaLabel.usesSingleLineMode = true
        metaLabel.lineBreakMode = .byTruncatingMiddle
        metaLabel.cell?.truncatesLastVisibleLine = true
        metaLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)
        metaLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        resultEngineBadge.font = NSFont.systemFont(ofSize: 11, weight: .medium)
        resultEngineBadge.alignment = .center
        resultEngineBadge.wantsLayer = true
        resultEngineBadge.layer?.cornerRadius = 5
        resultEngineBadge.layer?.masksToBounds = true
        resultEngineBadge.setContentHuggingPriority(.required, for: .horizontal)
        resultEngineBadge.setContentCompressionResistancePriority(.required, for: .horizontal)

        statusHeaderStack.addArrangedSubview(searchSpinner)
        statusHeaderStack.addArrangedSubview(statusBadge)
        statusHeaderStack.addArrangedSubview(metaLabel)
        statusHeaderStack.addArrangedSubview(resultEngineBadge)

        budgetNoticeLabel.font = NSFont.systemFont(ofSize: 12, weight: .medium)
        budgetNoticeLabel.textColor = .systemOrange
        budgetNoticeLabel.maximumNumberOfLines = 0
        budgetNoticeLabel.lineBreakMode = .byWordWrapping
        budgetNoticeLabel.setContentHuggingPriority(.required, for: .vertical)
        budgetNoticeLabel.setContentCompressionResistancePriority(.required, for: .vertical)
        budgetNoticeLabel.isHidden = true

        messageLabel.font = NSFont.systemFont(ofSize: 13)
        messageLabel.textColor = .labelColor
        messageLabel.maximumNumberOfLines = 0
        messageLabel.lineBreakMode = .byWordWrapping
        messageLabel.setContentHuggingPriority(.required, for: .vertical)
        messageLabel.setContentCompressionResistancePriority(.required, for: .vertical)

        candidatesStack.orientation = .vertical
        candidatesStack.alignment = .leading
        candidatesStack.spacing = 6
        candidatesStack.translatesAutoresizingMaskIntoConstraints = false

        candidatesScrollView.hasVerticalScroller = true
        candidatesScrollView.borderType = .bezelBorder
        candidatesScrollView.translatesAutoresizingMaskIntoConstraints = false
        candidatesScrollView.setContentHuggingPriority(.defaultLow, for: .vertical)
        candidatesScrollView.setContentCompressionResistancePriority(.defaultLow, for: .vertical)

        let candidatesDocView = FlippedContainerView()
        candidatesDocView.translatesAutoresizingMaskIntoConstraints = false
        candidatesScrollView.documentView = candidatesDocView
        candidatesDocView.addSubview(candidatesStack)
        NSLayoutConstraint.activate([
            candidatesDocView.widthAnchor.constraint(equalTo: candidatesScrollView.contentView.widthAnchor),
            candidatesStack.topAnchor.constraint(equalTo: candidatesDocView.topAnchor, constant: 6),
            candidatesStack.leadingAnchor.constraint(equalTo: candidatesDocView.leadingAnchor, constant: 6),
            candidatesStack.trailingAnchor.constraint(equalTo: candidatesDocView.trailingAnchor, constant: -14),
            candidatesStack.bottomAnchor.constraint(equalTo: candidatesDocView.bottomAnchor, constant: -6)
        ])

        quotePreviewView.translatesAutoresizingMaskIntoConstraints = false
        quotePreviewView.setPreviewMode(true)
        quotePreviewView.setContentHuggingPriority(.defaultLow, for: .vertical)
        quotePreviewView.setContentCompressionResistancePriority(.defaultLow, for: .vertical)

        quoteViewModeSegmented.selectedSegment = 0
        quoteViewModeSegmented.segmentStyle = .rounded
        quoteViewModeSegmented.controlSize = .small
        quoteViewModeSegmented.target = self
        quoteViewModeSegmented.action = #selector(handleQuoteViewModeChanged)

        resultActionStack.orientation = .horizontal
        resultActionStack.alignment = .centerY
        resultActionStack.spacing = 8
        resultActionStack.setContentHuggingPriority(.required, for: .vertical)
        resultActionStack.setContentCompressionResistancePriority(.required, for: .vertical)

        copyQuoteButton.bezelStyle = .rounded
        copyQuoteButton.controlSize = .small
        copyQuoteButton.target = self
        copyQuoteButton.action = #selector(handleCopyQuote)

        revealInFinderButton.bezelStyle = .rounded
        revealInFinderButton.controlSize = .small
        revealInFinderButton.target = self
        revealInFinderButton.action = #selector(handleRevealInFinder)

        openFileButton.bezelStyle = .rounded
        openFileButton.controlSize = .small
        openFileButton.target = self
        openFileButton.action = #selector(handleOpenSourceFile)

        moreFileActionsButton.bezelStyle = .rounded
        moreFileActionsButton.controlSize = .small
        moreFileActionsButton.target = self
        moreFileActionsButton.action = #selector(handleShowMoreFileActions(_:))

        deepAISearchButton.bezelStyle = .rounded
        deepAISearchButton.controlSize = .small
        deepAISearchButton.target = self
        deepAISearchButton.action = #selector(handleDeepAISearch)

        jumpToReviewButton.bezelStyle = .rounded
        jumpToReviewButton.controlSize = .small
        jumpToReviewButton.toolTip = "记忆检索侧重精准关键词；宽泛时间回顾（如「这两天做了什么」）建议改用智能复盘按时间窗口聚合"
        jumpToReviewButton.target = self
        jumpToReviewButton.action = #selector(handleJumpToSmartReviewFromSearch)
        jumpToReviewButton.isHidden = true

        backToCandidatesButton.bezelStyle = .rounded
        backToCandidatesButton.controlSize = .small
        backToCandidatesButton.target = self
        backToCandidatesButton.action = #selector(handleBackToCandidates)

        aiSummarySpinner.style = .spinning
        aiSummarySpinner.controlSize = .small
        aiSummarySpinner.isDisplayedWhenStopped = false
        aiSummarySpinner.isHidden = true

        showOriginalQuoteCheckbox.controlSize = .small
        showOriginalQuoteCheckbox.font = NSFont.systemFont(ofSize: 11.5)
        showOriginalQuoteCheckbox.state = .off
        showOriginalQuoteCheckbox.isHidden = true
        showOriginalQuoteCheckbox.toolTip = "勾选查看原始核验正文，取消勾选切回已生成的 AI 大白话总结（不会丢失总结）"
        showOriginalQuoteCheckbox.target = self
        showOriginalQuoteCheckbox.action = #selector(handleToggleShowOriginalQuote)

        aiSummaryButton.bezelStyle = .rounded
        aiSummaryButton.controlSize = .small
        aiSummaryButton.contentTintColor = .controlAccentColor
        aiSummaryButton.toolTip = "调用 DeepSeek / 当前模型，用大白话讲清这份文件是干嘛的、什么时间、做到哪一步"
        aiSummaryButton.target = self
        aiSummaryButton.action = #selector(handleSummarizeCurrentQuote)

        let actionSpacer = NSView()
        actionSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        resultActionStack.addArrangedSubview(copyQuoteButton)
        resultActionStack.addArrangedSubview(revealInFinderButton)
        resultActionStack.addArrangedSubview(openFileButton)
        resultActionStack.addArrangedSubview(moreFileActionsButton)
        resultActionStack.addArrangedSubview(deepAISearchButton)
        resultActionStack.addArrangedSubview(jumpToReviewButton)
        resultActionStack.addArrangedSubview(backToCandidatesButton)
        resultActionStack.addArrangedSubview(actionSpacer)
        resultActionStack.addArrangedSubview(aiSummarySpinner)
        resultActionStack.addArrangedSubview(showOriginalQuoteCheckbox)
        resultActionStack.addArrangedSubview(aiSummaryButton)
        resultActionStack.addArrangedSubview(quoteViewModeSegmented)

        resultStack.addArrangedSubview(statusHeaderStack)
        resultStack.addArrangedSubview(budgetNoticeLabel)
        resultStack.addArrangedSubview(messageLabel)
        let reading = NSStackView(views:[candidatesScrollView,quotePreviewView])
        reading.orientation = .horizontal
        reading.alignment = .height
        reading.detachesHiddenViews = true
        reading.spacing = 12
        resultStack.addArrangedSubview(reading)
        reading.widthAnchor.constraint(equalTo:resultStack.widthAnchor).isActive = true
        pairedWidth = candidatesScrollView.widthAnchor.constraint(equalTo:reading.widthAnchor,multiplier:0.34)
        pairedWidth.priority = .init(300)
        candidatesScrollView.setContentCompressionResistancePriority(.init(1),for:.horizontal)
        reading.distribution = .fill
        quotePreviewView.setContentCompressionResistancePriority(.defaultLow,for:.horizontal)
        resultStack.addArrangedSubview(resultActionStack)

        statusHeaderStack.widthAnchor.constraint(equalTo: resultStack.widthAnchor).isActive = true
        budgetNoticeLabel.widthAnchor.constraint(equalTo: resultStack.widthAnchor).isActive = true
        messageLabel.widthAnchor.constraint(equalTo: resultStack.widthAnchor).isActive = true
        resultActionStack.widthAnchor.constraint(equalTo: resultStack.widthAnchor).isActive = true

        // 5. Timeline Card (底部固定舒适高度，绝不与上方结果区互相挤压重叠)
        setupTimelineBox()
        timelineBox.translatesAutoresizingMaskIntoConstraints = false
        timelineBox.wantsLayer = true
        timelineBox.layer?.masksToBounds = true

        timelineInset = resultCardBox.bottomAnchor.constraint(equalTo:searchTabContainer.bottomAnchor,constant:-146)
        searchTabContainer.addSubview(searchBarBox)
        searchTabContainer.addSubview(filterRow)
        searchTabContainer.addSubview(projectChipsStack)
        searchTabContainer.addSubview(emptySourceCard)
        searchTabContainer.addSubview(resultCardBox)
        searchTabContainer.addSubview(timelineBox)

        NSLayoutConstraint.activate([
            searchBarBox.topAnchor.constraint(equalTo: searchTabContainer.topAnchor),
            searchBarBox.leadingAnchor.constraint(equalTo: searchTabContainer.leadingAnchor),
            searchBarBox.trailingAnchor.constraint(equalTo: searchTabContainer.trailingAnchor),
            searchBarBox.heightAnchor.constraint(equalToConstant: 58),

            filterRow.topAnchor.constraint(equalTo: searchBarBox.bottomAnchor, constant: 10),
            filterRow.leadingAnchor.constraint(equalTo: searchTabContainer.leadingAnchor),
            filterRow.trailingAnchor.constraint(equalTo: searchTabContainer.trailingAnchor),

            projectChipsStack.topAnchor.constraint(equalTo: filterRow.bottomAnchor, constant: 6),
            projectChipsStack.leadingAnchor.constraint(equalTo: searchTabContainer.leadingAnchor),
            projectChipsStack.trailingAnchor.constraint(lessThanOrEqualTo: searchTabContainer.trailingAnchor),

            resultCardBox.topAnchor.constraint(equalTo: projectChipsStack.bottomAnchor, constant: 10),
            resultCardBox.leadingAnchor.constraint(equalTo: searchTabContainer.leadingAnchor),
            resultCardBox.trailingAnchor.constraint(equalTo: searchTabContainer.trailingAnchor),
            emptySourceCard.topAnchor.constraint(equalTo: projectChipsStack.bottomAnchor, constant: 10),
            emptySourceCard.leadingAnchor.constraint(equalTo: searchTabContainer.leadingAnchor),
            emptySourceCard.trailingAnchor.constraint(equalTo: searchTabContainer.trailingAnchor),
            emptySourceCard.heightAnchor.constraint(equalToConstant: 86),
            timelineBox.heightAnchor.constraint(equalToConstant:136),
            resultCardBox.heightAnchor.constraint(greaterThanOrEqualToConstant: 180),

            timelineBox.leadingAnchor.constraint(equalTo: searchTabContainer.leadingAnchor),
            timelineBox.trailingAnchor.constraint(equalTo: searchTabContainer.trailingAnchor),
            timelineBox.bottomAnchor.constraint(equalTo: searchTabContainer.bottomAnchor),
            timelineInset
        ])

        applyEngineBadge(text: "检索引擎：纯本地秒搜（无模型）", color: PDMDesign.accentTint)
    }

    private func applyEngineBadge(text: String, color: NSColor) {
        let padded = "  \(text)  "
        filterEngineBadge.stringValue = padded
        filterEngineBadge.backgroundColor = color.withAlphaComponent(0.14)
        filterEngineBadge.textColor = color
        resultEngineBadge.stringValue = padded
        resultEngineBadge.backgroundColor = color.withAlphaComponent(0.14)
        resultEngineBadge.textColor = color
    }

    private func setupTimelineBox() {
        timelineBox.boxType = .custom
        timelineBox.cornerRadius = PDMDesign.cardRadius
        timelineBox.borderWidth = 0.8
        timelineBox.borderColor = PDMDesign.line
        timelineBox.fillColor = PDMDesign.surface
        timelineBox.contentViewMargins = NSSize(width: 16, height: 12)
        timelineBox.wantsLayer = true
        timelineBox.layer?.masksToBounds = false
        setLayerShadow(timelineBox, color: PDMDesign.cardShadow)
        timelineBox.layer?.shadowOpacity = 1
        timelineBox.layer?.shadowRadius = 10
        timelineBox.layer?.shadowOffset = CGSize(width: 0, height: 2)

        let outerStack = NSStackView()
        outerStack.orientation = .vertical
        outerStack.alignment = .leading
        outerStack.spacing = 8
        outerStack.translatesAutoresizingMaskIntoConstraints = false
        if let content = timelineBox.contentView {
            content.addSubview(outerStack)
            NSLayoutConstraint.activate([
                outerStack.topAnchor.constraint(equalTo: content.topAnchor),
                outerStack.leadingAnchor.constraint(equalTo: content.leadingAnchor),
                outerStack.trailingAnchor.constraint(equalTo: content.trailingAnchor),
                outerStack.bottomAnchor.constraint(equalTo: content.bottomAnchor)
            ])
        }

        let header = NSStackView()
        header.orientation = .horizontal
        header.alignment = .centerY
        header.spacing = 8

        let titleLbl = NSTextField(labelWithString: "全部记忆时间线")
        titleLbl.font = NSFont.systemFont(ofSize: 12, weight: .semibold)

        timelineCountLabel.font = NSFont.systemFont(ofSize: 11)
        timelineCountLabel.textColor = .secondaryLabelColor

        timelineOrderButton.bezelStyle = .rounded
        timelineOrderButton.controlSize = .small
        timelineOrderButton.target = self
        timelineOrderButton.action = #selector(handleToggleTimelineOrder)

        let refreshBtn = NSButton(title: "刷新", target: self, action: #selector(handleRefreshTimeline))
        refreshBtn.bezelStyle = .rounded
        refreshBtn.controlSize = .small

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        header.addArrangedSubview(titleLbl)
        header.addArrangedSubview(timelineCountLabel)
        header.addArrangedSubview(spacer)
        header.addArrangedSubview(timelineOrderButton)
        header.addArrangedSubview(refreshBtn)

        let scrollView = NSScrollView()
        scrollView.hasVerticalScroller = true
        scrollView.borderType = .bezelBorder
        scrollView.translatesAutoresizingMaskIntoConstraints = false
        scrollView.setContentHuggingPriority(.defaultLow, for: .vertical)
        scrollView.setContentCompressionResistancePriority(.defaultLow, for: .vertical)

        let docView = FlippedContainerView()
        docView.translatesAutoresizingMaskIntoConstraints = false
        scrollView.documentView = docView

        timelineListStack.orientation = .vertical
        timelineListStack.alignment = .leading
        timelineListStack.spacing = 4
        timelineListStack.translatesAutoresizingMaskIntoConstraints = false
        docView.addSubview(timelineListStack)

        NSLayoutConstraint.activate([
            docView.widthAnchor.constraint(equalTo: scrollView.contentView.widthAnchor),
            timelineListStack.topAnchor.constraint(equalTo: docView.topAnchor, constant: 6),
            timelineListStack.leadingAnchor.constraint(equalTo: docView.leadingAnchor, constant: 6),
            timelineListStack.trailingAnchor.constraint(equalTo: docView.trailingAnchor, constant: -14),
            timelineListStack.bottomAnchor.constraint(equalTo: docView.bottomAnchor, constant: -6)
        ])

        outerStack.addArrangedSubview(header)
        header.widthAnchor.constraint(equalTo: outerStack.widthAnchor).isActive = true
        outerStack.addArrangedSubview(scrollView)
        scrollView.widthAnchor.constraint(equalTo: outerStack.widthAnchor).isActive = true
    }

    private func setupConfigBox() {
        bridgeConfigBox.boxType = .custom
        bridgeConfigBox.cornerRadius = PDMDesign.cardRadius
        bridgeConfigBox.borderWidth = 1
        bridgeConfigBox.borderColor = PDMDesign.line
        bridgeConfigBox.fillColor = PDMDesign.surface
        bridgeConfigBox.contentViewMargins = NSSize(width: 16, height: 12)

        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8
        stack.translatesAutoresizingMaskIntoConstraints = false
        if let content = bridgeConfigBox.contentView {
            content.addSubview(stack)
            NSLayoutConstraint.activate([
                stack.topAnchor.constraint(equalTo: content.topAnchor),
                stack.leadingAnchor.constraint(equalTo: content.leadingAnchor),
                stack.trailingAnchor.constraint(equalTo: content.trailingAnchor),
                stack.bottomAnchor.constraint(equalTo: content.bottomAnchor)
            ])
        }

        let header = NSTextField(labelWithString: "本地后端路径（统一 JSON 协议：bridge.py --db <本地库> --action <search|import_sources|list_config|save_config|clear_records|timeline>）")
        header.font = NSFont.systemFont(ofSize: 11, weight: .semibold)
        header.usesSingleLineMode = true
        header.lineBreakMode = .byTruncatingTail
        header.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)
        stack.addArrangedSubview(header)
        header.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        pythonPathField.placeholderString = "/usr/bin/python3"
        bridgePathField.placeholderString = "默认使用 .app/Contents/Resources/backend/bridge.py"
        dbPathField.placeholderString = "~/Library/Application Support/个人数字记忆/demo.db"

        stack.addArrangedSubview(makePathRow(label: "Python 路径：", field: pythonPathField, browseAction: nil))
        stack.addArrangedSubview(makePathRow(label: "bridge.py：", field: bridgePathField, browseAction: #selector(handleBrowseBridge)))
        stack.addArrangedSubview(makePathRow(label: "本地库 --db：", field: dbPathField, browseAction: #selector(handleBrowseDB)))

        let actionRow = NSStackView()
        actionRow.orientation = .horizontal
        actionRow.alignment = .centerY
        actionRow.spacing = 8

        let saveButton = NSButton(title: "应用路径", target: self, action: #selector(handleSaveBridgeConfig))
        saveButton.bezelStyle = .rounded

        let restoreButton = NSButton(title: "恢复默认包内配置", target: self, action: #selector(handleRestoreDefaults))
        restoreButton.bezelStyle = .rounded

        bridgeHintLabel.font = NSFont.systemFont(ofSize: 11)
        bridgeHintLabel.textColor = .secondaryLabelColor
        bridgeHintLabel.usesSingleLineMode = true
        bridgeHintLabel.lineBreakMode = .byTruncatingMiddle
        bridgeHintLabel.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)

        actionRow.addArrangedSubview(saveButton)
        actionRow.addArrangedSubview(restoreButton)
        actionRow.addArrangedSubview(bridgeHintLabel)
        stack.addArrangedSubview(actionRow)
    }

    private func makePathRow(label: String, field: NSTextField, browseAction: Selector?) -> NSStackView {
        let row = NSStackView()
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 6

        let lbl = NSTextField(labelWithString: label)
        lbl.font = NSFont.systemFont(ofSize: 12)
        lbl.alignment = .right
        lbl.widthAnchor.constraint(equalToConstant: 92).isActive = true

        field.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        field.bezelStyle = .roundedBezel
        field.setContentHuggingPriority(.defaultLow, for: .horizontal)

        row.addArrangedSubview(lbl)
        row.addArrangedSubview(field)

        if let browseAction {
            let btn = NSButton(title: "选择...", target: self, action: browseAction)
            btn.bezelStyle = .rounded
            btn.controlSize = .small
            row.addArrangedSubview(btn)
        }
        row.widthAnchor.constraint(greaterThanOrEqualToConstant: 480).isActive = true
        return row
    }

    private func refreshConfigUI() {
        pythonPathField.stringValue = config.pythonPath
        bridgePathField.stringValue = config.bridgeScriptPath
        dbPathField.stringValue = config.databasePath
        bridgeHintLabel.stringValue = "原始证据文件：\(config.evidenceFileURL.path)"
    }

    private func updateModeBadge(modelConfig: ModelBudgetConfig) {
        self.currentModelConfig = modelConfig
        switch modelConfig.mode {
        case "offline":
            modeBadge.stringValue = "  离线 · 仅纯本地检索  "
            modeBadge.backgroundColor = NSColor.systemGray.withAlphaComponent(0.16)
            modeBadge.textColor = .secondaryLabelColor
        default:
            let cloudTag = modelConfig.cloud.enabled ? " + 云端兜底" : ""
            modeBadge.stringValue = "  无感模式 · 平时纯本地秒搜\(cloudTag)  "
            modeBadge.backgroundColor = PDMDesign.accentTint.withAlphaComponent(0.10)
            modeBadge.textColor = PDMDesign.accentTint
        }
    }

    private func switchTab(index: Int, refresh: Bool = true) {
        let mappedIndex = index == 5 ? 5 : min(max(0,index),4)
        studio.page = mappedIndex
        pageTitle.stringValue = StudioState.pages[mappedIndex]
        updateRail()
        bottomRow.isHidden = true
        bridgeConfigBox.isHidden = mappedIndex == 5 || !isConfigPanelVisible
        let allTabs: [NSView] = [
            searchTabContainer,
            smartReviewView,
            fileHistoryView,
            activityTimelineView,
            cloudArchiveView, home
        ]
        for (i, tabView) in allTabs.enumerated() {
            let active = (i == mappedIndex)
            if !active, let cs = tabHostConstraints[i] {
                NSLayoutConstraint.deactivate(cs)
            }
            tabView.isHidden = !active
        }
        if let cs = tabHostConstraints[mappedIndex] {
            NSLayoutConstraint.activate(cs)
        }

        switch mappedIndex {
        case 0:
            refreshTimelineAndProjects()
            window?.makeFirstResponder(searchField)
        case 1:
            smartReviewView.updateAvailableProjects(availableProjects)
            window?.contentView?.layoutSubtreeIfNeeded()
            smartReviewView.ensureEvidenceVisible()
        case 2:
            fileHistoryView.reloadFromBackend()
        case 3:
            reloadActivityTimeline()
        case 4:
            cloudArchiveView.reloadFromBackend()
        case 5:
            if refresh { refreshTimelineAndProjects() }
        default:
            break
        }
    }

    // MARK: - M7-3 过程记忆、原生监听与 Chrome 插件接收服务接线

    private func setupActivityTimelineIntegration() {
        // 1. 剪贴板监听落库（带实时状态栏反馈，让用户一眼看到已收录）
        clipboardMonitor.onCaptured = { [weak self] sourceApp, text in
            guard let self else { return }
            let firstLine = text.split(separator: "\n").first.map(String.init) ?? "剪贴板片段"
            let title = String(firstLine.prefix(60))
            let backend = PythonBridgeBackend(config: self.config)
            DispatchQueue.global(qos: .utility).async {
                let res = backend.recordActivityEvent(
                    kind: "clipboard",
                    sourceApp: sourceApp,
                    title: title,
                    content: text
                )
                if res.ok && !res.deduplicated {
                    DispatchQueue.main.async {
                        let preview = String(title.prefix(24))
                        self.activityTimelineView.setStatusBanner("✓ 剪贴板记忆已收录（\(sourceApp)）：\(preview)")
                        if !self.activityTimelineView.isHidden {
                            self.reloadActivityTimeline(preserveStatus: true)
                        }
                    }
                }
            }
        }

        // 2. 窗口活动监听落库（优先展示具体窗口标题，而不是干巴巴的“工作 N 秒”）
        windowActivityMonitor.onWindowSession = { [weak self] appName, windowTitle, durationSec in
            guard let self else { return }
            let cleanTitle = windowTitle.trimmingCharacters(in: .whitespacesAndNewlines)
            let hasDetailTitle = !cleanTitle.isEmpty && cleanTitle.caseInsensitiveCompare(appName) != .orderedSame
            let displayTitle = hasDetailTitle ? "\(appName) · \(cleanTitle)" : appName
            let displayContent = hasDetailTitle
                ? "在 \(appName) 处理《\(cleanTitle)》共 \(durationSec) 秒"
                : "在 \(appName) 停留 \(durationSec) 秒（若已在辅助功能勾选仍无标题，因重装更新了签名，请点「-」移除再点「+」重加一次）"
            let backend = PythonBridgeBackend(config: self.config)
            DispatchQueue.global(qos: .utility).async {
                let res = backend.recordActivityEvent(
                    kind: "window_focus",
                    sourceApp: appName,
                    title: displayTitle,
                    content: displayContent,
                    durationSec: durationSec
                )
                if res.ok && !res.deduplicated {
                    DispatchQueue.main.async {
                        self.activityTimelineView.setStatusBanner("✓ 窗口监听已记录：\(displayTitle)（\(durationSec)s）")
                        if !self.activityTimelineView.isHidden {
                            self.reloadActivityTimeline(preserveStatus: true)
                        }
                    }
                }
            }
        }

        // 3. 快速手记落库
        quickNotePanel.onSubmit = { [weak self] project, title, content in
            guard let self else { return }
            let backend = PythonBridgeBackend(config: self.config)
            DispatchQueue.global(qos: .userInitiated).async {
                let res = backend.recordActivityEvent(
                    kind: "quick_note",
                    sourceApp: "QuickNote",
                    title: title.isEmpty ? String(content.prefix(40)) : title,
                    content: content,
                    project: project.isEmpty ? "未分类" : project
                )
                DispatchQueue.main.async {
                    if res.ok {
                        self.activityTimelineView.setStatusBanner("已保存快速手记到过程时间线，可随时搜索与复盘。")
                        self.reloadActivityTimeline()
                    } else {
                        self.activityTimelineView.setStatusBanner("保存手记失败：\(res.error ?? "未知错误")", isError: true)
                    }
                }
            }
        }

        // 4. ActivityTimelineView UI 回调
        activityTimelineView.onPrivacyChanged = { [weak self] newState in
            guard let self else { return }
            let justEnabledClipboard = newState.clipboardEnabled && !self.currentActivityPrivacy.clipboardEnabled
            let justEnabledWindow = newState.windowWatchEnabled && !self.currentActivityPrivacy.windowWatchEnabled
            self.applyActivityMonitorsState(newState)
            let backend = PythonBridgeBackend(config: self.config)
            DispatchQueue.global(qos: .userInitiated).async {
                let saved = backend.saveActivityConfig(newState)
                DispatchQueue.main.async {
                    if saved.ok {
                        self.currentActivityPrivacy = saved.state
                        self.activityTimelineView.applyPrivacyState(saved.state)
                        if justEnabledClipboard {
                            self.activityTimelineView.setStatusBanner("✓ 剪贴板记忆已开启（正实时监听 ⌘C，切上方「事件类型 → 剪贴板」可单独查看）")
                        } else if justEnabledWindow {
                            if WindowActivityMonitor.isAccessibilityTrusted {
                                self.activityTimelineView.setStatusBanner("✓ 窗口过程监听已开启（已获辅助功能权限，切换工作软件 ≥3 秒即自动记录具体窗口标题）")
                            } else {
                                self.activityTimelineView.setStatusBanner("窗口过程监听已开启（未授「辅助功能」权限时仅能记软件名，无法读取具体文档/网页标题）")
                                self.promptAccessibilityPermissionIfNeeded()
                            }
                        } else {
                            self.activityTimelineView.setStatusBanner("已更新隐私与采集开关设置。")
                        }
                        if saved.state.browserSyncEnabled {
                            self.triggerBrowserHistorySync()
                        }
                    } else {
                        self.activityTimelineView.setStatusBanner("保存隐私设置失败：\(saved.error ?? "未知错误")", isError: true)
                    }
                }
            }
        }

        activityTimelineView.onSyncBrowserClicked = { [weak self] in
            self?.triggerBrowserHistorySync()
        }

        activityTimelineView.onQuickNoteRequested = { [weak self] in
            self?.openQuickNotePanel()
        }

        activityTimelineView.onDeleteItemClicked = { [weak self] eventId in
            guard let self else { return }
            let backend = PythonBridgeBackend(config: self.config)
            DispatchQueue.global(qos: .userInitiated).async {
                let res = backend.deleteActivityEvent(eventId: eventId)
                DispatchQueue.main.async {
                    if res.ok {
                        self.activityTimelineView.setStatusBanner("已删除该条行为记录。")
                        self.reloadActivityTimeline()
                    } else {
                        self.activityTimelineView.setStatusBanner("删除失败：\(res.error ?? "未知错误")", isError: true)
                    }
                }
            }
        }

        activityTimelineView.onRefreshRequested = { [weak self] in
            self?.reloadActivityTimeline()
        }

        activityTimelineView.onFilterChanged = { [weak self] _, _ in
            self?.reloadActivityTimeline()
        }

        // 5. 启动时读取配置、拉起本机 Chrome 插件接收端（127.0.0.1:18766）并按开关挂载监听
        let backend = PythonBridgeBackend(config: config)
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let cfgResp = backend.getActivityConfig()
            let proc = backend.launchWebClipperDaemon(port: cfgResp.state.receiverPort)
            DispatchQueue.main.async {
                guard let self else {
                    proc?.terminate()
                    return
                }
                self.webClipperProcess = proc
                if cfgResp.ok {
                    self.currentActivityPrivacy = cfgResp.state
                    self.activityTimelineView.applyPrivacyState(cfgResp.state)
                    self.applyActivityMonitorsState(cfgResp.state)
                }
            }
        }
    }

    private func applyActivityMonitorsState(_ state: ActivityPrivacyState) {
        if state.clipboardEnabled {
            clipboardMonitor.start()
        } else {
            clipboardMonitor.stop()
        }
        windowActivityMonitor.filterMode = state.windowFilterMode
        windowActivityMonitor.customAllowedApps = state.allowedApps
        windowActivityMonitor.customExcludedApps = state.excludedApps
        if state.windowWatchEnabled {
            windowActivityMonitor.start()
        } else {
            windowActivityMonitor.stop()
        }
        browserSyncTimer?.invalidate()
        browserSyncTimer = nil
        if state.browserSyncEnabled {
            browserSyncTimer = Timer.scheduledTimer(withTimeInterval: 300.0, repeats: true) { [weak self] _ in
                self?.triggerBrowserHistorySync(silent: true)
            }
        }
    }

    private func triggerBrowserHistorySync(silent: Bool = false) {
        if !silent {
            activityTimelineView.setSyncing(true, message: "正在只读增量同步 Chrome / Safari / Edge 历史记录…")
        }
        let backend = PythonBridgeBackend(config: config)
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let res = backend.syncBrowserHistory(days: 30)
            DispatchQueue.main.async {
                guard let self else { return }
                if !silent {
                    self.activityTimelineView.setSyncing(false)
                }
                if res.ok {
                    self.currentActivityPrivacy.lastSyncSummary = res.summary
                    self.activityTimelineView.applyPrivacyState(self.currentActivityPrivacy)
                    if !silent || res.syncedCount > 0 {
                        self.activityTimelineView.setStatusBanner(res.summary)
                        self.reloadActivityTimeline()
                    }
                    if !silent && res.summary.contains("完全磁盘访问") {
                        self.promptFullDiskAccessPermission()
                    }
                } else if !silent {
                    let errMsg = res.error ?? "未知错误"
                    self.activityTimelineView.setStatusBanner("同步浏览器历史失败：\(errMsg)", isError: true)
                    if errMsg.contains("Operation not permitted") || errMsg.contains("完全磁盘访问") || errMsg.contains("Permission") {
                        self.promptFullDiskAccessPermission()
                    }
                }
            }
        }
    }

    private func promptFullDiskAccessPermission() {
        let alert = NSAlert()
        alert.alertStyle = .informational
        alert.messageText = "需要授予「完全磁盘访问权限」以读取浏览器历史"
        alert.informativeText = "macOS 隐私保护拦截了对 Chrome / Safari 历史数据库的只读访问。\n\n请在打开的「系统设置 → 隐私与安全性 → 完全磁盘访问权限」中勾选「个人数字记忆」，然后重新点击「立即同步浏览器」即可。"
        alert.addButton(withTitle: "打开系统隐私设置")
        alert.addButton(withTitle: "稍后再说")
        if alert.runModal() == .alertFirstButtonReturn,
           let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles") {
            NSWorkspace.shared.open(url)
        }
    }

    private func promptAccessibilityPermissionIfNeeded() {
        let alert = NSAlert()
        alert.alertStyle = .informational
        alert.messageText = "建议授予「辅助功能」权限以记录具体文档与网页标题"
        alert.informativeText = "当前未获得 macOS「辅助功能」权限，窗口监听只能记录“在某软件停留 N 秒”，无法知道你正在编辑的具体文档名或浏览的网页标题。\n\n在「系统设置 → 隐私与安全性 → 辅助功能」中勾选「个人数字记忆」即可解锁完整窗口标题记录。"
        alert.addButton(withTitle: "打开辅助功能设置")
        alert.addButton(withTitle: "先仅记软件名")
        if alert.runModal() == .alertFirstButtonReturn,
           let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") {
            NSWorkspace.shared.open(url)
        }
    }

    public func reloadActivityTimeline(preserveStatus: Bool = false) {
        let days = activityTimelineView.currentSelectedDays
        let kind = activityTimelineView.currentSelectedKind
        activityRequestSeq += 1
        let reqSeq = activityRequestSeq
        let reqDataVer = dataVersion
        let backend = PythonBridgeBackend(config: config)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.buildWorkflowSessions(days: days, kindFilter: kind)
            DispatchQueue.main.async {
                guard let self, reqSeq == self.activityRequestSeq, reqDataVer == self.dataVersion else { return }
                if resp.ok {
                    let msg: String? = preserveStatus
                        ? nil
                        : "已聚合成 \(resp.sessions.count) 个做事过程工作流（共 \(resp.totalEvents) 条关联记录，Chrome 扩展端口 127.0.0.1:\(self.currentActivityPrivacy.receiverPort) 已就绪）"
                    self.activityTimelineView.updateSessions(resp.sessions, statusMessage: msg)
                } else {
                    self.activityTimelineView.setStatusBanner("加载过程记忆失败：\(resp.error ?? "未知错误")", isError: true)
                }
            }
        }
    }

    // MARK: - Timeline & Project Filter

    public func refreshTimelineAndProjects() {
        timelineRequestSeq += 1
        let reqSeq = timelineRequestSeq
        let reqDataVer = dataVersion
        let backend = PythonBridgeBackend(config: config)
        let proj = (selectedProject == "全部项目") ? nil : selectedProject
        let currentOrder = timelineOrder
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let tl = backend.timeline(project: proj, source: nil, order: currentOrder, limit: 100)
            let recent = proj == nil && currentOrder == "desc" ? tl : backend.timeline(limit:8)
            DispatchQueue.main.async {
                guard let self, reqSeq == self.timelineRequestSeq, reqDataVer == self.dataVersion else { return }
                self.studio.recent = Array(recent.items.prefix(8))
                self.studio.status = recent.ok ? "暂无记忆，先添加数据来源。" : (recent.error ?? "无法读取时间线")
                if tl.ok {
                    let cleanProjects = tl.projects.filter { Self.isCleanProjectTag($0) }
                    self.studio.recentProjects = Array(cleanProjects.prefix(4))
                    self.updateProjectControls(projects: tl.projects)
                    self.renderTimelineItems(tl.items)
                } else {
                    self.timelineCountLabel.stringValue = "加载时间线失败：\(tl.error ?? "未知错误")"
                }
            }
        }
    }

    private static func isCleanProjectTag(_ name: String) -> Bool {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty || trimmed == "未分类" || trimmed.count < 2 { return false }
        if trimmed.contains("%") || trimmed.contains("\\") || trimmed.hasPrefix(".") { return false }
        // 过滤纯版本号与预发布版本号（如 0.0.2 / 0.9.0-beta.1 / v1.2.3）
        if trimmed.range(of: #"^v?\d+\.\d+(\.\d+)*([\-+][A-Za-z0-9._-]+)?$"#, options: .regularExpression) != nil {
            return false
        }
        // 过滤纯数字/日期/序号（如 1. / 2-10 / 2026-12-24）
        if trimmed.range(of: #"^[0-9.\-_:/\s]+$"#, options: .regularExpression) != nil {
            return false
        }
        return true
    }

    private func updateProjectControls(projects: [String]) {
        let cleanedProjects = projects.filter { Self.isCleanProjectTag($0) }
        availableProjects = cleanedProjects
        if selectedProject != "全部项目" && !cleanedProjects.contains(selectedProject) {
            selectedProject = "全部项目"
        }

        projectPopup.removeAllItems()
        projectPopup.addItem(withTitle: "全部项目")
        for proj in cleanedProjects {
            projectPopup.addItem(withTitle: proj)
        }
        projectPopup.selectItem(withTitle: selectedProject)

        // 更新项目快捷标签
        for view in projectChipsStack.arrangedSubviews {
            projectChipsStack.removeArrangedSubview(view)
            view.removeFromSuperview()
        }

        guard !cleanedProjects.isEmpty else {
            projectChipsStack.isHidden = true
            return
        }
        projectChipsStack.isHidden = false

        let lbl = NSTextField(labelWithString: "项目标签：")
        lbl.font = NSFont.systemFont(ofSize: 11)
        lbl.textColor = .secondaryLabelColor
        projectChipsStack.addArrangedSubview(lbl)

        for tagTitle in ["全部项目"] + cleanedProjects.prefix(6) {
            let btn = NSButton(title: tagTitle, target: self, action: #selector(handleProjectChipClicked(_:)))
            btn.bezelStyle = .inline
            btn.font = NSFont.systemFont(ofSize: 11, weight: tagTitle == selectedProject ? .semibold : .regular)
            btn.contentTintColor = tagTitle == selectedProject ? .controlAccentColor : .secondaryLabelColor
            projectChipsStack.addArrangedSubview(btn)
        }
    }

    private func renderTimelineItems(_ items: [TimelineItem]) {
        for view in timelineListStack.arrangedSubviews {
            timelineListStack.removeArrangedSubview(view)
            view.removeFromSuperview()
        }

        timelineCountLabel.stringValue = "共 \(items.count) 条（点击任意记录可校验原文引用）"

        if items.isEmpty {
            let empty = NSTextField(labelWithString: "当前筛选条件下暂无记录。可切换至「授权导入与隐私设置」导入授权目录数据。")
            empty.font = NSFont.systemFont(ofSize: 12)
            empty.textColor = .secondaryLabelColor
            timelineListStack.addArrangedSubview(empty)
            return
        }

        for item in items {
            let sourceName = CandidateMeta.prettySourceName(item.source)
            let rowTitle = "\(item.timestamp)   |   [\(sourceName)]   |   项目：\(item.project)   |   \(item.id)"
            let btn = NSButton(title: rowTitle, target: self, action: #selector(handleTimelineItemClicked(_:)))
            btn.identifier = NSUserInterfaceItemIdentifier(item.id)
            btn.bezelStyle = .recessed
            btn.alignment = .left
            btn.lineBreakMode = .byTruncatingMiddle
            btn.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            btn.toolTip = rowTitle
            btn.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
            btn.heightAnchor.constraint(greaterThanOrEqualToConstant: 24).isActive = true
            timelineListStack.addArrangedSubview(btn)
            btn.widthAnchor.constraint(equalTo: timelineListStack.widthAnchor).isActive = true
        }
    }

    // MARK: - Search & Rendering

    private func startSearchProgressUI(forceAI: Bool) {
        searchElapsedTimer?.invalidate()
        searchStartWallTime = CFAbsoluteTimeGetCurrent()
        searchActiveForceAI = forceAI
        searchSpinner.isHidden = false
        searchSpinner.startAnimation(nil)
        StudioCompanion.shared.setActivity(.working, label: forceAI ? "AI 深搜中…" : "正在检索记忆…")
        statusBadge.stringValue = forceAI ? "正在调用 AI 深搜... 0.0s" : "正在搜索... 0.0s"
        statusBadge.textColor = .systemBlue
        searchElapsedTimer = Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] _ in
            guard let self else { return }
            let elapsed = CFAbsoluteTimeGetCurrent() - self.searchStartWallTime
            let prefix = self.searchActiveForceAI ? "正在调用 AI 深搜..." : "正在搜索..."
            self.statusBadge.stringValue = String(format: "%@ %.1fs", prefix, elapsed)
        }
    }

    private func stopSearchProgressUI() {
        searchElapsedTimer?.invalidate()
        searchElapsedTimer = nil
        searchSpinner.stopAnimation(nil)
        searchSpinner.isHidden = true
    }

    /// 清空检索框时立即回到干净的默认引导状态，并废弃所有在途旧检索。
    private func resetSearchStateForEmptyQuery() {
        pendingSearch?.cancelSearch()
        pendingSearch = nil
        searchRequestSeq += 1
        stopSearchProgressUI()

        stopAISummaryProgressUI()
        aiSummaryRequestSeq += 1
        lastQuery = ""
        lastAskResponse = nil
        currentSelectedId = nil
        currentQuoteText = ""
        currentSourceFile = nil
        currentCwd = nil
        currentSessionId = nil
        currentSourceName = nil
        currentProjectName = nil
        currentTimestampStr = nil
        currentAISummaryMarkdown = ""
        collapsedCodeCandidates = []
        showAllCodeCandidates = false
        searchButton.isEnabled = true
        deepAISearchButton.isEnabled = true
        budgetNoticeLabel.stringValue = ""
        budgetNoticeLabel.isHidden = true
        showOriginalQuoteCheckbox.state = .off
        showOriginalQuoteCheckbox.isHidden = true
        aiSummaryButton.isEnabled = true

        renderIdleState()
        window?.contentView?.layoutSubtreeIfNeeded()
    }

    private func runSearch(query: String, selectedId: String?, forceAI: Bool = false) {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty && selectedId == nil {
            resetSearchStateForEmptyQuery()
            return
        }
        lastQuery = trimmed
        currentSelectedId = selectedId
        searchRequestSeq += 1
        let reqSeq = searchRequestSeq
        let reqDataVer = dataVersion
        let reqProject = selectedProject
        let startTime = CFAbsoluteTimeGetCurrent()

        if selectedId == nil {
            lastAskResponse = nil
            showAllCodeCandidates = false
        }

        // 不阻塞连续输入或切项目，旧请求回执会按序号自动丢弃
        startSearchProgressUI(forceAI: forceAI)

        let backend = PythonBridgeBackend(config: config)
        pendingSearch?.cancelSearch()
        pendingSearch = backend
        let proj = (selectedId == nil && reqProject != "全部项目") ? reqProject : nil
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let response = backend.search(query: trimmed, selectedId: selectedId, project: proj, forceAI: forceAI) { [weak self] line in
                guard line == "LOCAL_MISS" else { return }
                DispatchQueue.main.async {
                    guard let self, self.pendingSearch === backend else { return }
                    let elapsed = CFAbsoluteTimeGetCurrent() - self.searchStartWallTime
                    self.statusBadge.stringValue = String(format: "本地未命中，扩展检索中... %.1fs（按 Esc 取消）", elapsed)
                }
            }
            let elapsedMs = Int((CFAbsoluteTimeGetCurrent() - startTime) * 1000)
            DispatchQueue.main.async {
                guard let self,
                      reqSeq == self.searchRequestSeq,
                      reqDataVer == self.dataVersion,
                      (selectedId != nil || reqProject == self.selectedProject) else {
                    return
                }
                self.stopSearchProgressUI()
                self.searchButton.isEnabled = true
                self.deepAISearchButton.isEnabled = true
                self.pendingSearch = nil
                self.render(response: response, selectedId: selectedId)
                if !self.metaLabel.stringValue.isEmpty {
                    let timed = "\(self.metaLabel.stringValue)  |  耗时 \(elapsedMs) ms"
                    self.metaLabel.stringValue = timed
                    self.metaLabel.toolTip = timed
                }
            }
        }
    }

    private func renderIdleState() {
        statusBadge.stringValue = "就绪 · 离线模式"
        statusBadge.textColor = .systemBlue
        metaLabel.stringValue = "v\(Self.appVersionString) · 支持本地混合检索、文件历史版本、只读 MCP 共享与可选云归档"
        messageLabel.stringValue = """
        想找哪条记忆？

        输入关键词，或从时间线选择一条记录。选中来源后可以核对原文、复制引用或生成 AI 总结。
        """
        clearCandidates()
        candidatesScrollView.isHidden = true
        quotePreviewView.isHidden = true
        quoteViewModeSegmented.isHidden = true
        resultActionStack.isHidden = true
        resultCardBox.isHidden = true
        emptySourceCard.isHidden = false
        timelineBox.isHidden = true
    }

    @objc private func handleAddFirstSource() {
        openSettings(section: .sources)
    }

    private func render(response: BridgeResponse, selectedId: String?) {
        resultCardBox.isHidden = false
        emptySourceCard.isHidden = true
        let showTimeline = (UserDefaults.standard.object(forKey: "PDMShowBottomTimeline") as? Bool) ?? true
        timelineBox.isHidden = !showTimeline
        timelineInset.constant = showTimeline ? -146 : 0
        pairedWidth.isActive = false
        clearCandidates()
        currentQuoteText = ""
        currentSourceFile = response.sourceFile
        currentCwd = response.cwd
        currentSessionId = response.sessionId
        currentSourceName = response.source
        let hasFile = (currentSourceFile != nil && !currentSourceFile!.isEmpty)
        let hasQueryForAI = !lastQuery.isEmpty && (selectedId == nil)

        stopAISummaryProgressUI()
        aiSummaryRequestSeq += 1
        currentAISummaryMarkdown = ""
        showOriginalQuoteCheckbox.state = .off
        showOriginalQuoteCheckbox.isHidden = true
        copyQuoteButton.isHidden = true
        revealInFinderButton.isHidden = true
        openFileButton.isHidden = true
        moreFileActionsButton.isHidden = true
        aiSummaryButton.isHidden = true
        deepAISearchButton.isHidden = !hasQueryForAI
        jumpToReviewButton.isHidden = true
        backToCandidatesButton.isHidden = (lastAskResponse == nil)

        if let guardInfo = response.budgetGuard, guardInfo.intercepted {
            budgetNoticeLabel.stringValue = "⚠️ \(guardInfo.message)"
            budgetNoticeLabel.isHidden = false
        } else {
            budgetNoticeLabel.stringValue = ""
            budgetNoticeLabel.isHidden = true
        }

        switch response.normalizedStatus {
        case .ask:
            StudioCompanion.shared.finishActivity(success: true, label: "找到 \(response.ids.count) 条候选")
            lastAskResponse = response
            statusBadge.stringValue = "请选择来源 (ASK)"
            statusBadge.textColor = .systemOrange
            let validityHint = response.evidenceValid
                ? "未选择前不返回正文"
                : "检测到部分候选原始证据异常 · 请点选具体条目复核"
            metaLabel.stringValue = "命中 \(response.ids.count) 个候选 · \(validityHint)"
            let rawQuestion = response.question ?? "检测到多个来源，请选择要校验引用的来源与编号："
            if rawQuestion.count > 140 || response.displayCandidates.count > 6 {
                messageLabel.stringValue = "命中 \(response.displayCandidates.count) 条相关记录，已按「推荐对话 → AI 对话 → 文档 → 文件版本」智能归类，点选查看校验原文："
            } else {
                messageLabel.stringValue = rawQuestion
            }
            quotePreviewView.isHidden = true
            quoteViewModeSegmented.isHidden = true
            candidatesScrollView.isHidden = false
            resultActionStack.isHidden = !hasQueryForAI

            renderCategorizedCandidates(response.displayCandidates)
            candidatesScrollView.contentView.scroll(to: .zero)
            candidatesScrollView.reflectScrolledClipView(candidatesScrollView.contentView)

        case .foundValid:
            StudioCompanion.shared.finishActivity(success: true, label: "已核验原文")
            statusBadge.stringValue = "证据校验通过 (FOUND)"
            statusBadge.textColor = .systemGreen
            let idText = response.ids.first ?? selectedId ?? "-"
            let sourceText = CandidateMeta.prettySourceName(
                response.source ?? response.displayCandidates.first?.source ?? CandidateMeta.from(idString: idText).source
            )
            let projectText = response.project ?? response.displayCandidates.first?.project ?? "未归类项目"
            let timeText = response.timestamp ?? response.displayCandidates.first?.timestamp ?? "-"
            let fullMeta = "来源：\(sourceText)  |  项目：\(projectText)  |  时间：\(timeText)  |  编号：\(idText)  |  evidence_valid = true"
            metaLabel.stringValue = fullMeta
            metaLabel.toolTip = fullMeta
            messageLabel.stringValue = "已完成原始文件字节范围与 SHA-256 摘要校验，可安全引用原文："

            let quote = response.quote ?? ""
            currentQuoteText = quote
            currentProjectName = projectText
            currentTimestampStr = timeText
            quotePreviewView.setMarkdown(quote)
            if let ask = lastAskResponse, let selectedId, ask.ids.contains(selectedId) {
                pairedWidth.isActive = true
                renderCategorizedCandidates(ask.displayCandidates)
                candidatesScrollView.isHidden = false
            } else {
                candidatesScrollView.isHidden = true
            }
            quotePreviewView.isHidden = false
            quoteViewModeSegmented.isHidden = quote.isEmpty
            copyQuoteButton.isHidden = quote.isEmpty
            aiSummaryButton.isHidden = quote.isEmpty
            aiSummaryButton.isEnabled = !quote.isEmpty
            aiSummaryButton.title = "✨ AI 总结"
            revealInFinderButton.isHidden = !hasFile
            openFileButton.isHidden = !hasFile && (currentSessionId == nil)
            if (currentSourceName?.lowercased() == "codex") && (currentSessionId != nil && !currentSessionId!.isEmpty) {
                openFileButton.title = "在 Codex 中打开"
            } else {
                openFileButton.title = "打开文件"
            }
            moreFileActionsButton.isHidden = !hasFile && (currentCwd == nil)
            resultActionStack.isHidden = false

        case .evidenceInvalid:
            statusBadge.stringValue = "证据已失效 · 拒绝引用"
            statusBadge.textColor = .systemRed
            let idText = response.ids.first ?? selectedId ?? "-"
            metaLabel.stringValue = "编号：\(idText)  |  evidence_valid = false"
            messageLabel.stringValue = response.reason
                ?? "该记录的原文内容与登记的证据摘要不一致（可能已被修改或损坏），系统已拒绝展示正文引用。"
            quotePreviewView.setMarkdown("")
            candidatesScrollView.isHidden = true
            quotePreviewView.isHidden = true
            quoteViewModeSegmented.isHidden = true
            resultActionStack.isHidden = backToCandidatesButton.isHidden

        case .unknown:
            if let selectedId, !selectedId.isEmpty {
                statusBadge.stringValue = "证据已失效 · 拒绝引用 (UNKNOWN)"
                statusBadge.textColor = .systemRed
                metaLabel.stringValue = "编号：\(selectedId)  |  status = UNKNOWN  |  evidence_valid = false"
                messageLabel.stringValue = response.reason
                    ?? "所选条目（\(selectedId)）的原始证据校验未通过（原始证据文件可能已被修改、损坏或缺失），系统已拒绝引用正文。"
                quotePreviewView.setMarkdown("")
                candidatesScrollView.isHidden = true
                quotePreviewView.isHidden = true
                quoteViewModeSegmented.isHidden = true
                resultActionStack.isHidden = backToCandidatesButton.isHidden
            } else {
                statusBadge.stringValue = "未知 / 拒绝引用 (UNKNOWN)"
                statusBadge.textColor = .secondaryLabelColor
                metaLabel.stringValue = "status = UNKNOWN  |  evidence_valid = false"
                messageLabel.stringValue = response.reason
                    ?? "未找到与「\(lastQuery)」相关的可验证记录（记录不存在、未命中当前项目筛选或原始证据失效），系统拒绝猜测与引用。"
                quotePreviewView.setMarkdown("")
                candidatesScrollView.isHidden = true
                quotePreviewView.isHidden = true
                quoteViewModeSegmented.isHidden = true
                jumpToReviewButton.isHidden = !hasQueryForAI
                resultActionStack.isHidden = !hasQueryForAI
            }
            StudioCompanion.shared.finishActivity(success: false, label: "未找到确凿记录")

        case .error(let code):
            StudioCompanion.shared.finishActivity(success: false, label: "检索异常")
            statusBadge.stringValue = "后端调用异常 (\(code))"
            statusBadge.textColor = .systemRed
            metaLabel.stringValue = "bridge.py 执行失败"
            messageLabel.stringValue = response.reason ?? "后端返回未知状态：\(code)"
            quotePreviewView.setMarkdown("")
            candidatesScrollView.isHidden = true
            quotePreviewView.isHidden = true
            quoteViewModeSegmented.isHidden = true
            resultActionStack.isHidden = true
        }

        // 展示本次搜索实际使用的检索引擎（纯本地 / 本地 Ollama / 云端 DeepSeek / 预算降级）
        if let guardInfo = response.budgetGuard {
            if guardInfo.intercepted {
                applyEngineBadge(text: "本次检索：纯本地秒搜（预算超限已降级）", color: .systemOrange)
            } else if guardInfo.effectiveMode == "ollama" {
                let m = currentModelConfig.ollama.model
                applyEngineBadge(text: "本次检索：本地 Ollama（\(m)）", color: .systemBlue)
            } else if guardInfo.effectiveMode == "cloud" {
                let p = currentModelConfig.cloud.provider
                let m = currentModelConfig.cloud.model
                applyEngineBadge(text: "本次检索：云端 \(p)（\(m)）", color: .systemOrange)
            } else {
                applyEngineBadge(text: "本次检索：纯本地秒搜（无模型）", color: .systemGreen)
            }
        } else {
            applyEngineBadge(text: "本次检索：纯本地秒搜（无模型）", color: .systemGreen)
        }

        // 强制同步重算 NSBox 与外层视图布局
        resultStack.needsLayout = true
        resultCardBox.needsLayout = true
        searchTabContainer.needsLayout = true
        window?.contentView?.needsLayout = true
        window?.contentView?.layoutSubtreeIfNeeded()
    }

    private func inferCategory(for c: CandidateMeta) -> (category: String, recommended: Bool) {
        if let cat = c.category, !cat.isEmpty {
            return (cat, c.recommended ?? false)
        }
        let lowSrc = c.source.lowercased()
        let aiKeys = ["codex", "antigravity", "dsh", "claude", "claude_code", "kimi", "qwen", "chatgpt", "deepseek_export", "doubao", "cursor", "other_ai"]
        if aiKeys.contains(where: { lowSrc.contains($0) }) {
            let isSkillNoise = c.id.lowercased().contains(":skill:")
            return ("ai_chat", !isSkillNoise)
        }
        if lowSrc.contains("fileversion") || c.id.hasPrefix("FileVersion:") {
            return ("code_version", false)
        }
        return ("document", true)
    }

    private func makeCandidateSectionHeader(_ title: String, accent: NSColor = .secondaryLabelColor) -> NSView {
        let lbl = NSTextField(labelWithString: title)
        lbl.font = NSFont.systemFont(ofSize: 11.5, weight: .semibold)
        lbl.textColor = accent
        lbl.setContentCompressionResistancePriority(.init(1),for:.horizontal)
        lbl.toolTip = title
        lbl.lineBreakMode = .byTruncatingTail
        return lbl
    }

    private func renderCategorizedCandidates(_ all: [CandidateMeta]) {
        clearCandidates()
        collapsedCodeCandidates = []

        // 候选数较少（≤ 4 条）时直接平铺，保持极简
        if all.count <= 4 {
            for c in all {
                let btn = makeCandidateButton(candidate: c)
                candidatesStack.addArrangedSubview(btn)
                btn.widthAnchor.constraint(equalTo: candidatesStack.widthAnchor).isActive = true
            }
            return
        }

        var recommendedList: [CandidateMeta] = []
        var aiChatRest: [CandidateMeta] = []
        var docList: [CandidateMeta] = []
        var codeVersionList: [CandidateMeta] = []
        var seenRecommended = Set<String>()

        for c in all {
            let info = inferCategory(for: c)
            if info.recommended && recommendedList.count < 8 {
                recommendedList.append(c)
                seenRecommended.insert(c.id)
                continue
            }
            switch info.category {
            case "ai_chat":
                aiChatRest.append(c)
            case "code_version":
                codeVersionList.append(c)
            default:
                docList.append(c)
            }
        }

        func addSection(title: String, accent: NSColor, items: [CandidateMeta], cap: Int? = nil) {
            guard !items.isEmpty else { return }
            let header = makeCandidateSectionHeader(title, accent: accent)
            candidatesStack.addArrangedSubview(header)
            header.widthAnchor.constraint(equalTo: candidatesStack.widthAnchor).isActive = true
            let slice = cap.map { Array(items.prefix($0)) } ?? items
            for c in slice {
                let btn = makeCandidateButton(candidate: c)
                candidatesStack.addArrangedSubview(btn)
                btn.widthAnchor.constraint(equalTo: candidatesStack.widthAnchor).isActive = true
            }
        }

        addSection(
            title: "⭐ 推荐（优先展示 AI 对话与核心文档 · \(recommendedList.count) 条）",
            accent: .controlAccentColor,
            items: recommendedList
        )
        addSection(
            title: "💬 更多 AI 对话记录（\(aiChatRest.count) 条）",
            accent: .labelColor,
            items: aiChatRest,
            cap: 60
        )
        addSection(
            title: "📄 文档与笔记（\(docList.count) 条）",
            accent: .labelColor,
            items: docList,
            cap: 60
        )

        if !codeVersionList.isEmpty {
            collapsedCodeCandidates = codeVersionList
            let headerTitle = "🗂️ 代码与文件版本快照（\(codeVersionList.count) 条）"
            let header = makeCandidateSectionHeader(headerTitle, accent: .secondaryLabelColor)
            candidatesStack.addArrangedSubview(header)
            header.widthAnchor.constraint(equalTo: candidatesStack.widthAnchor).isActive = true

            let toggleTitle = showAllCodeCandidates
                ? "▾ 收起代码与文件版本快照（当前已展开）"
                : "▸ 点击展开查看全部 \(codeVersionList.count) 条代码与文件版本快照"
            let toggleBtn = NSButton(title: toggleTitle, target: self, action: #selector(handleToggleCodeCandidates))
            toggleBtn.bezelStyle = .recessed
            toggleBtn.controlSize = .small
            toggleBtn.lineBreakMode = .byTruncatingTail
            toggleBtn.setContentCompressionResistancePriority(.init(1),for:.horizontal)
            toggleBtn.font = NSFont.systemFont(ofSize: 11.5)
            toggleBtn.alignment = .left
            candidatesStack.addArrangedSubview(toggleBtn)
            toggleBtn.widthAnchor.constraint(equalTo: candidatesStack.widthAnchor).isActive = true

            if showAllCodeCandidates {
                for c in codeVersionList.prefix(120) {
                    let btn = makeCandidateButton(candidate: c)
                    candidatesStack.addArrangedSubview(btn)
                    btn.widthAnchor.constraint(equalTo: candidatesStack.widthAnchor).isActive = true
                }
            }
        }
    }

    private func stopAISummaryProgressUI() {
        aiSummaryTimer?.invalidate()
        aiSummaryTimer = nil
        aiSummarySpinner.stopAnimation(nil)
        aiSummarySpinner.isHidden = true
    }

    @objc private func handleSummarizeCurrentQuote() {
        guard !currentQuoteText.isEmpty else { return }
        aiSummaryRequestSeq += 1
        let reqSeq = aiSummaryRequestSeq
        let quoteSnapshot = currentQuoteText
        let srcSnapshot = currentSourceName
        let projSnapshot = currentProjectName
        let tsSnapshot = currentTimestampStr
        let fileSnapshot = currentSourceFile
        let provider = currentModelConfig.cloud.provider.isEmpty ? "deepseek" : currentModelConfig.cloud.provider
        let model = currentModelConfig.cloud.model.isEmpty ? "deepseek-chat" : currentModelConfig.cloud.model
        let baseUrl = currentModelConfig.cloud.baseUrl.isEmpty ? nil : currentModelConfig.cloud.baseUrl

        aiSummaryButton.isEnabled = false
        aiSummaryStartWallTime = CFAbsoluteTimeGetCurrent()
        aiSummarySpinner.isHidden = false
        aiSummarySpinner.startAnimation(nil)
        aiSummaryButton.title = "AI 总结中... 0.0s"
        aiSummaryTimer?.invalidate()
        aiSummaryTimer = Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] _ in
            guard let self else { return }
            let elapsed = CFAbsoluteTimeGetCurrent() - self.aiSummaryStartWallTime
            self.aiSummaryButton.title = String(format: "AI 总结中... %.1fs", elapsed)
        }

        let backend = PythonBridgeBackend(config: config)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.summarizeQuote(
                quote: quoteSnapshot,
                source: srcSnapshot,
                project: projSnapshot,
                timestamp: tsSnapshot,
                sourceFile: fileSnapshot,
                provider: provider,
                model: model,
                baseUrl: baseUrl
            )
            DispatchQueue.main.async {
                guard let self, reqSeq == self.aiSummaryRequestSeq else { return }
                self.stopAISummaryProgressUI()
                self.aiSummaryButton.isEnabled = true
                if resp.ok, let summary = resp.summary, !summary.isEmpty {
                    self.aiSummaryButton.title = "✨ 重新总结"
                    let modelTag = resp.modelLabel ?? provider.uppercased()
                    let summaryDoc = """
                    ### ✨ AI 大白话速览（\(modelTag) · 严格基于当前已核验原文）

                    \(summary)
                    """
                    self.currentAISummaryMarkdown = summaryDoc
                    self.showOriginalQuoteCheckbox.isHidden = false
                    self.showOriginalQuoteCheckbox.state = .off
                    self.quotePreviewView.setMarkdown(summaryDoc)
                    if let spend = resp.monthlySpendCny {
                        self.cachedMonthlySpendCny = spend
                        self.sampleAndRenderResourceMonitor(forceDiskRescan: false)
                    }
                } else {
                    self.aiSummaryButton.title = "✨ AI 总结"
                    let errMsg = resp.error ?? "AI 总结失败，请检查模型与密钥配置。"
                    self.budgetNoticeLabel.stringValue = "⚠️ \(errMsg)"
                    self.budgetNoticeLabel.isHidden = false
                }
            }
        }
    }

    @objc private func handleToggleShowOriginalQuote() {
        if showOriginalQuoteCheckbox.state == .on || currentAISummaryMarkdown.isEmpty {
            quotePreviewView.setMarkdown(currentQuoteText)
        } else {
            quotePreviewView.setMarkdown(currentAISummaryMarkdown)
        }
    }

    @objc private func handleToggleCodeCandidates() {
        showAllCodeCandidates.toggle()
        if let resp = lastAskResponse {
            renderCategorizedCandidates(resp.displayCandidates)
        }
    }

    private func makeCandidateButton(candidate: CandidateMeta) -> NSButton {
        let sourceLabel = CandidateMeta.prettySourceName(candidate.source)
        let titlePart = (candidate.title?.isEmpty == false) ? "《\(candidate.title!)》 · " : ""
        let title: String
        if let proj = candidate.project, let ts = candidate.timestamp {
            title = "[\(sourceLabel)]  \(titlePart)项目：\(proj)  ·  时间：\(ts)  ·  \(candidate.id)"
        } else {
            title = "[\(sourceLabel)]  \(titlePart)\(candidate.summary)"
        }
        let display = pairedWidth.isActive ? sourceLabel + "  ·  " + (candidate.title?.isEmpty == false ? candidate.title! : candidate.summary) : title
        let btn = NSButton(
            title: display,
            target: self,
            action: #selector(handleCandidateSelected(_:))
        )
        btn.identifier = NSUserInterfaceItemIdentifier(candidate.id)
        btn.bezelStyle = .rounded
        btn.alignment = .left
        btn.lineBreakMode = .byTruncatingMiddle
        btn.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        btn.toolTip = title
        if currentSelectedId == candidate.id { btn.bezelColor = StudioStyle.shared.accent }
        btn.font = NSFont.systemFont(ofSize: 12)
        btn.heightAnchor.constraint(greaterThanOrEqualToConstant: 30).isActive = true
        return btn
    }

    private func clearCandidates() {
        for view in candidatesStack.arrangedSubviews {
            candidatesStack.removeArrangedSubview(view)
            view.removeFromSuperview()
        }
    }

    private func showTransientNotice(_ text: String) {
        metaLabel.stringValue = text
    }

    private func toggleConfigPanel() {
        isConfigPanelVisible.toggle()
        bridgeConfigBox.isHidden = !isConfigPanelVisible
        toggleBridgeButton.title = isConfigPanelVisible ? "收起路径配置" : "路径配置"
    }

    // MARK: - Actions

    @objc private func handleSearchClicked() {
        runSearch(query: searchField.stringValue, selectedId: nil)
    }

    @objc private func handleQuickChipClicked(_ sender: NSButton) {
        let query = sender.identifier?.rawValue ?? sender.title
        searchField.stringValue = query
        runSearch(query: query, selectedId: nil)
    }

    @objc private func handleProjectPopupChanged() {
        selectedProject = projectPopup.titleOfSelectedItem ?? "全部项目"
        updateProjectControls(projects: availableProjects)
        refreshTimelineAndProjects()
        if !lastQuery.isEmpty {
            runSearch(query: lastQuery, selectedId: nil)
        }
    }

    @objc private func handleProjectChipClicked(_ sender: NSButton) {
        selectedProject = sender.title
        updateProjectControls(projects: availableProjects)
        refreshTimelineAndProjects()
        if !lastQuery.isEmpty {
            runSearch(query: lastQuery, selectedId: nil)
        }
    }

    @objc private func handleRefreshTimeline() {
        refreshTimelineAndProjects()
    }

    @objc private func handleToggleTimelineOrder() {
        timelineOrder = (timelineOrder == "desc") ? "asc" : "desc"
        timelineOrderButton.title = (timelineOrder == "desc") ? "倒序 ↓" : "正序 ↑"
        refreshTimelineAndProjects()
    }

    @objc private func handleTimelineItemClicked(_ sender: NSButton) {
        guard let selectedId = sender.identifier?.rawValue, !selectedId.isEmpty else { return }
        runSearch(query: lastQuery, selectedId: selectedId)
    }

    @objc private func handleCandidateSelected(_ sender: NSButton) {
        guard let selectedId = sender.identifier?.rawValue, !selectedId.isEmpty else { return }
        runSearch(query: lastQuery, selectedId: selectedId)
    }

    @objc private func handleQuoteViewModeChanged() {
        quotePreviewView.setPreviewMode(quoteViewModeSegmented.selectedSegment == 0)
    }

    @objc private func handleCopyQuote() {
        guard !currentQuoteText.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(currentQuoteText, forType: .string)
        showTransientNotice("已复制原文引用到剪贴板")
    }

    @objc private func handleRevealInFinder() {
        guard let path = currentSourceFile, !path.isEmpty else { return }
        let url = URL(fileURLWithPath: path)
        if FileManager.default.fileExists(atPath: path) {
            NSWorkspace.shared.activateFileViewerSelecting([url])
        } else {
            showTransientNotice("原始文件不存在：\(path)")
        }
    }

    @objc private func handleOpenSourceFile() {
        // Codex 会话优先尝试 codex://threads/<session_id> 跳转 Codex 桌面端对应对话
        if let src = currentSourceName?.lowercased(), src == "codex",
           let sid = currentSessionId, !sid.isEmpty,
           let deepLink = URL(string: "codex://threads/\(sid)"),
           NSWorkspace.shared.open(deepLink) {
            return
        }
        guard let path = currentSourceFile, !path.isEmpty else { return }
        let url = URL(fileURLWithPath: path)
        if FileManager.default.fileExists(atPath: path) {
            NSWorkspace.shared.open(url)
        } else {
            showTransientNotice("原始文件不存在：\(path)")
        }
    }

    @objc private func handleShowMoreFileActions(_ sender: NSButton) {
        let menu = NSMenu(title: "文件操作")

        if let path = currentSourceFile, !path.isEmpty, FileManager.default.fileExists(atPath: path) {
            let fileURL = URL(fileURLWithPath: path)

            let openItem = NSMenuItem(title: "用默认应用打开原文件", action: #selector(handleOpenRawFileOnly), keyEquivalent: "")
            openItem.target = self
            menu.addItem(openItem)

            // 打开方式子菜单（仿 Finder 右键）
            let openWithItem = NSMenuItem(title: "打开方式", action: nil, keyEquivalent: "")
            let subMenu = NSMenu(title: "打开方式")
            let apps = NSWorkspace.shared.urlsForApplications(toOpen: fileURL)
            if apps.isEmpty {
                let empty = NSMenuItem(title: "无可用应用", action: nil, keyEquivalent: "")
                empty.isEnabled = false
                subMenu.addItem(empty)
            } else {
                for appURL in apps.prefix(10) {
                    let appName = appURL.deletingPathExtension().lastPathComponent
                    let item = NSMenuItem(title: appName, action: #selector(handleOpenWithApp(_:)), keyEquivalent: "")
                    item.target = self
                    item.representedObject = appURL
                    subMenu.addItem(item)
                }
            }
            openWithItem.submenu = subMenu
            menu.addItem(openWithItem)

            menu.addItem(.separator())

            let copyPathItem = NSMenuItem(title: "复制文件路径", action: #selector(handleCopyFilePath), keyEquivalent: "")
            copyPathItem.target = self
            menu.addItem(copyPathItem)

            let revealItem = NSMenuItem(title: "在 Finder 中显示", action: #selector(handleRevealInFinder), keyEquivalent: "")
            revealItem.target = self
            menu.addItem(revealItem)
        }

        let folderPath = (currentCwd?.isEmpty == false ? currentCwd : (currentSourceFile.map { URL(fileURLWithPath: $0).deletingLastPathComponent().path }))
        if let folder = folderPath, FileManager.default.fileExists(atPath: folder) {
            let openDirItem = NSMenuItem(title: "打开所属项目文件夹", action: #selector(handleOpenProjectFolder), keyEquivalent: "")
            openDirItem.target = self
            menu.addItem(openDirItem)
        }

        if let sid = currentSessionId, !sid.isEmpty {
            let codexItem = NSMenuItem(title: "在 Codex 中打开对话", action: #selector(handleOpenInCodex), keyEquivalent: "")
            codexItem.target = self
            menu.addItem(codexItem)
        }

        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.height + 4), in: sender)
    }

    @objc private func handleOpenRawFileOnly() {
        guard let path = currentSourceFile, FileManager.default.fileExists(atPath: path) else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: path))
    }

    @objc private func handleOpenWithApp(_ sender: NSMenuItem) {
        guard let appURL = sender.representedObject as? URL,
              let path = currentSourceFile, FileManager.default.fileExists(atPath: path) else { return }
        let fileURL = URL(fileURLWithPath: path)
        let cfg = NSWorkspace.OpenConfiguration()
        NSWorkspace.shared.open([fileURL], withApplicationAt: appURL, configuration: cfg, completionHandler: nil)
    }

    @objc private func handleCopyFilePath() {
        guard let path = currentSourceFile, !path.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(path, forType: .string)
        showTransientNotice("已复制文件路径：\(path)")
    }

    @objc private func handleOpenProjectFolder() {
        let folder = (currentCwd?.isEmpty == false ? currentCwd : currentSourceFile.map { URL(fileURLWithPath: $0).deletingLastPathComponent().path })
        guard let folder, FileManager.default.fileExists(atPath: folder) else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: folder))
    }

    @objc private func handleOpenInCodex() {
        guard let sid = currentSessionId, !sid.isEmpty,
              let url = URL(string: "codex://threads/\(sid)") else { return }
        NSWorkspace.shared.open(url)
    }

    @objc private func handleJumpToSmartReviewFromSearch() {
        let q = lastQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return }
        switchTab(index: 1)
        smartReviewView.startHomeReview(q, days: 30)
    }

    @objc private func handleDeepAISearch() {
        let q = searchField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let queryToRun = q.isEmpty ? lastQuery : q
        guard !queryToRun.isEmpty else { return }
        runSearch(query: queryToRun, selectedId: nil, forceAI: true)
    }

    @objc private func handleBackToCandidates() {
        guard let ask = lastAskResponse else { return }
        currentSelectedId = nil
        render(response: ask, selectedId: nil)
    }

    @objc private func handleOpenEvidenceDirClicked() {
        revealEvidenceDirectory()
    }

    @objc private func handleToggleConfigPanel() {
        toggleConfigPanel()
    }

    @objc private func handleBrowseBridge() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.prompt = "选择 bridge.py"
        if panel.runModal() == .OK, let url = panel.url {
            bridgePathField.stringValue = url.path
        }
    }

    @objc private func handleBrowseDB() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.prompt = "选择本地 SQLite 库文件"
        if panel.runModal() == .OK, let url = panel.url {
            dbPathField.stringValue = url.path
        }
    }

    @objc private func handleSaveBridgeConfig() {
        let py = pythonPathField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let br = bridgePathField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let db = dbPathField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)

        config.pythonPath = py.isEmpty ? BridgeConfig.detectDefaultPythonPath() : py
        config.bridgeScriptPath = br.isEmpty ? BridgeConfig.bundledBridgeScriptPath() : br
        config.databasePath = db.isEmpty ? BridgeConfig.defaultDatabasePath() : db
        config.save()
        refreshConfigUI()
        smartReviewView.updateBridgeConfig(config)
        fileHistoryView.updateBridgeConfig(config)
        importSettingsView.updateBridgeConfig(config)
        modelBudgetSettingsView.updateBridgeConfig(config)
        mcpSettingsView.updateBridgeConfig(config)
        cloudArchiveView.updateBridgeConfig(config)
        onConfigChanged?(config)
        bootstrapDatabaseInBackground()
        showTransientNotice("已更新真实后端路径配置")
    }

    @objc private func handleRestoreDefaults() {
        config = BridgeConfig.resetSavedToBundledDefaults()
        refreshConfigUI()
        smartReviewView.updateBridgeConfig(config)
        fileHistoryView.updateBridgeConfig(config)
        importSettingsView.updateBridgeConfig(config)
        modelBudgetSettingsView.updateBridgeConfig(config)
        mcpSettingsView.updateBridgeConfig(config)
        cloudArchiveView.updateBridgeConfig(config)
        onConfigChanged?(config)
        bootstrapDatabaseInBackground()
        showTransientNotice("已恢复默认包内 bridge.py 与数据目录")
    }

    @objc private func handleQuitClicked() {
        NSApp.terminate(nil)
    }

    // MARK: - NSTextFieldDelegate & NSWindowDelegate

    public func controlTextDidChange(_ obj: Notification) {
        guard let control = obj.object as? NSTextField, control === searchField else { return }
        if control.stringValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            resetSearchStateForEmptyQuery()
        }
    }

    public func control(_ control: NSControl, textView: NSTextView, doCommandBy commandSelector: Selector) -> Bool {
        if commandSelector == #selector(NSResponder.cancelOperation(_:)), let active = pendingSearch {
            searchRequestSeq += 1
            pendingSearch = nil
            active.cancelSearch()
            renderIdleState()
            statusBadge.stringValue = "检索已取消"
            return true
        }
        if commandSelector == #selector(NSResponder.insertNewline(_:)) {
            handleSearchClicked()
            return true
        }
        return false
    }

    public func windowShouldClose(_ sender: NSWindow) -> Bool {
        stopResourceMonitoring()
        StudioCompanion.shared.windowVisible = false
        fileHistoryView.clearSelectionAndPreview()
        sender.orderOut(nil)
        return false
    }

    public func windowDidMiniaturize(_ notification: Notification) {
        stopResourceMonitoring()
        StudioCompanion.shared.windowVisible = false
    }

    public func windowDidDeminiaturize(_ notification: Notification) {
        StudioCompanion.shared.windowVisible = true
        startResourceMonitoring()
    }

    // MARK: - 标题栏常驻实时资源监控（零子进程，纯 Mach/POSIX 轻量采样）

    private func setupTitlebarResourceMonitor() {
        guard let window else { return }
        let accessory = NSTitlebarAccessoryViewController()
        accessory.layoutAttribute = .trailing

        let container = NSView(frame: NSRect(x: 0, y: 0, width: 420, height: 28))
        let pill = NSView()
        pill.translatesAutoresizingMaskIntoConstraints = false
        pill.wantsLayer = true
        pill.layer?.cornerRadius = 10
        setLayerBackground(pill, color: PDMDesign.accentTint.withAlphaComponent(0.08))
        pill.layer?.borderWidth = 0.5
        setLayerBorder(pill, color: PDMDesign.line)
        self.resourceMonitorPill = pill

        resourceMonitorLabel.translatesAutoresizingMaskIntoConstraints = false
        resourceMonitorLabel.font = NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .medium)
        resourceMonitorLabel.textColor = .secondaryLabelColor
        resourceMonitorLabel.lineBreakMode = .byTruncatingTail
        resourceMonitorLabel.alignment = .right
        resourceMonitorLabel.maximumNumberOfLines = 1
        resourceMonitorLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        pill.addSubview(resourceMonitorLabel)
        container.addSubview(pill)
        NSLayoutConstraint.activate([
            pill.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -10),
            pill.leadingAnchor.constraint(greaterThanOrEqualTo: container.leadingAnchor, constant: 4),
            pill.centerYAnchor.constraint(equalTo: container.centerYAnchor),
            pill.heightAnchor.constraint(equalToConstant: 20),
            pill.widthAnchor.constraint(greaterThanOrEqualToConstant: 220),

            resourceMonitorLabel.leadingAnchor.constraint(equalTo: pill.leadingAnchor, constant: 8),
            resourceMonitorLabel.trailingAnchor.constraint(equalTo: pill.trailingAnchor, constant: -8),
            resourceMonitorLabel.centerYAnchor.constraint(equalTo: pill.centerYAnchor),
        ])

        accessory.view = container
        window.addTitlebarAccessoryViewController(accessory)
    }

    private func startResourceMonitoring() {
        sampleAndRenderResourceMonitor(forceDiskRescan: true)
        guard resourceMonitorTimer == nil else { return }
        let timer = Timer(timeInterval: 3.0, repeats: true) { [weak self] _ in
            self?.sampleAndRenderResourceMonitor(forceDiskRescan: false)
        }
        RunLoop.main.add(timer, forMode: .common)
        resourceMonitorTimer = timer
    }

    private func stopResourceMonitoring() {
        resourceMonitorTimer?.invalidate()
        resourceMonitorTimer = nil
    }

    private func sampleAndRenderResourceMonitor(forceDiskRescan: Bool) {
        let now = CFAbsoluteTimeGetCurrent()
        let cpuPct = sampleProcessCPUPercent(now: now)
        let memMB = samplePhysicalMemoryMB()

        if forceDiskRescan || (now - lastDiskScanWallTime) >= 30.0 {
            lastDiskScanWallTime = now
            let dataDir = URL(fileURLWithPath: config.databasePath).deletingLastPathComponent()
            DispatchQueue.global(qos: .utility).async { [weak self] in
                let bytes = Self.directoryByteSize(at: dataDir)
                DispatchQueue.main.async {
                    guard let self else { return }
                    self.cachedDiskBytes = bytes
                    self.renderResourceMonitorText(cpuPct: cpuPct, memMB: memMB)
                }
            }
        }
        renderResourceMonitorText(cpuPct: cpuPct, memMB: memMB)
    }

    private func renderResourceMonitorText(cpuPct: Double, memMB: Double) {
        let cpuStr = String(format: "%.1f%%", cpuPct)
        let memStr = String(format: "%.0f MB", memMB)
        let diskStr = Self.formatCompactBytes(cachedDiskBytes)
        let costStr = String(format: "¥%.2f", cachedMonthlySpendCny)

        let narrowWin = (window?.frame.width ?? 1200) < 980
        resourceMonitorLabel.stringValue = narrowWin
            ? "CPU \(cpuStr) · \(memStr) · \(costStr)"
            : "CPU \(cpuStr) · 内存 \(memStr) · 磁盘 \(diskStr) · 本月 \(costStr)"

        let withinTarget = (cpuPct < 5.0 && memMB < 500.0)
        resourceMonitorLabel.textColor = withinTarget ? .secondaryLabelColor : .systemOrange
        if let resourceMonitorPill {
            setLayerBackground(
                resourceMonitorPill,
                color: withinTarget
                    ? NSColor.systemGreen.withAlphaComponent(0.09)
                    : NSColor.systemOrange.withAlphaComponent(0.14)
            )
        }

        let statusText = (cpuPct < 1.0 && memMB < 500.0) ? "空闲达标" : (withinTarget ? "正常运行" : "偏高")
        resourceMonitorLabel.toolTip = """
        个人数字记忆 · 实时资源监控（每 3 秒轻量采样，隐藏窗口自动暂停）
        • 进程 CPU：\(cpuStr)（空闲目标 < 1%）
        • 物理内存：\(memStr)（常驻目标 < 500 MB）
        • 本地数据占用：\(diskStr)（数据库与版本热仓）
        • 本月云端费用：\(costStr)
        • 当前状态：\(statusText)
        """
    }

    private func sampleProcessCPUPercent(now: CFAbsoluteTime) -> Double {
        var usage = rusage()
        guard getrusage(RUSAGE_SELF, &usage) == 0 else { return 0.0 }
        let userSec = Double(usage.ru_utime.tv_sec) + Double(usage.ru_utime.tv_usec) / 1_000_000.0
        let sysSec = Double(usage.ru_stime.tv_sec) + Double(usage.ru_stime.tv_usec) / 1_000_000.0
        let totalCpu = userSec + sysSec
        defer {
            lastCpuSeconds = totalCpu
            lastCpuSampleWallTime = now
        }
        guard lastCpuSampleWallTime > 0 else { return 0.0 }
        let dt = now - lastCpuSampleWallTime
        guard dt > 0.05 else { return 0.0 }
        let deltaCpu = max(0.0, totalCpu - lastCpuSeconds)
        return min(999.9, (deltaCpu / dt) * 100.0)
    }

    private func samplePhysicalMemoryMB() -> Double {
        var vmInfo = task_vm_info_data_t()
        var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.stride / MemoryLayout<natural_t>.stride)
        let kr: kern_return_t = withUnsafeMutablePointer(to: &vmInfo) { ptr in
            ptr.withMemoryRebound(to: integer_t.self, capacity: Int(count)) { intPtr in
                task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), intPtr, &count)
            }
        }
        if kr == KERN_SUCCESS {
            return Double(vmInfo.phys_footprint) / (1024.0 * 1024.0)
        }
        return 0.0
    }

    private static func directoryByteSize(at dir: URL) -> UInt64 {
        let fm = FileManager.default
        guard let enumerator = fm.enumerator(
            at: dir,
            includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey],
            options: [.skipsHiddenFiles]
        ) else { return 0 }
        var total: UInt64 = 0
        for case let fileURL as URL in enumerator {
            if let values = try? fileURL.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey]),
               values.isRegularFile == true,
               let sz = values.fileSize, sz > 0 {
                total += UInt64(sz)
            }
        }
        return total
    }

    private static func formatCompactBytes(_ bytes: UInt64) -> String {
        if bytes < 1024 { return "\(bytes) B" }
        let kb = Double(bytes) / 1024.0
        if kb < 1024.0 { return String(format: "%.0f KB", kb) }
        let mb = kb / 1024.0
        if mb < 1024.0 { return String(format: "%.1f MB", mb) }
        return String(format: "%.2f GB", mb / 1024.0)
    }

    /// 统一 AppKit 卡片的纸面、内描边与轻浮雕阴影。只调整 NSBox 本身，保留系统 contentView。
    private func configureCard(
        _ box: NSBox,
        fill: NSColor,
        radius: CGFloat,
        shadowOpacity: Float
    ) {
        box.boxType = .custom
        box.cornerRadius = radius
        box.borderWidth = 0.8
        box.borderColor = PDMDesign.line
        box.fillColor = fill
        box.wantsLayer = true
        box.layer?.masksToBounds = false
        setLayerShadow(box, color: PDMDesign.cardShadow)
        box.layer?.shadowOpacity = shadowOpacity
        box.layer?.shadowRadius = 12
        box.layer?.shadowOffset = CGSize(width: 0, height: 3)
    }
    private func performThemeDrawingAppearance(of view: NSView? = nil, _ body: () -> Void) {
        let appearance = view?.effectiveAppearance ?? window?.effectiveAppearance
        if let appearance {
            appearance.performAsCurrentDrawingAppearance(body)
        } else {
            body()
        }
    }

    private func setWindowBackground(_ color: NSColor) {
        guard let window else { return }
        performThemeDrawingAppearance {
            window.backgroundColor = color
        }
    }

    private func setLayerBackground(_ view: NSView, color: NSColor) {
        view.wantsLayer = true
        performThemeDrawingAppearance(of: view) {
            view.layer?.backgroundColor = color.cgColor
        }
    }

    private func setLayerBorder(_ view: NSView, color: NSColor) {
        view.wantsLayer = true
        performThemeDrawingAppearance(of: view) {
            view.layer?.borderColor = color.cgColor
        }
    }

    private func setLayerShadow(_ view: NSView, color: NSColor) {
        view.wantsLayer = true
        performThemeDrawingAppearance(of: view) {
            view.layer?.shadowColor = color.cgColor
        }
    }
}

private final class PDMThemeContentView: NSView {
    var onEffectiveAppearanceChanged: (() -> Void)?

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        onEffectiveAppearanceChanged?()
    }
}

private final class FlippedContainerView: NSView {
    override var isFlipped: Bool { true }
}
