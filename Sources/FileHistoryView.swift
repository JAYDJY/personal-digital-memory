import SwiftUI
import AppKit
import CoreServices
import Foundation
import Quartz
import CryptoKit

/// M4 WPS 风格「文件历史」原生 AppKit 视图：
/// - 顶部区：授权监听目录管理（添加/移除目录、排除目录、「立即扫描捕获新版本」、版本库状态 Restic/local_cas 与已追踪文件数）
/// - 左侧列表：已追踪文件列表（文件名、所属项目、版本数、最新时间、缺口提示）
/// - 右侧上方：选中文件的 A->B->C 版本时间线（版本号、时间戳、文件大小、SHA-256 缩略、gap_detected 醒目橙色提示）
/// - 右侧下方：版本预览 / 两版对比视图（支持文本/Word 行级高亮与 Excel 单元格变更高亮）+ 操作栏（另存为恢复、恢复到此版本先自动备份当前稿、在 Finder 中显示）
public final class FileHistoryView: NSView {
    private var bridgeConfig: BridgeConfig
    private var watchConfig = WatchConfig()
    private var repoStatus = VersionRepoStatus()
    private var files: [VersionedFileItem] = []
    private var filesTotal: Int = 0
    private var untrackedCount: Int = 0
    private var activeOnlyFilter: Bool = true
    private var filesOffset: Int = 0
    private let pageSize: Int = 100
    private var selectedFilePath: String?
    private var versions: [FileVersionItem] = []
    private var versionsTotal: Int = 0
    private var versionsOffset: Int = 0
    private var selectedVersionId: String?
    private var currentPreview: FileVersionPreviewResponse?
    // Small, immutable text previews. Quick Look files still belong to the existing session.
    private var recentText: [(id: String, snapshot: String, value: FileVersionPreviewResponse)] = []
    private var currentDiff: FileVersionDiffResponse?
    private var pendingSelectFilePath: String?
    private var pendingSelectVersionId: String?
    private var reloadRequestSeq: Int = 0
    private var versionsRequestSeq: Int = 0
    private var previewRequestSeq: Int = 0
    private var diffRequestSeq: Int = 0
    private var themeObserver: NSObjectProtocol?

    // M7-2 原生 macOS FSEvents 递归目录监听：一个流覆盖整个目录树，内存预筛后缀/黑名单/锁文件，空闲零 CPU
    private var fsEventStream: FSEventStreamRef?
    private var watchedRoots: [String: UInt64] = [:]
    private let fsEventQueue = DispatchQueue(label: "com.titan.pdm.fsevents", qos: .utility)
    private var pendingChangedPaths: Set<String> = []
    private let pendingPathsLock = NSLock()
    private var autoScanWorkItem: DispatchWorkItem?
    private var isAutoScanning: Bool = false

    // 顶部区控件
    private let topCardBox = NSBox()
    private let repoStatusBadge = NSTextField(labelWithString: "")
    private let trackedSummaryLabel = NSTextField(labelWithString: "")
    private let watchStatusDot = NSTextField(labelWithString: "●")
    private let fileSearchField = NSSearchField()
    private var activeFileSearchQuery: String = ""
    private let scanNowButton = NSButton(title: "立即扫描捕获新版本", target: nil, action: nil)
    private let refreshButton = NSButton(title: "刷新", target: nil, action: nil)

    // M7-2 一键快捷勾选条（桌面 / 文稿 / 代码后缀开关 / 单文件大小上限 + 实时建档进度）
    private let quickDesktopCheck = NSButton(checkboxWithTitle: "桌面 (Desktop)", target: nil, action: nil)
    private let quickDocumentsCheck = NSButton(checkboxWithTitle: "文稿 (Documents)", target: nil, action: nil)
    private let quickWeChatDocsCheck = NSButton(checkboxWithTitle: "微信接收文档", target: nil, action: nil)
    private let includeCodeCheck = NSButton(checkboxWithTitle: "包含代码文件", target: nil, action: nil)
    private let maxFileSizePopup = NSPopUpButton()
    private let maxSizeOptionsMb: [Int] = [10, 20, 50, 100, 200]
    private let syncSpinner = NSProgressIndicator()
    private let syncProgressLabel = NSTextField(labelWithString: "")
    private let pauseSyncButton = NSButton(title: "暂停建档", target: nil, action: nil)
    private var isBatchSyncRunning: Bool = false
    private var shouldStopBatchSync: Bool = false
    private var batchCapturedTotal: Int = 0

    private let watchDirPopup = NSPopUpButton()
    private let addWatchDirButton = NSButton(title: "+ 添加目录…", target: nil, action: nil)
    private let removeWatchDirButton = NSButton(title: "移除当前", target: nil, action: nil)
    private let addExcludeDirButton = NSButton(title: "+ 排除目录…", target: nil, action: nil)
    private let excludeCountLabel = NSTextField(labelWithString: "")
    private let pruneUntrackedButton = NSButton(title: "清理未追踪记录", target: nil, action: nil)
    private let statusBannerLabel = NSTextField(labelWithString: "")

    // 左侧：已追踪文件列表（支持切换「当前开启范围 / 全部历史记录」）
    private let leftPaneBox = NSBox()
    private let filesFilterPopup = NSPopUpButton()
    private let filesCountLabel = NSTextField(labelWithString: "")
    private let filesScrollView = NSScrollView()
    private let filesListStack = NSStackView()
    private let filesPrevButton = NSButton(title: "上一页", target: nil, action: nil)
    private let filesPageLabel = NSTextField(labelWithString: "1/1")
    private let filesNextButton = NSButton(title: "下一页", target: nil, action: nil)

    // 右侧上方：版本时间线
    private let timelinePaneBox = NSBox()
    private let timelineHeaderLabel = NSTextField(labelWithString: "版本时间线（A → B → C）")
    private let diffFromPopup = NSPopUpButton()
    private let diffToPopup = NSPopUpButton()
    private let compareButton = NSButton(title: "对比两版", target: nil, action: nil)
    private let versionsScrollView = NSScrollView()
    private let versionsListStack = NSStackView()
    private let versionsPrevButton = NSButton(title: "上一页", target: nil, action: nil)
    private let versionsPageLabel = NSTextField(labelWithString: "1/1")
    private let versionsNextButton = NSButton(title: "下一页", target: nil, action: nil)

    // 右侧下方：预览/对比 + 操作栏
    private let detailPaneBox = NSBox()
    private let detailModeSegmented = NSSegmentedControl(
        labels: ["原版预览", "纯文本", "两版对比"],
        trackingMode: .selectOne,
        target: nil,
        action: nil
    )
    private let detailSummaryLabel = NSTextField(labelWithString: "")
    private let quickLookView = QLPreviewView(frame: .zero, style: .normal)
    private let paired = NSHostingView(rootView:PairedChanges(rows:[]))
    private let sideBySide = NSButton(checkboxWithTitle:"并排",target:nil,action:nil)
    private let detailScrollView = NSScrollView()
    private let detailTextView = NSTextView()
    private let saveAsRestoreButton = NSButton(title: "另存为恢复…", target: nil, action: nil)
    private let overwriteRestoreButton = NSButton(title: "恢复到此版本（先自动备份当前稿）", target: nil, action: nil)
    private let revealInFinderButton = NSButton(title: "在 Finder 中显示", target: nil, action: nil)

    public var onVersionDataMutated: (() -> Void)?

    public init(bridgeConfig: BridgeConfig) {
        self.bridgeConfig = bridgeConfig
        super.init(frame: .zero)
        setupUI()
        installThemeObserver()
        renderEmptyState()
        applyThemeAndAppearance()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    deinit {
        if let themeObserver { NotificationCenter.default.removeObserver(themeObserver) }
        stopAutoWatchers()
        cleanupPreviewCache()
    }

    public override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        applyThemeAndAppearance()
    }

    public override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window != nil { applyThemeAndAppearance() }
    }

    private func installThemeObserver() {
        themeObserver = NotificationCenter.default.addObserver(
            forName: Notification.Name("PDMThemeDidChange"), object: nil, queue: .main
        ) { [weak self] _ in self?.applyThemeAndAppearance() }
    }

    private func applySecondaryButtonStyle(_ button: NSButton?, alignment: NSTextAlignment = .center) {
        guard let button else { return }
        let title = button.title
        let font = button.font ?? NSFont.systemFont(ofSize: NSFont.systemFontSize)
        let paragraph = NSMutableParagraphStyle()
        paragraph.alignment = alignment
        let effectiveAppearance = self.effectiveAppearance
        effectiveAppearance.performAsCurrentDrawingAppearance {
            let isDark = effectiveAppearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
            let fg = isDark
                ? NSColor(calibratedWhite: 0.93, alpha: button.isEnabled ? 1.0 : 0.42)
                : NSColor(calibratedWhite: 0.14, alpha: button.isEnabled ? 1.0 : 0.42)
            button.isBordered = false
            button.wantsLayer = true
            button.bezelColor = PDMDesign.mutedFill
            button.layer?.backgroundColor = PDMDesign.mutedFill.cgColor
            button.layer?.cornerRadius = 8
            button.layer?.masksToBounds = true
            button.layer?.borderWidth = 0.8
            button.layer?.borderColor = PDMDesign.line.cgColor
            button.contentTintColor = fg
            button.attributedTitle = NSAttributedString(
                string: title,
                attributes: [
                    .foregroundColor: fg,
                    .font: font,
                    .paragraphStyle: paragraph
                ]
            )
        }
    }

    private func applyThemeAndAppearance() {
        window?.appearance = StudioStyle.shared.appearance
        setLayerBackgroundColor(self, color: PDMDesign.canvas)
        applyStudioStyle(StudioStyle.shared)
        detailTextView.backgroundColor = PDMDesign.surface
        detailTextView.textColor = .labelColor
        renderTopBar()
        renderFileList()
        renderVersionTimeline()
        renderDetailContent()
    }

    public func selectFileAndVersionAfterReload(filePath: String, versionId: String?) {
        pendingSelectFilePath = Self.canonicalPath(filePath)
        pendingSelectVersionId = versionId
        reloadFromBackend()
    }

    public func invalidateStalePreview() {
        clearSelectionAndPreview()
        reloadFromBackend()
    }

    public func clearSelectionAndPreview() {
        versionsRequestSeq += 1
        previewRequestSeq += 1
        diffRequestSeq += 1
        selectedFilePath = nil
        versions = []
        versionsTotal = 0
        versionsOffset = 0
        selectedVersionId = nil
        currentPreview = nil
        currentDiff = nil
        quickLookView?.previewItem = nil
        quickLookView?.isHidden = true
        detailScrollView.isHidden = false
        detailSummaryLabel.stringValue = ""
        paired.isHidden = true
        sideBySide.isHidden = true
        detailTextView.textStorage?.setAttributedString(NSAttributedString(string: ""))
        cleanupPreviewCache()
        renderVersionTimeline()
        updateActionButtonsState()
    }

    public func cleanupPreviewCache() {
        recentText.removeAll()
        quickLookView?.previewItem = nil
        PythonBridgeBackend.clearPreviews()
    }

    public func updateBridgeConfig(_ newConfig: BridgeConfig) {
        clearSelectionAndPreview()
        self.bridgeConfig = newConfig
        reloadFromBackend()
    }

    public func reloadFromBackend() {
        reloadFromBackend(refreshingPath: nil)
    }

    private func reloadFromBackend(refreshingPath: String?) {
        reloadRequestSeq += 1
        let reqSeq = reloadRequestSeq
        let backend = PythonBridgeBackend(config: bridgeConfig)
        let fOffset = filesOffset
        let pSize = pageSize
        let activeOnly = activeOnlyFilter
        let targetPath = pendingSelectFilePath
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let watchResp = backend.getWatchConfig()
            var filesResp = backend.listVersionedFiles(limit: pSize, offset: fOffset, activeOnly: activeOnly)
            var switchedToAllHistory = false
            var resolvedOffset = fOffset
            var targetMissingNotice: String?

            if let targetPath, !targetPath.isEmpty {
                let inCurrent = filesResp.ok && filesResp.files.contains(where: { Self.canonicalPath($0.filePath) == targetPath })
                if !inCurrent {
                    let allResp = backend.listVersionedFiles(limit: 2000, offset: 0, activeOnly: false)
                    if allResp.ok, let idx = allResp.files.firstIndex(where: { Self.canonicalPath($0.filePath) == targetPath }) {
                        switchedToAllHistory = activeOnly
                        let pageStart = (idx / pSize) * pSize
                        resolvedOffset = pageStart
                        let slice = Array(allResp.files[pageStart..<min(allResp.files.count, pageStart + pSize)])
                        filesResp = VersionedFilesResponse(
                            ok: true,
                            action: allResp.action,
                            files: slice,
                            total: allResp.total,
                            untrackedCount: allResp.untrackedCount,
                            backend: allResp.backend,
                            repoPath: allResp.repoPath,
                            error: nil
                        )
                    } else {
                        let name = URL(fileURLWithPath: targetPath).lastPathComponent
                        targetMissingNotice = "未找到「\(name)」的历史版本（可能已被撤权或尚未捕获）。"
                    }
                }
            }

            DispatchQueue.main.async {
                guard let self, reqSeq == self.reloadRequestSeq else { return }
                if watchResp.ok {
                    if self.watchConfig != watchResp.config { self.recentText.removeAll() }
                    self.watchConfig = watchResp.config
                    self.repoStatus = watchResp.repoStatus
                    self.rebuildAutoWatchers()
                } else if let err = watchResp.error, !err.isEmpty {
                    self.setStatusBanner("读取监听配置提示：\(err)", color: .secondaryLabelColor)
                }

                if switchedToAllHistory {
                    self.activeOnlyFilter = false
                    self.filesFilterPopup.selectItem(at: 1)
                }
                self.filesOffset = resolvedOffset

                if filesResp.ok {
                    self.files = filesResp.files
                    self.filesTotal = max(filesResp.total, filesResp.files.count)
                    self.untrackedCount = filesResp.untrackedCount
                    if self.repoStatus.repoPath.isEmpty && !filesResp.repoPath.isEmpty {
                        self.repoStatus = VersionRepoStatus(
                            backend: filesResp.backend,
                            resticPath: self.repoStatus.resticPath,
                            resticVersion: self.repoStatus.resticVersion,
                            repoPath: filesResp.repoPath,
                            trackedFiles: self.filesTotal,
                            totalVersions: self.repoStatus.totalVersions,
                            healthy: true
                        )
                    }
                } else if let err = filesResp.error, !err.isEmpty {
                    self.setStatusBanner("读取文件历史提示：\(err)", color: .secondaryLabelColor)
                }

                self.renderTopBar()

                if let targetPath, !targetPath.isEmpty {
                    self.pendingSelectFilePath = nil
                    if let matched = self.files.first(where: { Self.canonicalPath($0.filePath) == targetPath }) {
                        self.selectedFilePath = matched.filePath
                        self.versionsOffset = 0
                        self.renderFileList()
                        if switchedToAllHistory {
                            self.setStatusBanner("目标文件不在当前开启范围内，已自动切换至「全部历史记录」并定位。", color: .systemBlue)
                        }
                        self.loadVersions(for: matched.filePath)
                        return
                    } else {
                        self.pendingSelectVersionId = nil
                        if let notice = targetMissingNotice {
                            self.setStatusBanner(notice, color: .systemOrange)
                        }
                    }
                }

                self.renderFileList()

                if let currentPath = self.selectedFilePath,
                   self.files.contains(where: { $0.filePath == currentPath }) {
                    if currentPath != refreshingPath { self.loadVersions(for: currentPath) }
                } else if let first = self.files.first {
                    self.selectedFilePath = first.filePath
                    self.versionsOffset = 0
                    self.renderFileList()
                    self.loadVersions(for: first.filePath)
                } else {
                    self.clearSelectionAndPreview()
                }
            }
        }
    }

    /// 供自动化 UI 回归自测直接灌入数据，验证硬约束布局不撑爆、不重叠且正确渲染缺口与 Excel diff
    public func renderForTesting(
        watchConfig: WatchConfig,
        repoStatus: VersionRepoStatus,
        files: [VersionedFileItem],
        versions: [FileVersionItem],
        preview: FileVersionPreviewResponse? = nil,
        diff: FileVersionDiffResponse? = nil,
        showDiffMode: Bool = false
    ) {
        self.watchConfig = watchConfig
        self.repoStatus = repoStatus
        self.files = files
        self.selectedFilePath = files.first?.filePath
        self.versions = versions
        self.selectedVersionId = versions.first?.versionId
        self.currentPreview = preview
        self.currentDiff = diff
        self.detailModeSegmented.selectedSegment = showDiffMode ? 2 : 0

        renderTopBar()
        renderFileList()
        renderVersionTimeline()
        renderDetailContent()
        layoutSubtreeIfNeeded()
    }

    /// 供自动化测试检查当前渲染文本与按钮状态
    public var currentDetailRenderedString: String {
        detailTextView.string
    }

    public var currentRepoBadgeText: String {
        repoStatusBadge.stringValue
    }

    public var isRestoreActionEnabled: Bool {
        saveAsRestoreButton.isEnabled && overwriteRestoreButton.isEnabled
    }

    // MARK: - UI 构建（严格硬 NSLayoutConstraint，杜绝重叠与撑爆）

    private func setupUI() {
        translatesAutoresizingMaskIntoConstraints = false
        wantsLayer = true
        layer?.masksToBounds = true

        setupTopCard()
        setupLeftFilesPane()
        setupRightTimelinePane()
        setupRightDetailPane()

        let preferredTimelineHeight = timelinePaneBox.heightAnchor.constraint(equalTo:heightAnchor,multiplier:0.25)
        preferredTimelineHeight.priority = .init(240)
        let controlsHeight = topCardBox.heightAnchor.constraint(lessThanOrEqualToConstant:142)
        controlsHeight.priority = .defaultHigh
        controlsHeight.isActive = true
        addSubview(topCardBox)
        addSubview(leftPaneBox)
        addSubview(timelinePaneBox)
        preferredTimelineHeight.isActive = true
        addSubview(detailPaneBox)

        NSLayoutConstraint.activate([
            // 1. 顶部区：紧贴顶部，左右拉满
            topCardBox.topAnchor.constraint(equalTo: topAnchor),
            topCardBox.leadingAnchor.constraint(equalTo: leadingAnchor),
            topCardBox.trailingAnchor.constraint(equalTo: trailingAnchor),

            // 2. 左侧已追踪文件列表：固定宽度 232pt，底部钉死
            leftPaneBox.topAnchor.constraint(equalTo: topCardBox.bottomAnchor, constant: 10),
            leftPaneBox.leadingAnchor.constraint(equalTo: leadingAnchor),
            leftPaneBox.bottomAnchor.constraint(equalTo: bottomAnchor),
            leftPaneBox.widthAnchor.constraint(equalToConstant: 232),

            // 3. 右侧上方版本时间线：优先使用四分之一高度，内部滚动，绝不遮挡下方
            timelinePaneBox.topAnchor.constraint(equalTo: topCardBox.bottomAnchor, constant: 10),
            timelinePaneBox.leadingAnchor.constraint(equalTo: leftPaneBox.trailingAnchor, constant: 10),
            timelinePaneBox.trailingAnchor.constraint(equalTo: trailingAnchor),
            timelinePaneBox.heightAnchor.constraint(greaterThanOrEqualToConstant: 108),
            timelinePaneBox.heightAnchor.constraint(lessThanOrEqualToConstant: 196),

            // 4. 右侧下方预览/对比与操作栏：弹性填充剩余全部高度
            detailPaneBox.topAnchor.constraint(equalTo: timelinePaneBox.bottomAnchor, constant: 10),
            detailPaneBox.leadingAnchor.constraint(equalTo: leftPaneBox.trailingAnchor, constant: 10),
            detailPaneBox.trailingAnchor.constraint(equalTo: trailingAnchor),
            detailPaneBox.bottomAnchor.constraint(equalTo: bottomAnchor),
            detailPaneBox.heightAnchor.constraint(greaterThanOrEqualToConstant: 170)
        ])
    }

    private func setupTopCard() {
        configureCardBox(topCardBox, fillColor: PDMDesign.surface.withAlphaComponent(0.72))
        topCardBox.contentViewMargins = NSSize(width: 12, height: 9)

        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 7
        stack.translatesAutoresizingMaskIntoConstraints = false
        embedView(stack, in: topCardBox)

        // 第一行：版本库状态徽章 + 追踪统计 + 立即扫描按钮 + 刷新按钮
        let row1 = NSStackView()
        row1.orientation = .horizontal
        row1.alignment = .centerY
        row1.spacing = 8

        repoStatusBadge.font = NSFont.systemFont(ofSize: 11, weight: .semibold)
        repoStatusBadge.alignment = .center
        repoStatusBadge.wantsLayer = true
        repoStatusBadge.layer?.cornerRadius = 9
        repoStatusBadge.layer?.masksToBounds = true
        repoStatusBadge.setContentHuggingPriority(.required, for: .horizontal)
        repoStatusBadge.setContentCompressionResistancePriority(.required, for: .horizontal)

        watchStatusDot.font = NSFont.systemFont(ofSize: 12, weight: .bold)
        watchStatusDot.alignment = .center
        watchStatusDot.setContentHuggingPriority(.required, for: .horizontal)
        watchStatusDot.setContentCompressionResistancePriority(.required, for: .horizontal)

        trackedSummaryLabel.font = NSFont.systemFont(ofSize: 12)
        trackedSummaryLabel.textColor = .secondaryLabelColor
        trackedSummaryLabel.usesSingleLineMode = true
        trackedSummaryLabel.lineBreakMode = .byTruncatingTail
        trackedSummaryLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)
        trackedSummaryLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        scanNowButton.bezelStyle = .rounded
        scanNowButton.controlSize = .small
        scanNowButton.contentTintColor = PDMDesign.accentTint
        scanNowButton.bezelColor = PDMDesign.accentTint.withAlphaComponent(0.10)
        scanNowButton.target = self
        scanNowButton.action = #selector(handleScanNowClicked)
        scanNowButton.setContentCompressionResistancePriority(.required, for: .horizontal)

        refreshButton.bezelStyle = .rounded
        refreshButton.controlSize = .small
        refreshButton.contentTintColor = .secondaryLabelColor
        refreshButton.bezelColor = PDMDesign.surface.withAlphaComponent(0.72)
        refreshButton.target = self
        refreshButton.action = #selector(handleRefreshClicked)
        refreshButton.setContentCompressionResistancePriority(.required, for: .horizontal)

        row1.addArrangedSubview(repoStatusBadge)
        row1.addArrangedSubview(watchStatusDot)
        row1.addArrangedSubview(filesFilterPopup)
        row1.addArrangedSubview(trackedSummaryLabel)
        row1.addArrangedSubview(fileSearchField)
        row1.addArrangedSubview(scanNowButton)
        row1.addArrangedSubview(refreshButton)

        // 第二行：授权监听目录管理 + 排除目录
        let row2 = NSStackView()
        row2.orientation = .horizontal
        row2.alignment = .centerY
        row2.spacing = 6

        let dirLabel = NSTextField(labelWithString: "授权监听目录：")
        dirLabel.font = NSFont.systemFont(ofSize: 11, weight: .medium)
        dirLabel.textColor = .secondaryLabelColor
        dirLabel.setContentHuggingPriority(.required, for: .horizontal)
        dirLabel.setContentCompressionResistancePriority(.required, for: .horizontal)

        watchDirPopup.controlSize = .small
        watchDirPopup.lineBreakMode = .byTruncatingMiddle
        watchDirPopup.setContentHuggingPriority(.defaultLow, for: .horizontal)
        watchDirPopup.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        addWatchDirButton.bezelStyle = .rounded
        addWatchDirButton.controlSize = .small
        addWatchDirButton.target = self
        addWatchDirButton.action = #selector(handleAddWatchDirClicked)

        removeWatchDirButton.bezelStyle = .rounded
        removeWatchDirButton.controlSize = .small
        removeWatchDirButton.target = self
        removeWatchDirButton.action = #selector(handleRemoveWatchDirClicked)

        addExcludeDirButton.bezelStyle = .rounded
        addExcludeDirButton.controlSize = .small
        addExcludeDirButton.target = self
        addExcludeDirButton.action = #selector(handleAddExcludeDirClicked)

        excludeCountLabel.font = NSFont.systemFont(ofSize: 11)
        excludeCountLabel.textColor = .secondaryLabelColor
        excludeCountLabel.setContentHuggingPriority(.required, for: .horizontal)
        excludeCountLabel.setContentCompressionResistancePriority(.required, for: .horizontal)

        pruneUntrackedButton.bezelStyle = .rounded
        pruneUntrackedButton.controlSize = .small
        pruneUntrackedButton.toolTip = "清理已取消类型（如代码文件）或已排除目录的历史索引，绝不删除电脑上的原文件"
        pruneUntrackedButton.target = self
        pruneUntrackedButton.action = #selector(handlePruneUntrackedClicked)
        pruneUntrackedButton.setContentCompressionResistancePriority(.required, for: .horizontal)

        row2.addArrangedSubview(dirLabel)
        row2.addArrangedSubview(watchDirPopup)
        row2.addArrangedSubview(addWatchDirButton)
        row2.addArrangedSubview(removeWatchDirButton)
        row2.addArrangedSubview(addExcludeDirButton)
        row2.addArrangedSubview(excludeCountLabel)
        row2.addArrangedSubview(pruneUntrackedButton)

        // 轻量搜索胶囊与目录范围、文档筛选保持在同一组工具栏语境中。
        fileSearchField.controlSize = .small
        fileSearchField.placeholderString = "搜索文件历史"
        fileSearchField.font = NSFont.systemFont(ofSize: 11)
        fileSearchField.target = self
        fileSearchField.action = #selector(handleFileSearchChanged)
        fileSearchField.sendsSearchStringImmediately = true
        fileSearchField.setContentHuggingPriority(.defaultLow, for: .horizontal)
        fileSearchField.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)
        fileSearchField.widthAnchor.constraint(greaterThanOrEqualToConstant: 150).isActive = true

        // M7-2 一键快捷勾选与防臃肿过滤行
        let rowQuick = NSStackView()
        rowQuick.orientation = .horizontal
        rowQuick.alignment = .centerY
        rowQuick.spacing = 10

        let quickTitle = NSTextField(labelWithString: "一键开启：")
        quickTitle.font = NSFont.systemFont(ofSize: 11, weight: .medium)
        quickTitle.textColor = .secondaryLabelColor
        quickTitle.setContentHuggingPriority(.required, for: .horizontal)

        quickDesktopCheck.controlSize = .small
        quickDesktopCheck.font = NSFont.systemFont(ofSize: 11)
        quickDesktopCheck.target = self
        quickDesktopCheck.action = #selector(handleQuickDesktopToggled)

        quickDocumentsCheck.controlSize = .small
        quickDocumentsCheck.font = NSFont.systemFont(ofSize: 11)
        quickDocumentsCheck.target = self
        quickDocumentsCheck.action = #selector(handleQuickDocumentsToggled)

        quickWeChatDocsCheck.controlSize = .small
        quickWeChatDocsCheck.font = NSFont.systemFont(ofSize: 11)
        quickWeChatDocsCheck.toolTip = "仅以只读方式追踪微信接收的办公文档（Word/PDF/Excel/PPT 等白名单），绝不触碰微信聊天数据库"
        quickWeChatDocsCheck.target = self
        quickWeChatDocsCheck.action = #selector(handleQuickWeChatDocsToggled)

        includeCodeCheck.controlSize = .small
        includeCodeCheck.font = NSFont.systemFont(ofSize: 11)
        includeCodeCheck.toolTip = "开启后除 Office/PDF/MD/TXT/CSV 纯文档外，额外追踪 .py/.swift/.ts/.js/.java/.json 等代码与配置文件"
        includeCodeCheck.target = self
        includeCodeCheck.action = #selector(handleIncludeCodeToggled)

        let sizeLbl = NSTextField(labelWithString: "单文件上限：")
        sizeLbl.font = NSFont.systemFont(ofSize: 11)
        sizeLbl.textColor = .secondaryLabelColor
        sizeLbl.setContentHuggingPriority(.required, for: .horizontal)

        maxFileSizePopup.controlSize = .small
        maxFileSizePopup.font = NSFont.systemFont(ofSize: 11)
        for mb in maxSizeOptionsMb {
            maxFileSizePopup.addItem(withTitle: "\(mb) MB")
        }
        maxFileSizePopup.selectItem(at: 2) // 默认 50 MB
        maxFileSizePopup.target = self
        maxFileSizePopup.action = #selector(handleMaxFileSizeChanged)

        syncSpinner.style = .spinning
        syncSpinner.controlSize = .small
        syncSpinner.isDisplayedWhenStopped = false
        syncSpinner.isHidden = true

        syncProgressLabel.font = NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .medium)
        syncProgressLabel.textColor = PDMDesign.accentTint
        syncProgressLabel.usesSingleLineMode = true
        syncProgressLabel.lineBreakMode = .byTruncatingTail
        syncProgressLabel.isHidden = true

        pauseSyncButton.bezelStyle = .rounded
        pauseSyncButton.controlSize = .mini
        pauseSyncButton.target = self
        pauseSyncButton.action = #selector(handlePauseBatchSyncClicked)
        pauseSyncButton.isHidden = true

        let quickSpacer = NSView()
        quickSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        rowQuick.addArrangedSubview(quickTitle)
        rowQuick.addArrangedSubview(quickDesktopCheck)
        rowQuick.addArrangedSubview(quickDocumentsCheck)
        rowQuick.addArrangedSubview(quickWeChatDocsCheck)
        rowQuick.addArrangedSubview(includeCodeCheck)
        rowQuick.addArrangedSubview(sizeLbl)
        rowQuick.addArrangedSubview(maxFileSizePopup)
        rowQuick.addArrangedSubview(syncSpinner)
        rowQuick.addArrangedSubview(syncProgressLabel)
        rowQuick.addArrangedSubview(pauseSyncButton)
        rowQuick.addArrangedSubview(quickSpacer)

        // 第三行：状态反馈条（单行截断，绝不撑高）
        statusBannerLabel.font = NSFont.systemFont(ofSize: 11)
        statusBannerLabel.textColor = .secondaryLabelColor
        statusBannerLabel.usesSingleLineMode = true
        statusBannerLabel.lineBreakMode = .byTruncatingMiddle
        statusBannerLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        stack.addArrangedSubview(row1)
        stack.addArrangedSubview(rowQuick)
        stack.addArrangedSubview(row2)
        stack.addArrangedSubview(statusBannerLabel)

        row1.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        rowQuick.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        row2.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        statusBannerLabel.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
    }

    private func setupLeftFilesPane() {
        configureCardBox(leftPaneBox, fillColor: PDMDesign.surface)
        leftPaneBox.contentViewMargins = NSSize(width: 10, height: 8)

        let container = NSView()
        container.translatesAutoresizingMaskIntoConstraints = false
        embedView(container, in: leftPaneBox)

        let header = NSStackView()
        header.orientation = .horizontal
        header.alignment = .centerY
        header.spacing = 6
        header.translatesAutoresizingMaskIntoConstraints = false

        filesFilterPopup.controlSize = .small
        filesFilterPopup.font = NSFont.systemFont(ofSize: 11, weight: .semibold)
        filesFilterPopup.removeAllItems()
        filesFilterPopup.addItems(withTitles: ["当前开启范围", "全部历史记录"])
        filesFilterPopup.selectItem(at: activeOnlyFilter ? 0 : 1)
        filesFilterPopup.toolTip = "切换仅查看当前开启目录与白名单内的文件，或查看历史上全部曾追踪过的文件"
        filesFilterPopup.target = self
        filesFilterPopup.action = #selector(handleFilesFilterChanged)
        filesFilterPopup.setContentHuggingPriority(.required, for: .horizontal)
        filesFilterPopup.setContentCompressionResistancePriority(.required, for: .horizontal)

        filesCountLabel.font = NSFont.systemFont(ofSize: 11)
        filesCountLabel.textColor = .secondaryLabelColor
        filesCountLabel.alignment = .right
        filesCountLabel.setContentHuggingPriority(.required, for: .horizontal)

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        header.addArrangedSubview(spacer)
        header.addArrangedSubview(filesCountLabel)

        filesScrollView.hasVerticalScroller = true
        filesScrollView.borderType = .noBorder
        filesScrollView.drawsBackground = false
        filesScrollView.translatesAutoresizingMaskIntoConstraints = false

        let docView = FileHistoryFlippedView()
        docView.translatesAutoresizingMaskIntoConstraints = false
        filesScrollView.documentView = docView

        filesListStack.orientation = .vertical
        filesListStack.alignment = .leading
        filesListStack.spacing = 5
        filesListStack.translatesAutoresizingMaskIntoConstraints = false
        docView.addSubview(filesListStack)

        NSLayoutConstraint.activate([
            docView.widthAnchor.constraint(equalTo: filesScrollView.contentView.widthAnchor),
            filesListStack.topAnchor.constraint(equalTo: docView.topAnchor, constant: 6),
            filesListStack.leadingAnchor.constraint(equalTo: docView.leadingAnchor, constant: 6),
            filesListStack.trailingAnchor.constraint(equalTo: docView.trailingAnchor, constant: -12),
            filesListStack.bottomAnchor.constraint(equalTo: docView.bottomAnchor, constant: -6)
        ])

        let filesPager = NSStackView()
        filesPager.orientation = .horizontal
        filesPager.alignment = .centerY
        filesPager.spacing = 6
        filesPager.translatesAutoresizingMaskIntoConstraints = false

        filesPrevButton.bezelStyle = .rounded
        filesPrevButton.controlSize = .mini
        filesPrevButton.target = self
        filesPrevButton.action = #selector(handleFilesPrevPage)

        filesPageLabel.font = NSFont.systemFont(ofSize: 10)
        filesPageLabel.textColor = .secondaryLabelColor
        filesPageLabel.alignment = .center

        filesNextButton.bezelStyle = .rounded
        filesNextButton.controlSize = .mini
        filesNextButton.target = self
        filesNextButton.action = #selector(handleFilesNextPage)

        let fpLeft = NSView()
        fpLeft.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let fpRight = NSView()
        fpRight.setContentHuggingPriority(.defaultLow, for: .horizontal)
        filesPager.addArrangedSubview(filesPrevButton)
        filesPager.addArrangedSubview(fpLeft)
        filesPager.addArrangedSubview(filesPageLabel)
        filesPager.addArrangedSubview(fpRight)
        filesPager.addArrangedSubview(filesNextButton)

        container.addSubview(header)
        container.addSubview(filesScrollView)
        container.addSubview(filesPager)

        NSLayoutConstraint.activate([
            header.topAnchor.constraint(equalTo: container.topAnchor),
            header.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            header.trailingAnchor.constraint(equalTo: container.trailingAnchor),

            filesScrollView.topAnchor.constraint(equalTo: header.bottomAnchor, constant: 6),
            filesScrollView.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            filesScrollView.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            filesScrollView.bottomAnchor.constraint(equalTo: filesPager.topAnchor, constant: -4),

            filesPager.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            filesPager.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            filesPager.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            filesPager.heightAnchor.constraint(equalToConstant: 20)
        ])
    }

    private func setupRightTimelinePane() {
        configureCardBox(timelinePaneBox, fillColor: PDMDesign.surface)
        timelinePaneBox.contentViewMargins = NSSize(width: 10, height: 8)

        let container = NSView()
        container.translatesAutoresizingMaskIntoConstraints = false
        embedView(container, in: timelinePaneBox)

        let header = NSStackView()
        header.orientation = .horizontal
        header.alignment = .centerY
        header.spacing = 6
        header.translatesAutoresizingMaskIntoConstraints = false

        timelineHeaderLabel.font = NSFont.systemFont(ofSize: 12, weight: .semibold)
        timelineHeaderLabel.usesSingleLineMode = true
        timelineHeaderLabel.lineBreakMode = .byTruncatingMiddle
        timelineHeaderLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)
        timelineHeaderLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        diffFromPopup.controlSize = .small
        diffFromPopup.widthAnchor.constraint(lessThanOrEqualToConstant: 88).isActive = true

        let arrowLabel = NSTextField(labelWithString: "→")
        arrowLabel.font = NSFont.systemFont(ofSize: 11, weight: .semibold)
        arrowLabel.textColor = .secondaryLabelColor

        diffToPopup.controlSize = .small
        diffToPopup.widthAnchor.constraint(lessThanOrEqualToConstant: 88).isActive = true

        compareButton.bezelStyle = .rounded
        compareButton.controlSize = .small
        compareButton.target = self
        compareButton.action = #selector(handleCompareClicked)

        header.addArrangedSubview(timelineHeaderLabel)
        header.addArrangedSubview(diffFromPopup)
        header.addArrangedSubview(arrowLabel)
        header.addArrangedSubview(diffToPopup)
        header.addArrangedSubview(compareButton)

        versionsScrollView.hasVerticalScroller = true
        versionsScrollView.borderType = .noBorder
        versionsScrollView.drawsBackground = false
        versionsScrollView.translatesAutoresizingMaskIntoConstraints = false

        let docView = FileHistoryFlippedView()
        docView.translatesAutoresizingMaskIntoConstraints = false
        versionsScrollView.documentView = docView

        versionsListStack.orientation = .vertical
        versionsListStack.alignment = .leading
        versionsListStack.spacing = 4
        versionsListStack.translatesAutoresizingMaskIntoConstraints = false
        docView.addSubview(versionsListStack)

        NSLayoutConstraint.activate([
            docView.widthAnchor.constraint(equalTo: versionsScrollView.contentView.widthAnchor),
            versionsListStack.topAnchor.constraint(equalTo: docView.topAnchor, constant: 6),
            versionsListStack.leadingAnchor.constraint(equalTo: docView.leadingAnchor, constant: 6),
            versionsListStack.trailingAnchor.constraint(equalTo: docView.trailingAnchor, constant: -12),
            versionsListStack.bottomAnchor.constraint(equalTo: docView.bottomAnchor, constant: -6)
        ])

        let versionsPager = NSStackView()
        versionsPager.orientation = .horizontal
        versionsPager.alignment = .centerY
        versionsPager.spacing = 6
        versionsPager.translatesAutoresizingMaskIntoConstraints = false

        versionsPrevButton.bezelStyle = .rounded
        versionsPrevButton.controlSize = .mini
        versionsPrevButton.target = self
        versionsPrevButton.action = #selector(handleVersionsPrevPage)

        versionsPageLabel.font = NSFont.systemFont(ofSize: 10)
        versionsPageLabel.textColor = .secondaryLabelColor
        versionsPageLabel.alignment = .center

        versionsNextButton.bezelStyle = .rounded
        versionsNextButton.controlSize = .mini
        versionsNextButton.target = self
        versionsNextButton.action = #selector(handleVersionsNextPage)

        let vpLeft = NSView()
        vpLeft.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let vpRight = NSView()
        vpRight.setContentHuggingPriority(.defaultLow, for: .horizontal)
        versionsPager.addArrangedSubview(versionsPrevButton)
        versionsPager.addArrangedSubview(vpLeft)
        versionsPager.addArrangedSubview(versionsPageLabel)
        versionsPager.addArrangedSubview(vpRight)
        versionsPager.addArrangedSubview(versionsNextButton)

        container.addSubview(header)
        container.addSubview(versionsScrollView)
        container.addSubview(versionsPager)

        NSLayoutConstraint.activate([
            header.topAnchor.constraint(equalTo: container.topAnchor),
            header.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            header.trailingAnchor.constraint(equalTo: container.trailingAnchor),

            versionsScrollView.topAnchor.constraint(equalTo: header.bottomAnchor, constant: 6),
            versionsScrollView.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            versionsScrollView.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            versionsScrollView.bottomAnchor.constraint(equalTo: versionsPager.topAnchor, constant: -4),

            versionsPager.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            versionsPager.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            versionsPager.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            versionsPager.heightAnchor.constraint(equalToConstant: 20)
        ])
    }

    private func setupRightDetailPane() {
        configureCardBox(detailPaneBox, fillColor: PDMDesign.surface)
        detailPaneBox.contentViewMargins = NSSize(width: 10, height: 8)

        let container = NSView()
        container.translatesAutoresizingMaskIntoConstraints = false
        embedView(container, in: detailPaneBox)

        // 顶部模式切换栏
        let header = NSStackView()
        header.orientation = .horizontal
        header.alignment = .centerY
        header.spacing = 8
        header.translatesAutoresizingMaskIntoConstraints = false

        detailModeSegmented.selectedSegment = 0
        detailModeSegmented.segmentStyle = .rounded
        detailModeSegmented.controlSize = .small
        detailModeSegmented.target = self
        detailModeSegmented.action = #selector(handleDetailModeChanged)
        detailModeSegmented.setContentHuggingPriority(.required, for: .horizontal)
        detailModeSegmented.setContentCompressionResistancePriority(.required, for: .horizontal)

        detailSummaryLabel.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        detailSummaryLabel.textColor = .secondaryLabelColor
        detailSummaryLabel.usesSingleLineMode = true
        detailSummaryLabel.lineBreakMode = .byTruncatingMiddle
        detailSummaryLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)
        detailSummaryLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        header.addArrangedSubview(detailModeSegmented)
        sideBySide.target = self
        sideBySide.action = #selector(togglePaired)
        sideBySide.state = .on
        sideBySide.isHidden = true
        header.addArrangedSubview(sideBySide)
        header.addArrangedSubview(detailSummaryLabel)

        // 中间富文本预览/对比区
        detailTextView.isEditable = false
        detailTextView.isSelectable = true
        detailTextView.font = NSFont.monospacedSystemFont(ofSize: 12, weight: .regular)
        detailTextView.textContainerInset = NSSize(width: 8, height: 6)
        detailTextView.backgroundColor = PDMDesign.surface
        detailTextView.textColor = NSColor.labelColor
        detailTextView.isVerticallyResizable = true
        detailTextView.isHorizontallyResizable = false
        detailTextView.autoresizingMask = [.width]

        detailScrollView.documentView = detailTextView
        detailScrollView.hasVerticalScroller = true
        detailScrollView.borderType = .noBorder
        detailScrollView.drawsBackground = false
        detailScrollView.wantsLayer = true
        detailScrollView.layer?.cornerRadius = 14
        detailScrollView.layer?.borderWidth = 1
        setLayerBorderColor(detailScrollView, color: PDMDesign.line.withAlphaComponent(0.45))
        setLayerShadowColor(detailScrollView, color: NSColor.black.withAlphaComponent(0.10))
        detailScrollView.layer?.shadowOpacity = 1
        detailScrollView.layer?.shadowRadius = 10
        detailScrollView.layer?.shadowOffset = NSSize(width: 0, height: -2)
        detailScrollView.translatesAutoresizingMaskIntoConstraints = false

        // 底部安全恢复操作栏
        let actionRow = NSStackView()
        actionRow.orientation = .horizontal
        actionRow.alignment = .centerY
        actionRow.spacing = 8
        actionRow.translatesAutoresizingMaskIntoConstraints = false

        saveAsRestoreButton.bezelStyle = .rounded
        saveAsRestoreButton.controlSize = .small
        saveAsRestoreButton.target = self
        saveAsRestoreButton.action = #selector(handleSaveAsRestoreClicked)

        overwriteRestoreButton.bezelStyle = .rounded
        overwriteRestoreButton.controlSize = .small
        overwriteRestoreButton.contentTintColor = PDMDesign.accentTint
        overwriteRestoreButton.target = self
        overwriteRestoreButton.action = #selector(handleOverwriteRestoreClicked)

        let actionSpacer = NSView()
        actionSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        revealInFinderButton.bezelStyle = .rounded
        revealInFinderButton.controlSize = .small
        revealInFinderButton.target = self
        revealInFinderButton.action = #selector(handleRevealInFinderClicked)

        actionRow.addArrangedSubview(saveAsRestoreButton)
        actionRow.addArrangedSubview(overwriteRestoreButton)
        actionRow.addArrangedSubview(actionSpacer)
        actionRow.addArrangedSubview(revealInFinderButton)

        container.addSubview(header)
        container.addSubview(detailScrollView)
        paired.translatesAutoresizingMaskIntoConstraints = false
        paired.isHidden = true
        container.addSubview(paired)
        NSLayoutConstraint.activate([
            paired.leadingAnchor.constraint(equalTo:detailScrollView.leadingAnchor),
            paired.trailingAnchor.constraint(equalTo:detailScrollView.trailingAnchor),
            paired.topAnchor.constraint(equalTo:detailScrollView.topAnchor),
            paired.bottomAnchor.constraint(equalTo:detailScrollView.bottomAnchor)
        ])
        if let ql = quickLookView {
            ql.autostarts = true
            ql.translatesAutoresizingMaskIntoConstraints = false
            ql.isHidden = true
            container.addSubview(ql)
            NSLayoutConstraint.activate([
                ql.topAnchor.constraint(equalTo: detailScrollView.topAnchor),
                ql.leadingAnchor.constraint(equalTo: detailScrollView.leadingAnchor),
                ql.trailingAnchor.constraint(equalTo: detailScrollView.trailingAnchor),
                ql.bottomAnchor.constraint(equalTo: detailScrollView.bottomAnchor)
            ])
        }
        container.addSubview(actionRow)

        NSLayoutConstraint.activate([
            header.topAnchor.constraint(equalTo: container.topAnchor),
            header.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            header.trailingAnchor.constraint(equalTo: container.trailingAnchor),

            header.heightAnchor.constraint(lessThanOrEqualToConstant:28),
            actionRow.heightAnchor.constraint(lessThanOrEqualToConstant:28),
            detailScrollView.topAnchor.constraint(equalTo: header.bottomAnchor, constant: 6),
            detailScrollView.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            detailScrollView.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            detailScrollView.bottomAnchor.constraint(equalTo: actionRow.topAnchor, constant: -8),

            actionRow.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            actionRow.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            actionRow.bottomAnchor.constraint(equalTo: container.bottomAnchor)
        ])
    }

    private func setLayerBackgroundColor(_ view: NSView, color: NSColor) {
        view.wantsLayer = true
        effectiveAppearance.performAsCurrentDrawingAppearance {
            view.layer?.backgroundColor = color.cgColor
        }
    }

    private func setLayerBorderColor(_ view: NSView, color: NSColor) {
        view.wantsLayer = true
        effectiveAppearance.performAsCurrentDrawingAppearance {
            view.layer?.borderColor = color.cgColor
        }
    }

    private func setLayerShadowColor(_ view: NSView, color: NSColor) {
        view.wantsLayer = true
        effectiveAppearance.performAsCurrentDrawingAppearance {
            view.layer?.shadowColor = color.cgColor
        }
    }

    private func configureCardBox(_ box: NSBox, fillColor: NSColor) {
        box.boxType = .custom
        box.cornerRadius = PDMDesign.cardRadius
        box.borderWidth = 1
        box.borderColor = PDMDesign.line.withAlphaComponent(0.48)
        box.fillColor = fillColor
        box.translatesAutoresizingMaskIntoConstraints = false
        box.wantsLayer = true
        box.layer?.masksToBounds = false
        setLayerShadowColor(box, color: NSColor.black.withAlphaComponent(0.08))
        box.layer?.shadowOpacity = 1
        box.layer?.shadowRadius = 8
        box.layer?.shadowOffset = NSSize(width: 0, height: -2)
    }

    private func embedView(_ child: NSView, in box: NSBox) {
        guard let content = box.contentView else { return }
        content.wantsLayer = true
        content.layer?.masksToBounds = true
        content.addSubview(child)
        NSLayoutConstraint.activate([
            child.topAnchor.constraint(equalTo: content.topAnchor),
            child.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            child.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            child.bottomAnchor.constraint(equalTo: content.bottomAnchor)
        ])
    }

    // MARK: - 渲染状态

    private func renderEmptyState() {
        renderTopBar()
        renderFileList()
        renderVersionTimeline()
        renderDetailContent()
    }

    private func setStatusBanner(_ text: String, color: NSColor) {
        statusBannerLabel.stringValue = text
        statusBannerLabel.toolTip = text
        statusBannerLabel.textColor = color
    }

    private func renderTopBar() {
        let isRestic = repoStatus.backend.lowercased() == "restic"
        let badgeText = "  版本库：\(repoStatus.displayBackendName)  "
        repoStatusBadge.stringValue = badgeText
        repoStatusBadge.backgroundColor = (isRestic ? NSColor.systemGreen : NSColor.systemBlue).withAlphaComponent(0.14)
        repoStatusBadge.textColor = isRestic ? .systemGreen : .systemBlue
        repoStatusBadge.toolTip = repoStatus.repoPath.isEmpty ? badgeText : "版本库路径：\(repoStatus.repoPath)"

        watchStatusDot.stringValue = "●"
        watchStatusDot.textColor = fsEventStream == nil
            ? NSColor.tertiaryLabelColor
            : NSColor.systemGreen.withAlphaComponent(0.82)
        watchStatusDot.toolTip = fsEventStream == nil ? "实时监听未启用" : "实时监听已启用"

        let trackedCount = max(repoStatus.trackedFiles, filesTotal, files.count)
        let versionCount = repoStatus.totalVersions
        let watchTag = fsEventStream == nil ? "（未授权监听目录）" : "（FSEvents 递归监听中 · \(watchConfig.watchDirs.count) 个根目录）"
        let summary = "已追踪 \(trackedCount) 个文件 · 共 \(versionCount) 个历史快照\(watchTag)"
        trackedSummaryLabel.stringValue = summary
        trackedSummaryLabel.toolTip = summary
        fileSearchField.stringValue = activeFileSearchQuery

        // 同步 M7-2 一键勾选与过滤状态
        let desktopPath = Self.standardDesktopPath()
        let documentsPath = Self.standardDocumentsPath()
        let wechatPaths = Set(Self.detectWeChatFileDirs())
        let normalizedWatchDirs = Set(watchConfig.watchDirs.map { Self.canonicalPath($0) })
        quickDesktopCheck.state = normalizedWatchDirs.contains(desktopPath) ? .on : .off
        quickDocumentsCheck.state = normalizedWatchDirs.contains(documentsPath) ? .on : .off
        let hasWeChatDir = !wechatPaths.isEmpty && !wechatPaths.isDisjoint(with: normalizedWatchDirs)
        let hasManualWeChatDir = normalizedWatchDirs.contains {
            $0.lowercased().contains("xwechat_files") || $0.lowercased().contains("xinwechat")
        }
        quickWeChatDocsCheck.state = (hasWeChatDir || hasManualWeChatDir) ? .on : .off
        includeCodeCheck.state = watchConfig.includeCodeFiles ? .on : .off
        if let sizeIdx = maxSizeOptionsMb.firstIndex(of: watchConfig.maxFileSizeMb) {
            maxFileSizePopup.selectItem(at: sizeIdx)
        } else {
            maxFileSizePopup.selectItem(at: 2)
        }
        if untrackedCount > 0 {
            pruneUntrackedButton.title = "清理未追踪 (\(untrackedCount))"
            pruneUntrackedButton.isEnabled = true
            pruneUntrackedButton.contentTintColor = .systemOrange
        } else {
            pruneUntrackedButton.title = "清理未追踪记录"
            pruneUntrackedButton.isEnabled = false
            pruneUntrackedButton.contentTintColor = nil
        }
        applySecondaryButtonStyle(pruneUntrackedButton)

        watchDirPopup.removeAllItems()
        if watchConfig.watchDirs.isEmpty {
            watchDirPopup.addItem(withTitle: "未授权目录（可一键勾选桌面/文稿或手动添加）")
            removeWatchDirButton.isEnabled = false
        } else {
            for dir in watchConfig.watchDirs {
                watchDirPopup.addItem(withTitle: dir)
            }
            removeWatchDirButton.isEnabled = true
        }
        applySecondaryButtonStyle(removeWatchDirButton)

        excludeCountLabel.stringValue = "已排除 \(watchConfig.excludedDirs.count) 个目录"
        excludeCountLabel.toolTip = watchConfig.excludedDirs.isEmpty
            ? "已内置自动屏蔽 .git / node_modules / build / dist / ~$ 锁文件"
            : "排除目录（含内置防臃肿黑名单）：\n" + watchConfig.excludedDirs.joined(separator: "\n")

        if statusBannerLabel.stringValue.isEmpty {
            let codeHint = watchConfig.includeCodeFiles ? " + 代码文件" : ""
            setStatusBanner(
                "三层防臃肿：仅抓白名单文档\(codeHint) · 自动跳过 .git/node_modules/build/~$ 锁文件 · 单文件上限 \(watchConfig.maxFileSizeMb) MB。",
                color: .secondaryLabelColor
            )
        }
    }

    private func renderFileList() {
        clearStack(filesListStack)
        let query = activeFileSearchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let visibleFiles = query.isEmpty ? files : files.filter { file in
            file.fileName.lowercased().contains(query)
                || file.filePath.lowercased().contains(query)
                || file.project.lowercased().contains(query)
        }
        let total = query.isEmpty ? max(filesTotal, files.count) : visibleFiles.count
        filesCountLabel.stringValue = query.isEmpty ? "\(total) 个" : "\(total) 个匹配"
        let totalPages = max(1, (total + pageSize - 1) / pageSize)
        let curPage = min(totalPages, (filesOffset / pageSize) + 1)
        filesPageLabel.stringValue = "第 \(curPage)/\(totalPages) 页"
        filesPrevButton.isEnabled = (filesOffset > 0)
        filesNextButton.isEnabled = query.isEmpty && (filesOffset + files.count < total)
        applySecondaryButtonStyle(filesPrevButton)
        applySecondaryButtonStyle(filesNextButton)

        if visibleFiles.isEmpty {
            let empty = NSTextField(wrappingLabelWithString: "暂无已追踪文件。\n请在上方添加授权监听目录，然后点击「立即扫描捕获新版本」。")
            if !query.isEmpty {
                empty.stringValue = "没有匹配「\(activeFileSearchQuery)」的文件历史。"
            }
            empty.font = NSFont.systemFont(ofSize: 11)
            empty.textColor = .secondaryLabelColor
            filesListStack.addArrangedSubview(empty)
            empty.widthAnchor.constraint(equalTo: filesListStack.widthAnchor).isActive = true
            return
        }

        for file in visibleFiles {
            let isSelected = (file.filePath == selectedFilePath)
            let gapTag = file.hasGap ? " ⚠缺口" : ""
            let line1 = "\(file.fileName)\(gapTag)"
            let line2 = "项目：\(file.project) · \(file.versionCount)版 · \(file.latestCapturedAt)"
            let btn = NSButton(
                title: "\(line1)\n\(line2)",
                target: self,
                action: #selector(handleFileSelected(_:))
            )
            btn.identifier = NSUserInterfaceItemIdentifier(file.filePath)
            btn.bezelStyle = .rounded
            btn.isBordered = false
            btn.wantsLayer = true
            btn.layer?.cornerRadius = 10
            setLayerBackgroundColor(btn, color: isSelected
                ? PDMDesign.accentTint.withAlphaComponent(0.12)
                : PDMDesign.surface.withAlphaComponent(0.70))
            btn.alignment = .left
            btn.font = NSFont.systemFont(ofSize: 11, weight: isSelected ? .semibold : .regular)
            btn.contentTintColor = isSelected ? PDMDesign.accentTint : .labelColor
            btn.lineBreakMode = .byTruncatingMiddle
            btn.cell?.wraps = true
            btn.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            btn.toolTip = "\(file.filePath)\n项目：\(file.project) | 版本数：\(file.versionCount) | 最新：\(file.latestCapturedAt)"
            btn.heightAnchor.constraint(greaterThanOrEqualToConstant: 44).isActive = true
            filesListStack.addArrangedSubview(btn)
            btn.widthAnchor.constraint(equalTo: filesListStack.widthAnchor).isActive = true
        }
    }

    private func renderVersionTimeline() {
        clearStack(versionsListStack)
        diffFromPopup.removeAllItems()
        diffToPopup.removeAllItems()

        let vTotal = max(versionsTotal, versions.count)
        let vTotalPages = vTotal == 0 ? 0 : max(1, (vTotal + pageSize - 1) / pageSize)
        let vCurPage = vTotal == 0 ? 0 : min(vTotalPages, (versionsOffset / pageSize) + 1)
        versionsPageLabel.stringValue = "第 \(vCurPage)/\(vTotalPages) 页（共 \(vTotal) 版）"
        versionsPrevButton.isEnabled = (versionsOffset > 0)
        versionsNextButton.isEnabled = (versionsOffset + versions.count < vTotal)
        applySecondaryButtonStyle(versionsPrevButton)
        applySecondaryButtonStyle(versionsNextButton)

        if let path = selectedFilePath {
            let name = URL(fileURLWithPath: path).lastPathComponent
            timelineHeaderLabel.stringValue = "版本时间线 · \(name)"
            timelineHeaderLabel.toolTip = path
        } else {
            timelineHeaderLabel.stringValue = "版本时间线（A → B → C）"
            timelineHeaderLabel.toolTip = nil
        }

        let canCompare = versions.count >= 2
        diffFromPopup.isEnabled = canCompare
        diffToPopup.isEnabled = canCompare
        compareButton.isEnabled = canCompare
        applySecondaryButtonStyle(compareButton)
        diffFromPopup.isHidden = !canCompare
        diffToPopup.isHidden = !canCompare
        compareButton.isHidden = !canCompare
        detailModeSegmented.setEnabled(canCompare, forSegment: 2)
        if !canCompare && detailModeSegmented.selectedSegment == 2 {
            detailModeSegmented.selectedSegment = 0
        }

        if versions.isEmpty {
            let empty = NSTextField(labelWithString: "选择左侧文件后，此处将展示该文件的 A → B → C 历史版本时间线。")
            empty.font = NSFont.systemFont(ofSize: 11)
            empty.textColor = .secondaryLabelColor
            versionsListStack.addArrangedSubview(empty)
            updateActionButtonsState()
            return
        }

        for ver in versions {
            let tag = "\(ver.label) (\(ver.shortSha256))"
            diffFromPopup.addItem(withTitle: tag)
            diffFromPopup.lastItem?.representedObject = ver.versionId
            diffToPopup.addItem(withTitle: tag)
            diffToPopup.lastItem?.representedObject = ver.versionId
        }
        if versions.count >= 2 {
            // 默认对比：上一版 -> 最新版
            diffFromPopup.selectItem(at: 1)
            diffToPopup.selectItem(at: 0)
        }

        for ver in versions {
            let rowCard = makeVersionRow(ver)
            versionsListStack.addArrangedSubview(rowCard)
            rowCard.widthAnchor.constraint(equalTo: versionsListStack.widthAnchor).isActive = true
        }

        updateActionButtonsState()
    }

    private func makeVersionRow(_ ver: FileVersionItem) -> NSView {
        let isSelected = (ver.versionId == selectedVersionId)
        let rowBox = NSBox()
        rowBox.boxType = .custom
        rowBox.cornerRadius = 10
        rowBox.borderWidth = isSelected ? 1.25 : 1
        rowBox.borderColor = isSelected
            ? PDMDesign.accentTint.withAlphaComponent(0.70)
            : (ver.gapDetected ? NSColor.systemOrange.withAlphaComponent(0.42) : PDMDesign.line.withAlphaComponent(0.42))
        rowBox.fillColor = isSelected
            ? PDMDesign.accentTint.withAlphaComponent(0.08)
            : (ver.gapDetected ? NSColor.systemOrange.withAlphaComponent(0.045) : PDMDesign.surface.withAlphaComponent(0.72))
        rowBox.contentViewMargins = NSSize(width: 8, height: 5)
        rowBox.translatesAutoresizingMaskIntoConstraints = false
        rowBox.wantsLayer = true
        setLayerShadowColor(rowBox, color: NSColor.black.withAlphaComponent(0.055))
        rowBox.layer?.shadowOpacity = 1
        rowBox.layer?.shadowRadius = 4
        rowBox.layer?.shadowOffset = NSSize(width: 0, height: -1)

        let outer = NSStackView()
        outer.orientation = .vertical
        outer.alignment = .leading
        outer.spacing = 3
        outer.translatesAutoresizingMaskIntoConstraints = false
        embedView(outer, in: rowBox)

        let backupNote = (ver.captureReason == "pre_restore_backup") ? " [恢复前安全快照]" : ""
        let title = "\(ver.label)\(backupNote)   |   \(ver.capturedAt)   |   \(ver.formattedSize)   |   SHA-256: \(ver.shortSha256)"
        let selectBtn = NSButton(title: title, target: self, action: #selector(handleVersionSelected(_:)))
        selectBtn.identifier = NSUserInterfaceItemIdentifier(ver.versionId)
        selectBtn.isBordered = false
        selectBtn.wantsLayer = true
        selectBtn.layer?.cornerRadius = 8
        selectBtn.alignment = .left
        selectBtn.font = NSFont.monospacedSystemFont(ofSize: 11, weight: isSelected ? .semibold : .regular)
        selectBtn.contentTintColor = isSelected ? PDMDesign.accentTint : .labelColor
        selectBtn.lineBreakMode = .byTruncatingMiddle
        selectBtn.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        selectBtn.toolTip = "\(title)\n完整 SHA-256: \(ver.sha256)\n存储后端: \(ver.storageBackend)"
        outer.addArrangedSubview(selectBtn)
        selectBtn.widthAnchor.constraint(equalTo: outer.widthAnchor).isActive = true

        if ver.gapDetected {
            let reason = (ver.gapReason?.isEmpty == false)
                ? ver.gapReason!
                : "检测到修改时间/大小跳跃或上次采集异常，中间可能存在未捕获版本（绝不脑补）"
            let gapLabel = NSTextField(labelWithString: "⚠ 检测到版本缺口：\(reason)")
            gapLabel.font = NSFont.systemFont(ofSize: 11, weight: .semibold)
            gapLabel.textColor = .systemOrange
            gapLabel.usesSingleLineMode = true
            gapLabel.lineBreakMode = .byTruncatingTail
            gapLabel.toolTip = "⚠ 检测到版本缺口：\(reason)"
            gapLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            outer.addArrangedSubview(gapLabel)
            gapLabel.widthAnchor.constraint(equalTo: outer.widthAnchor).isActive = true
        }

        return rowBox
    }

    @objc private func togglePaired() { renderDetailContent() }

    private func renderDetailContent() {
        paired.isHidden = true
        sideBySide.isHidden = true
        updateActionButtonsState()

        if detailModeSegmented.selectedSegment == 0 {
            renderPreviewMode(preferQuickLook: true)
        } else if detailModeSegmented.selectedSegment == 1 {
            renderPreviewMode(preferQuickLook: false)
        } else {
            quickLookView?.isHidden = true
            detailScrollView.isHidden = false
            renderDiffMode()
        }
    }

    private func renderPreviewMode(preferQuickLook: Bool) {
        guard let preview = currentPreview else {
            quickLookView?.isHidden = true
            detailScrollView.isHidden = false
            detailSummaryLabel.stringValue = selectedVersionId == nil ? "未选中版本" : "正在加载版本预览..."
            detailTextView.textStorage?.setAttributedString(
                NSAttributedString(
                    string: selectedVersionId == nil
                        ? "请先在左侧选择文件，并在上方版本时间线中点击任意版本查看原版排版预览或进行两版差异对比。"
                        : "正在读取历史版本内容...",
                    attributes: [
                        .font: NSFont.systemFont(ofSize: 12),
                        .foregroundColor: NSColor.secondaryLabelColor
                    ]
                )
            )
            return
        }

        if !preview.ok {
            quickLookView?.isHidden = true
            detailScrollView.isHidden = false
            detailSummaryLabel.stringValue = "预览失败"
            detailTextView.textStorage?.setAttributedString(
                NSAttributedString(
                    string: preview.error ?? preview.message,
                    attributes: [
                        .font: NSFont.systemFont(ofSize: 12),
                        .foregroundColor: NSColor.systemRed
                    ]
                )
            )
            return
        }

        let truncTag = preview.truncated ? " · 已截断保护" : ""
        let shaShort = preview.sha256.isEmpty ? "-" : String(preview.sha256.prefix(12))
        let summary = "\(preview.fileName) · 类型：\(preview.fileType) · SHA-256: \(shaShort)\(truncTag)"
        detailSummaryLabel.stringValue = summary
        detailSummaryLabel.toolTip = summary

        if preferQuickLook,
           let ql = quickLookView,
           let rawPath = preview.previewFilePath,
           !rawPath.isEmpty,
           FileManager.default.fileExists(atPath: rawPath) {
            detailScrollView.isHidden = true
            ql.isHidden = false
            ql.previewItem = URL(fileURLWithPath: rawPath) as NSURL
            ql.refreshPreviewItem()
            return
        }

        quickLookView?.isHidden = true
        detailScrollView.isHidden = false

        let attr = NSMutableAttributedString()
        if preview.truncated {
            attr.append(NSAttributedString(
                string: "提示：文件内容较长，预览已启用安全截断保护（恢复操作仍按完整原始字节执行并校验 SHA-256）。\n\n",
                attributes: [
                    .font: NSFont.systemFont(ofSize: 11, weight: .medium),
                    .foregroundColor: NSColor.systemOrange
                ]
            ))
        }
        attr.append(NSAttributedString(
            string: preview.previewText.isEmpty ? "（该版本内容为空或为二进制文件）" : preview.previewText,
            attributes: [
                .font: NSFont.monospacedSystemFont(ofSize: 12, weight: .regular),
                .foregroundColor: NSColor.labelColor
            ]
        ))
        detailTextView.textStorage?.setAttributedString(attr)
        detailTextView.scrollToBeginningOfDocument(nil)
    }

    private func renderDiffMode() {
        guard let diff = currentDiff else {
            detailSummaryLabel.stringValue = versions.count < 2 ? "至少需要 2 个版本才能对比" : "点击上方「对比两版」查看差异"
            detailTextView.textStorage?.setAttributedString(
                NSAttributedString(
                    string: versions.count < 2
                        ? "当前文件仅捕获 1 个版本，修改文件并重新扫描后即可进行两版差异对比。"
                        : "请在上方选择两个版本并点击「对比两版」。",
                    attributes: [
                        .font: NSFont.systemFont(ofSize: 12),
                        .foregroundColor: NSColor.secondaryLabelColor
                    ]
                )
            )
            return
        }

        if !diff.ok {
            detailSummaryLabel.stringValue = "对比失败"
            detailTextView.textStorage?.setAttributedString(
                NSAttributedString(
                    string: diff.error ?? "无法生成两版对比结果。",
                    attributes: [
                        .font: NSFont.systemFont(ofSize: 12),
                        .foregroundColor: NSColor.systemRed
                    ]
                )
            )
            return
        }

        let summaryText: String
        if !diff.summary.isEmpty {
            summaryText = diff.summary
        } else if !diff.cellChanges.isEmpty {
            summaryText = "Excel 单元格变更：共 \(diff.cellChanges.count) 处"
        } else {
            summaryText = "类型：\(diff.diffType) · 新增 +\(diff.addedCount) / 删除 -\(diff.removedCount)"
        }
        detailSummaryLabel.stringValue = summaryText
        detailSummaryLabel.toolTip = summaryText

        let rows = diff.pairedRows
        if !rows.isEmpty {
            sideBySide.isHidden = false
            if sideBySide.state == .on {
                paired.rootView = PairedChanges(rows:rows)
                paired.isHidden = false
                detailScrollView.isHidden = true
            }
        }
        let attr = buildDiffAttributedString(diff)
        detailTextView.textStorage?.setAttributedString(attr)
        detailTextView.scrollToBeginningOfDocument(nil)
    }

    private func buildDiffAttributedString(_ diff: FileVersionDiffResponse) -> NSAttributedString {
        let out = NSMutableAttributedString()
        let monoFont = NSFont.monospacedSystemFont(ofSize: 12, weight: .regular)
        let monoBold = NSFont.monospacedSystemFont(ofSize: 12, weight: .semibold)

        if !diff.cellChanges.isEmpty {
            out.append(NSAttributedString(
                string: "Excel 工作表单元格变更（共 \(diff.cellChanges.count) 处）：\n\n",
                attributes: [.font: NSFont.systemFont(ofSize: 12, weight: .semibold), .foregroundColor: NSColor.labelColor]
            ))
            for change in diff.cellChanges {
                let loc = "\(change.sheet)!\(change.cell): "
                out.append(NSAttributedString(string: loc, attributes: [.font: monoBold, .foregroundColor: PDMDesign.accentTint]))
                let beforeText = change.before.isEmpty ? "(空)" : change.before
                out.append(NSAttributedString(
                    string: " \(beforeText) ",
                    attributes: [
                        .font: monoFont,
                        .foregroundColor: NSColor.systemRed.withAlphaComponent(0.82),
                        .backgroundColor: NSColor.systemRed.withAlphaComponent(0.07),
                        .strikethroughStyle: NSUnderlineStyle.single.rawValue
                    ]
                ))
                out.append(NSAttributedString(string: "  →  ", attributes: [.font: monoBold, .foregroundColor: NSColor.secondaryLabelColor]))
                let afterText = change.after.isEmpty ? "(空)" : change.after
                out.append(NSAttributedString(
                    string: " \(afterText) ",
                    attributes: [
                        .font: monoBold,
                        .foregroundColor: NSColor.systemGreen.withAlphaComponent(0.86),
                        .backgroundColor: NSColor.systemGreen.withAlphaComponent(0.08)
                    ]
                ))
                out.append(NSAttributedString(string: "\n", attributes: [.font: monoFont]))
            }
            return out
        }

        if !diff.lines.isEmpty {
            for item in diff.lines {
                let kind = item.kind.lowercased()
                let prefix: String
                let fg: NSColor
                let bg: NSColor?
                if kind == "add" || kind == "added" || kind == "+" {
                    prefix = item.text.hasPrefix("+") ? "" : "+ "
                    fg = NSColor.systemGreen.withAlphaComponent(0.86)
                    bg = NSColor.systemGreen.withAlphaComponent(0.07)
                } else if kind == "del" || kind == "delete" || kind == "removed" || kind == "-" {
                    prefix = item.text.hasPrefix("-") ? "" : "- "
                    fg = NSColor.systemRed.withAlphaComponent(0.82)
                    bg = NSColor.systemRed.withAlphaComponent(0.07)
                } else if kind == "hunk" || item.text.hasPrefix("@@") {
                    prefix = ""
                    fg = PDMDesign.accentTint
                    bg = PDMDesign.accentTint.withAlphaComponent(0.07)
                } else {
                    prefix = item.text.hasPrefix(" ") ? "" : "  "
                    fg = .labelColor
                    bg = nil
                }
                var attrs: [NSAttributedString.Key: Any] = [.font: monoFont, .foregroundColor: fg]
                if let bg {
                    attrs[.backgroundColor] = bg
                }
                out.append(NSAttributedString(string: "\(prefix)\(item.text)\n", attributes: attrs))
            }
            return out
        }

        if !diff.unifiedDiff.isEmpty {
            for rawLine in diff.unifiedDiff.components(separatedBy: .newlines) {
                var attrs: [NSAttributedString.Key: Any] = [.font: monoFont, .foregroundColor: NSColor.labelColor]
                if rawLine.hasPrefix("+") && !rawLine.hasPrefix("+++") {
                    attrs[.foregroundColor] = NSColor.systemGreen.withAlphaComponent(0.86)
                    attrs[.backgroundColor] = NSColor.systemGreen.withAlphaComponent(0.07)
                } else if rawLine.hasPrefix("-") && !rawLine.hasPrefix("---") {
                    attrs[.foregroundColor] = NSColor.systemRed.withAlphaComponent(0.82)
                    attrs[.backgroundColor] = NSColor.systemRed.withAlphaComponent(0.07)
                } else if rawLine.hasPrefix("@@") {
                    attrs[.font] = monoBold
                    attrs[.foregroundColor] = PDMDesign.accentTint
                    attrs[.backgroundColor] = PDMDesign.accentTint.withAlphaComponent(0.07)
                }
                out.append(NSAttributedString(string: rawLine + "\n", attributes: attrs))
            }
            return out
        }

        out.append(NSAttributedString(
            string: diff.summary.isEmpty ? "两个版本内容完全一致，无差异。" : diff.summary,
            attributes: [.font: NSFont.systemFont(ofSize: 12), .foregroundColor: NSColor.secondaryLabelColor]
        ))
        return out
    }

    private func updateActionButtonsState() {
        let hasSelectedVersion = (selectedVersionId != nil && !(selectedVersionId?.isEmpty ?? true))
        let hasSelectedFile = (selectedFilePath != nil && !(selectedFilePath?.isEmpty ?? true))
        saveAsRestoreButton.isEnabled = hasSelectedVersion
        overwriteRestoreButton.isEnabled = hasSelectedVersion
        revealInFinderButton.isEnabled = hasSelectedFile
        applySecondaryButtonStyle(saveAsRestoreButton)
        applySecondaryButtonStyle(revealInFinderButton)
    }

    private func clearStack(_ stack: NSStackView) {
        for view in stack.arrangedSubviews {
            stack.removeArrangedSubview(view)
            view.removeFromSuperview()
        }
    }

    // MARK: - 数据加载动作

    private func loadVersions(for filePath: String) {
        versionsRequestSeq += 1
        let reqSeq = versionsRequestSeq
        let backend = PythonBridgeBackend(config: bridgeConfig)
        let vOffset = versionsOffset
        let pSize = pageSize
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.listFileVersions(filePath: filePath, limit: pSize, offset: vOffset)
            DispatchQueue.main.async {
                guard let self, reqSeq == self.versionsRequestSeq, self.selectedFilePath == filePath else { return }
                if resp.ok {
                    // A background refresh can finish after the user starts comparing.
                    // Keep the chosen pair only for an unchanged page of immutable IDs.
                    let keepComparison = self.pendingSelectVersionId == nil
                        && self.detailModeSegmented.selectedSegment == 2
                        && resp.versions.count >= 2
                        && self.versions.map({ $0.versionId }) == resp.versions.map({ $0.versionId })
                    self.versions = resp.versions
                    self.versionsTotal = max(resp.total, resp.versions.count)
                    if keepComparison {
                        return
                    }
                    self.diffRequestSeq += 1
                    let desiredVid = self.pendingSelectVersionId
                    self.pendingSelectVersionId = nil
                    if let desiredVid, let matchedVer = resp.versions.first(where: { $0.versionId == desiredVid }) {
                        self.selectedVersionId = matchedVer.versionId
                        self.currentDiff = nil
                        self.detailModeSegmented.selectedSegment = 0
                        self.renderVersionTimeline()
                        self.loadPreview(for: matchedVer.versionId)
                    } else if let first = resp.versions.first {
                        self.selectedVersionId = first.versionId
                        self.currentDiff = nil
                        self.detailModeSegmented.selectedSegment = 0
                        self.renderVersionTimeline()
                        self.loadPreview(for: first.versionId)
                    } else {
                        self.selectedVersionId = nil
                        self.currentPreview = nil
                        self.currentDiff = nil
                        self.quickLookView?.previewItem = nil
                        self.quickLookView?.isHidden = true
                        self.renderVersionTimeline()
                        self.renderDetailContent()
                    }
                } else {
                    self.setStatusBanner("加载版本时间线失败：\(resp.error ?? "未知错误")", color: .systemRed)
                }
            }
        }
    }

    private func loadPreview(for versionId: String) {
        previewRequestSeq += 1
        let reqSeq = previewRequestSeq
        let item = versions.first { $0.versionId == versionId }
        let hit = recentText.first { $0.id == versionId && $0.snapshot == item?.snapshotId && $0.value.sha256 == item?.sha256 }
        let backend = PythonBridgeBackend(config: bridgeConfig)
        currentPreview = nil
        quickLookView?.previewItem = nil
        renderDetailContent()
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let cached = hit.flatMap { entry -> FileVersionPreviewResponse? in
                guard let path = entry.value.previewFilePath,
                      let bytes = try? Data(contentsOf: URL(fileURLWithPath: path)),
                      SHA256.hash(data: bytes).map({String(format: "%02x", $0)}).joined() == entry.value.sha256 else { return nil }
                return entry.value
            }
            let resp = backend.previewFileVersion(versionId: versionId, cached: cached, snapshot: item?.snapshotId)
            DispatchQueue.main.async {
                guard let self, reqSeq == self.previewRequestSeq, self.selectedVersionId == versionId else {
                    if let stalePath = resp.previewFilePath, !stalePath.isEmpty, stalePath != cached?.previewFilePath {
                        PythonBridgeBackend.discardPreview(stalePath)
                    }
                    return
                }
                self.recentText.removeAll { $0.id == versionId }
                if resp.ok, resp.fileType == "text", !resp.truncated, resp.sizeBytes <= 262144,
                   resp.sha256 == item?.sha256, let snapshot = item?.snapshotId {
                    self.recentText.insert((versionId, snapshot, resp), at: 0)
                    if self.recentText.count > 8 { self.recentText.removeLast() }
                }
                self.currentPreview = resp
                if self.detailModeSegmented.selectedSegment == 0 || self.detailModeSegmented.selectedSegment == 1 {
                    self.renderDetailContent()
                }
            }
        }
    }

    private func persistWatchConfig(_ newConfig: WatchConfig, successHint: String, triggerInitialSync: Bool = false) {
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.saveWatchConfig(newConfig)
            DispatchQueue.main.async {
                guard let self else { return }
                if resp.ok {
                    self.clearSelectionAndPreview()
                    self.watchConfig = resp.config
                    self.repoStatus = resp.repoStatus
                    self.rebuildAutoWatchers()
                    self.renderTopBar()
                    self.setStatusBanner(successHint, color: .systemGreen)
                    if triggerInitialSync && !resp.config.watchDirs.isEmpty {
                        self.startBackgroundBatchSync(triggerType: "auto_watch", label: "首次自动建档")
                    } else {
                        self.filesOffset = 0
                        self.reloadFromBackend()
                    }
                } else {
                    self.setStatusBanner("保存监听配置失败：\(resp.error ?? "未知错误")", color: .systemRed)
                }
            }
        }
    }

    // MARK: - M7-2 后台分批自动建档（每批 150 个、合并单次低打扰能效核快照、绝不超时、实时展示进度）

    private func startBackgroundBatchSync(triggerType: String, label: String) {
        guard !watchConfig.watchDirs.isEmpty else { return }
        if isBatchSyncRunning { return }
        isBatchSyncRunning = true
        shouldStopBatchSync = false
        batchCapturedTotal = 0
        scanNowButton.isEnabled = false

        syncSpinner.isHidden = false
        syncSpinner.startAnimation(nil)
        syncProgressLabel.isHidden = false
        syncProgressLabel.textColor = PDMDesign.accentTint
        syncProgressLabel.stringValue = "\(label)中 · 正在扫描目录…"
        pauseSyncButton.isEnabled = true
        applySecondaryButtonStyle(pauseSyncButton)
        pauseSyncButton.isHidden = false

        runNextBatchSyncStep(triggerType: triggerType, label: label)
    }

    private func runNextBatchSyncStep(triggerType: String, label: String) {
        guard isBatchSyncRunning, !shouldStopBatchSync else {
            finishBackgroundBatchSync(paused: true, label: label, totalCandidates: 0, remaining: 0)
            return
        }
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let resp = backend.scanFileVersions(triggerType: triggerType, targetPaths: nil, maxCapturePerBatch: 150)
            DispatchQueue.main.async {
                guard let self else { return }
                if !resp.ok {
                    self.finishBackgroundBatchSync(paused: false, label: label, totalCandidates: 0, remaining: 0, errorMessage: resp.error)
                    return
                }
                self.batchCapturedTotal += resp.capturedVersions
                let total = max(resp.totalCandidates, resp.scannedFiles)
                let done = max(0, total - resp.remainingPending)
                if resp.capturedVersions > 0 {
                    self.reloadFromBackend()
                    self.onVersionDataMutated?()
                }
                if resp.remainingPending > 0 && !self.shouldStopBatchSync {
                    self.syncProgressLabel.stringValue = "\(label)中 · 已建档 \(done)/\(total) · 还剩 \(resp.remainingPending) 个"
                    self.setStatusBanner(
                        "\(label)进行中：本批新入库 \(resp.capturedVersions) 个（累计 \(self.batchCapturedTotal) 个），还剩 \(resp.remainingPending) 个，已跳过垃圾/超限 \(resp.excludedFiles + resp.skippedOversize) 个。",
                        color: .systemBlue
                    )
                    self.runNextBatchSyncStep(triggerType: triggerType, label: label)
                } else {
                    self.finishBackgroundBatchSync(
                        paused: self.shouldStopBatchSync && resp.remainingPending > 0,
                        label: label,
                        totalCandidates: total,
                        remaining: resp.remainingPending
                    )
                }
            }
        }
    }

    private func finishBackgroundBatchSync(
        paused: Bool,
        label: String,
        totalCandidates: Int,
        remaining: Int,
        errorMessage: String? = nil
    ) {
        isBatchSyncRunning = false
        shouldStopBatchSync = false
        scanNowButton.isEnabled = true
        syncSpinner.stopAnimation(nil)
        syncSpinner.isHidden = true
        pauseSyncButton.isHidden = true
        applySecondaryButtonStyle(pauseSyncButton)

        if let err = errorMessage, !err.isEmpty {
            syncProgressLabel.isHidden = false
            syncProgressLabel.textColor = .systemRed
            syncProgressLabel.stringValue = "\(label)中断"
            setStatusBanner("\(label)失败：\(err)", color: .systemRed)
            return
        }

        if paused {
            syncProgressLabel.isHidden = false
            syncProgressLabel.textColor = .systemOrange
            syncProgressLabel.stringValue = "已暂停（已入库 \(batchCapturedTotal) · 还剩 \(remaining)）"
            setStatusBanner("已暂停\(label)：已安全落库 \(batchCapturedTotal) 个文件（还剩 \(remaining) 个，随时可续扫）。", color: .systemOrange)
            return
        }

        syncProgressLabel.isHidden = false
        syncProgressLabel.textColor = .systemGreen
        syncProgressLabel.stringValue = "✓ 建档完成（共 \(totalCandidates) 个有效文档）"
        setStatusBanner(
            "\(label)完成：共检查 \(totalCandidates) 个有效文档，本次新入库 \(batchCapturedTotal) 个，后续保存将由 FSEvents 实时捕获。",
            color: .systemGreen
        )
        reloadFromBackend()
        onVersionDataMutated?()
    }

    @objc private func handlePauseBatchSyncClicked() {
        shouldStopBatchSync = true
        pauseSyncButton.isEnabled = false
        applySecondaryButtonStyle(pauseSyncButton)
        syncProgressLabel.stringValue = "正在完成当前批次并暂停…"
    }

    // MARK: - M7-2 原生 macOS FSEvents 递归目录监听（空闲零 CPU，三层内存预筛防臃肿）

    private static func canonicalPath(_ raw: String) -> String {
        URL(fileURLWithPath: (raw as NSString).expandingTildeInPath).standardizedFileURL.path
    }

    private static func standardDesktopPath() -> String {
        canonicalPath("~/Desktop")
    }

    private static func standardDocumentsPath() -> String {
        canonicalPath("~/Documents")
    }

    /// 自动探测 macOS 微信客户端接收文档目录（仅文档目录，绝不触碰任何加密聊天数据库）。
    private static func detectWeChatFileDirs() -> [String] {
        let fm = FileManager.default
        let home = NSHomeDirectory()
        var found: [String] = []
        // 1. 微信 4.x 新版结构：xwechat_files/<wxid>/msg/file
        let xwechatRoot = (home as NSString).appendingPathComponent("Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files")
        if let children = try? fm.contentsOfDirectory(atPath: xwechatRoot) {
            for child in children where !child.hasPrefix(".") {
                let cand = ((xwechatRoot as NSString).appendingPathComponent(child) as NSString).appendingPathComponent("msg/file")
                var isDir: ObjCBool = false
                if fm.fileExists(atPath: cand, isDirectory: &isDir), isDir.boolValue {
                    let canon = canonicalPath(cand)
                    if !found.contains(canon) { found.append(canon) }
                }
            }
        }
        // 2. 微信经典版结构：com.tencent.xinWeChat/<ver>/<hash>/Message/MessageTemp
        let legacyRoot = (home as NSString).appendingPathComponent("Library/Containers/com.tencent.xinWeChat/Data/Library/Application Support/com.tencent.xinWeChat")
        if let versions = try? fm.contentsOfDirectory(atPath: legacyRoot) {
            for ver in versions where !ver.hasPrefix(".") {
                let verPath = (legacyRoot as NSString).appendingPathComponent(ver)
                guard let hashes = try? fm.contentsOfDirectory(atPath: verPath) else { continue }
                for h in hashes where !h.hasPrefix(".") {
                    let cand = ((verPath as NSString).appendingPathComponent(h) as NSString).appendingPathComponent("Message/MessageTemp")
                    var isDir: ObjCBool = false
                    if fm.fileExists(atPath: cand, isDirectory: &isDir), isDir.boolValue {
                        let canon = canonicalPath(cand)
                        if !found.contains(canon) { found.append(canon) }
                    }
                }
            }
        }
        return found
    }

    /// 返回微信文档容器的默认起始路径（用于 macOS 隐私沙箱阻止自动枚举时，直接把选择框定位到微信目录门口）。
    private static func defaultWeChatContainerDir() -> URL? {
        let fm = FileManager.default
        let home = NSHomeDirectory()
        let candidates = [
            (home as NSString).appendingPathComponent("Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files"),
            (home as NSString).appendingPathComponent("Library/Containers/com.tencent.xinWeChat/Data/Documents"),
            (home as NSString).appendingPathComponent("Library/Containers/com.tencent.xinWeChat")
        ]
        for path in candidates {
            var isDir: ObjCBool = false
            if fm.fileExists(atPath: path, isDirectory: &isDir), isDir.boolValue {
                return URL(fileURLWithPath: path, isDirectory: true)
            }
        }
        return nil
    }

    private static let builtinExcludedDirNames: Set<String> = [
        ".git", ".svn", ".hg", "node_modules", "build", "dist", "__pycache__",
        ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache", ".cache",
        ".next", ".nuxt", "target", "DerivedData", "Pods", ".Trash", ".Spotlight-V100", ".fseventsd"
    ]

    private func shouldIgnoreInMemoryEvent(path: String) -> Bool {
        let url = URL(fileURLWithPath: path)
        let fname = url.lastPathComponent
        if fname.isEmpty || fname.hasPrefix("~$") || fname.hasPrefix("._") || fname == ".DS_Store" {
            return true
        }
        let lowName = fname.lowercased()
        for suf in [".tmp", ".temp", ".swp", ".swo", ".crdownload", ".part", ".download", ".lock"] {
            if lowName.hasSuffix(suf) { return true }
        }
        for comp in url.pathComponents {
            if Self.builtinExcludedDirNames.contains(comp) { return true }
            let lowComp = comp.lowercased()
            if lowComp.hasSuffix(".app") || lowComp.hasSuffix(".framework") || lowComp.hasSuffix(".xcodeproj") || lowComp.hasSuffix(".photoslibrary") {
                return true
            }
        }
        // 后缀预筛：若已确定是普通文件，非白名单后缀直接内存丢弃，零子进程唤醒
        var isDir: ObjCBool = false
        if FileManager.default.fileExists(atPath: path, isDirectory: &isDir), !isDir.boolValue {
            let ext = url.pathExtension.isEmpty ? "" : ".\(url.pathExtension.lowercased())"
            var allowed = Set(watchConfig.allowedExtensions.map { $0.lowercased() })
            if watchConfig.includeCodeFiles {
                for ce in WatchConfig.codeExtensions { allowed.insert(ce) }
            }
            if !allowed.contains(ext) {
                return true
            }
        }
        return false
    }

    private func stopAutoWatchers() {
        watchedRoots.removeAll()
        autoScanWorkItem?.cancel()
        autoScanWorkItem = nil
        if let stream = fsEventStream {
            FSEventStreamStop(stream)
            FSEventStreamInvalidate(stream)
            FSEventStreamRelease(stream)
            fsEventStream = nil
        }
        pendingPathsLock.lock()
        pendingChangedPaths.removeAll()
        pendingPathsLock.unlock()
    }

    private func rebuildAutoWatchers() {
        let fm = FileManager.default
        var roots: [String] = []
        for rawDir in watchConfig.watchDirs {
            let expanded = Self.canonicalPath(rawDir)
            var isDir: ObjCBool = false
            guard fm.fileExists(atPath: expanded, isDirectory: &isDir), isDir.boolValue else { continue }
            if !roots.contains(expanded) {
                roots.append(expanded)
            }
        }
        // A list refresh after capture must not cancel saves already queued
        // by the active stream. Rebind only if watched directories change.
        var identities: [String: UInt64] = [:]
        for root in roots {
            let attrs = try? fm.attributesOfItem(atPath: root)
            identities[root] = (attrs?[.systemFileNumber] as? NSNumber)?.uint64Value ?? 0
        }
        if fsEventStream != nil && identities == watchedRoots { return }
        stopAutoWatchers()
        guard !roots.isEmpty else { return }

        var context = FSEventStreamContext(
            version: 0,
            info: Unmanaged.passUnretained(self).toOpaque(),
            retain: nil,
            release: nil,
            copyDescription: nil
        )
        let callback: FSEventStreamCallback = { _, clientInfo, numEvents, eventPaths, _, _ in
            guard let clientInfo else { return }
            let view = Unmanaged<FileHistoryView>.fromOpaque(clientInfo).takeUnretainedValue()
            let pathsArray = Unmanaged<CFArray>.fromOpaque(eventPaths).takeUnretainedValue() as NSArray
            var relevant: [String] = []
            for idx in 0..<numEvents {
                if let p = pathsArray[idx] as? String, !view.shouldIgnoreInMemoryEvent(path: p) {
                    relevant.append(p)
                }
            }
            guard !relevant.isEmpty else { return }
            view.enqueueChangedPaths(relevant)
        }

        let flags = FSEventStreamCreateFlags(
            kFSEventStreamCreateFlagUseCFTypes
            | kFSEventStreamCreateFlagFileEvents
            | kFSEventStreamCreateFlagNoDefer
            | kFSEventStreamCreateFlagIgnoreSelf
        )
        guard let stream = FSEventStreamCreate(
            kCFAllocatorDefault,
            callback,
            &context,
            roots as CFArray,
            FSEventStreamEventId(kFSEventStreamEventIdSinceNow),
            0.16,
            flags
        ) else {
            return
        }
        FSEventStreamSetDispatchQueue(stream, fsEventQueue)
        guard FSEventStreamStart(stream) else {
            FSEventStreamInvalidate(stream)
            FSEventStreamRelease(stream)
            return
        }
        watchedRoots = identities
        fsEventStream = stream
    }

    private func enqueueChangedPaths(_ paths: [String]) {
        pendingPathsLock.lock()
        for p in paths {
            pendingChangedPaths.insert(p)
        }
        pendingPathsLock.unlock()
        DispatchQueue.main.async { [weak self] in
            self?.scheduleAutoScan()
        }
    }

    private func scheduleAutoScan() {
        autoScanWorkItem?.cancel()
        let work = DispatchWorkItem { [weak self] in
            self?.runAutoWatchScan()
        }
        autoScanWorkItem = work
        // Coalesce plain text saves. Keep the longer quiet period for Office
        // packages and bulk writes; staging still checks for concurrent changes.
        pendingPathsLock.lock()
        let paths = pendingChangedPaths
        pendingPathsLock.unlock()
        let texts = paths.filter { ["md", "txt"].contains(($0 as NSString).pathExtension.lowercased()) }
        // Atomic saves often include a temporary sibling and the parent directory.
        let smallTextBatch = texts.count == 1 && paths.count <= 6 && paths.allSatisfy {
            let ext = ($0 as NSString).pathExtension.lowercased()
            return ["md", "txt", "tmp", "part", "db", "swp", ""].contains(ext)
        }
        let delay = smallTextBatch ? 0.20 : 1.5
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private func runAutoWatchScan() {
        guard !isAutoScanning, !watchConfig.watchDirs.isEmpty else { return }
        pendingPathsLock.lock()
        let batch = Array(pendingChangedPaths)
        pendingChangedPaths.removeAll()
        pendingPathsLock.unlock()
        guard !batch.isEmpty else { return }

        isAutoScanning = true
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let resp = backend.scanFileVersions(triggerType: "auto_watch", targetPaths: batch)
            DispatchQueue.main.async {
                guard let self else { return }
                self.isAutoScanning = false
                if resp.ok && resp.capturedVersions > 0 {
                    self.setStatusBanner(
                        "FSEvents 递归监听已捕获 \(resp.capturedVersions) 个新保存版本（精准增量捕获）。",
                        color: .systemGreen
                    )
                    // This selected file is already visible and has just been
                    // captured. Do not serialize its timeline behind two list calls.
                    var refreshingPath: String?
                    if let path = self.selectedFilePath, self.pendingSelectFilePath == nil,
                       batch.contains(where: { Self.canonicalPath($0) == Self.canonicalPath(path) }) {
                        refreshingPath = path
                        self.loadVersions(for: path)
                    }
                    self.reloadFromBackend(refreshingPath: refreshingPath)
                    self.onVersionDataMutated?()
                }
                // 若扫描期间又有新变更入队，自动续跑一次
                self.pendingPathsLock.lock()
                let hasMore = !self.pendingChangedPaths.isEmpty
                self.pendingPathsLock.unlock()
                if hasMore {
                    self.scheduleAutoScan()
                }
            }
        }
    }

    @objc private func handleQuickDesktopToggled() {
        toggleQuickDirectory(path: Self.standardDesktopPath(), label: "桌面 (Desktop)", enabled: quickDesktopCheck.state == .on)
    }

    @objc private func handleQuickDocumentsToggled() {
        toggleQuickDirectory(path: Self.standardDocumentsPath(), label: "文稿 (Documents)", enabled: quickDocumentsCheck.state == .on)
    }

    @objc private func handleQuickWeChatDocsToggled() {
        let enabled = (quickWeChatDocsCheck.state == .on)
        let detected = Self.detectWeChatFileDirs()
        if enabled {
            if let first = detected.first {
                var updated = watchConfig
                for dir in detected {
                    if !updated.watchDirs.contains(where: { Self.canonicalPath($0) == dir }) {
                        updated.watchDirs.append(dir)
                    }
                }
                if updated.allowedExtensions.isEmpty {
                    updated.allowedExtensions = WatchConfig.docExtensions
                }
                persistWatchConfig(
                    updated,
                    successHint: "已开启「微信接收文档」监听（\(first)），仅追踪办公文档白名单，绝不触碰聊天库…",
                    triggerInitialSync: true
                )
            } else {
                let panel = NSOpenPanel()
                panel.title = "授权微信接收文档目录"
                panel.message = "受 macOS 跨应用容器隐私保护限制，需您一键确认微信接收文档目录（已为您定位至微信目录，直接点进 wxid_.../msg/file 或直接选 xwechat_files 即可；系统仅追踪办公文档，绝不碰聊天数据库）。"
                panel.prompt = "授权此文档目录"
                panel.canChooseFiles = false
                panel.canChooseDirectories = true
                panel.allowsMultipleSelection = false
                if let wxURL = Self.defaultWeChatContainerDir() {
                    panel.directoryURL = wxURL
                }
                guard panel.runModal() == .OK, let url = panel.url else {
                    quickWeChatDocsCheck.state = .off
                    return
                }
                toggleQuickDirectory(path: Self.canonicalPath(url.path), label: "微信接收文档", enabled: true)
            }
        } else {
            var updated = watchConfig
            let detectedSet = Set(detected)
            updated.watchDirs.removeAll { dir in
                let c = Self.canonicalPath(dir)
                return detectedSet.contains(c)
                    || c.lowercased().contains("xwechat_files")
                    || c.lowercased().contains("xinwechat")
            }
            persistWatchConfig(updated, successHint: "已关闭「微信接收文档」目录监听。")
        }
    }

    private func toggleQuickDirectory(path: String, label: String, enabled: Bool) {
        var updated = watchConfig
        if enabled {
            if !updated.watchDirs.contains(where: { Self.canonicalPath($0) == path }) {
                updated.watchDirs.append(path)
            }
            if updated.allowedExtensions.isEmpty {
                updated.allowedExtensions = WatchConfig.docExtensions
            }
            persistWatchConfig(
                updated,
                successHint: "已开启「\(label)」FSEvents 递归监听，正在后台自动分批建档…",
                triggerInitialSync: true
            )
        } else {
            updated.watchDirs.removeAll { Self.canonicalPath($0) == path }
            persistWatchConfig(
                updated,
                successHint: "已取消「\(label)」自动监听（已捕获的历史版本保留）。"
            )
        }
    }

    @objc private func handleFilesFilterChanged() {
        activeOnlyFilter = (filesFilterPopup.indexOfSelectedItem == 0)
        filesOffset = 0
        reloadFromBackend()
    }

    @objc private func handleFileSearchChanged() {
        activeFileSearchQuery = fileSearchField.stringValue
        filesOffset = 0
        renderFileList()
    }

    @objc private func handlePruneUntrackedClicked() {
        let countHint = untrackedCount > 0 ? " \(untrackedCount) 个" : ""
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = "清理未追踪的历史记录"
        alert.informativeText = "将从版本历史索引中移除当前未开启范围（如已取消的代码文件、已排除或移除目录）的\(countHint)旧记录。\n\n此操作绝不会删除你电脑磁盘上的任何原文件，确认继续吗？"
        alert.addButton(withTitle: "确认清理")
        alert.addButton(withTitle: "取消")
        guard alert.runModal() == .alertFirstButtonReturn else { return }

        pruneUntrackedButton.isEnabled = false
        applySecondaryButtonStyle(pruneUntrackedButton)
        setStatusBanner("正在清理未追踪文件的历史索引…", color: .systemBlue)
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.pruneUntrackedVersions()
            DispatchQueue.main.async {
                guard let self else { return }
                if resp.ok {
                    self.filesOffset = 0
                    self.setStatusBanner(
                        resp.message.isEmpty ? "已清理 \(resp.removedFiles) 个未追踪文件的 \(resp.removedVersions) 条记录。" : resp.message,
                        color: .systemGreen
                    )
                    self.reloadFromBackend()
                    self.onVersionDataMutated?()
                } else {
                    self.setStatusBanner("清理失败：\(resp.error ?? "未知错误")", color: .systemRed)
                    self.renderTopBar()
                }
            }
        }
    }

    @objc private func handleIncludeCodeToggled() {
        var updated = watchConfig
        let on = (includeCodeCheck.state == .on)
        updated.includeCodeFiles = on
        updated.allowedExtensions = on ? (WatchConfig.docExtensions + WatchConfig.codeExtensions) : WatchConfig.docExtensions
        persistWatchConfig(
            updated,
            successHint: on
                ? "已开启「包含代码文件」，正在后台自动补录代码文件…"
                : "已切换为仅监听纯文档（Office / WPS / PDF / MD / TXT / CSV），未追踪旧记录已自动隐藏。",
            triggerInitialSync: on
        )
    }

    @objc private func handleMaxFileSizeChanged() {
        let idx = maxFileSizePopup.indexOfSelectedItem
        guard idx >= 0 && idx < maxSizeOptionsMb.count else { return }
        var updated = watchConfig
        updated.maxFileSizeMb = maxSizeOptionsMb[idx]
        persistWatchConfig(
            updated,
            successHint: "已将单文件捕获上限更新为 \(updated.maxFileSizeMb) MB（超限文件自动跳过防臃肿）。"
        )
    }

    @objc private func handleFilesPrevPage() {
        guard filesOffset > 0 else { return }
        filesOffset = max(0, filesOffset - pageSize)
        reloadFromBackend()
    }

    @objc private func handleFilesNextPage() {
        let total = max(filesTotal, files.count)
        guard filesOffset + files.count < total else { return }
        filesOffset += pageSize
        reloadFromBackend()
    }

    @objc private func handleVersionsPrevPage() {
        guard versionsOffset > 0, let path = selectedFilePath else { return }
        versionsOffset = max(0, versionsOffset - pageSize)
        loadVersions(for: path)
    }

    @objc private func handleVersionsNextPage() {
        let total = max(versionsTotal, versions.count)
        guard versionsOffset + versions.count < total, let path = selectedFilePath else { return }
        versionsOffset += pageSize
        loadVersions(for: path)
    }

    // MARK: - 交互事件处理

    @objc private func handleScanNowClicked() {
        startBackgroundBatchSync(triggerType: "manual_scan", label: "手动查漏扫描")
    }

    @objc private func handleRefreshClicked() {
        reloadFromBackend()
    }

    @objc private func handleAddWatchDirClicked() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        panel.prompt = "授权监听目录"
        guard panel.runModal() == .OK else { return }

        var updated = watchConfig
        var added = 0
        for url in panel.urls {
            if !updated.watchDirs.contains(url.path) {
                updated.watchDirs.append(url.path)
                added += 1
            }
        }
        guard added > 0 else { return }
        persistWatchConfig(
            updated,
            successHint: "已添加 \(added) 个授权监听目录，正在后台自动分批建档…",
            triggerInitialSync: true
        )
    }

    @objc private func handleRemoveWatchDirClicked() {
        guard !watchConfig.watchDirs.isEmpty else { return }
        let idx = watchDirPopup.indexOfSelectedItem
        guard idx >= 0, idx < watchConfig.watchDirs.count else { return }
        var updated = watchConfig
        let removed = updated.watchDirs.remove(at: idx)
        persistWatchConfig(updated, successHint: "已从监听列表移除目录：\(removed)（已捕获的历史快照保留）。")
    }

    @objc private func handleAddExcludeDirClicked() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        panel.prompt = "添加排除目录"
        guard panel.runModal() == .OK else { return }

        var updated = watchConfig
        var added = 0
        for url in panel.urls {
            if !updated.excludedDirs.contains(url.path) {
                updated.excludedDirs.append(url.path)
                added += 1
            }
        }
        guard added > 0 else { return }
        persistWatchConfig(updated, successHint: "已添加 \(added) 个排除目录，扫描时将严格跳过。")
    }

    @objc private func handleFileSelected(_ sender: NSButton) {
        guard let path = sender.identifier?.rawValue, !path.isEmpty else { return }
        selectedFilePath = path
        versionsOffset = 0
        renderFileList()
        loadVersions(for: path)
    }

    @objc private func handleVersionSelected(_ sender: NSButton) {
        guard let vid = sender.identifier?.rawValue, !vid.isEmpty else { return }
        selectedVersionId = vid
        detailModeSegmented.selectedSegment = 0
        renderVersionTimeline()
        loadPreview(for: vid)
    }

    @objc private func handleDetailModeChanged() {
        if detailModeSegmented.selectedSegment == 2 && currentDiff == nil && versions.count >= 2 {
            handleCompareClicked()
        } else {
            renderDetailContent()
        }
    }

    @objc private func handleCompareClicked() {
        guard versions.count >= 2,
              let fromId = diffFromPopup.selectedItem?.representedObject as? String,
              let toId = diffToPopup.selectedItem?.representedObject as? String,
              !fromId.isEmpty, !toId.isEmpty else {
            return
        }
        diffRequestSeq += 1
        let reqSeq = diffRequestSeq
        let targetFile = selectedFilePath
        detailModeSegmented.selectedSegment = 2
        compareButton.isEnabled = false
        detailSummaryLabel.stringValue = "正在计算两版差异..."

        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.diffFileVersions(fromVersionId: fromId, toVersionId: toId)
            DispatchQueue.main.async {
                guard let self, reqSeq == self.diffRequestSeq, self.selectedFilePath == targetFile else { return }
                self.compareButton.isEnabled = (self.versions.count >= 2)
                self.currentDiff = resp
                self.renderDetailContent()
            }
        }
    }

    @objc private func handleSaveAsRestoreClicked() {
        guard let versionId = selectedVersionId,
              let ver = versions.first(where: { $0.versionId == versionId }) else { return }

        let panel = NSSavePanel()
        let baseName = URL(fileURLWithPath: ver.fileName).deletingPathExtension().lastPathComponent
        let ext = URL(fileURLWithPath: ver.fileName).pathExtension
        panel.nameFieldStringValue = ext.isEmpty
            ? "\(baseName)-\(ver.label)-恢复"
            : "\(baseName)-\(ver.label)-恢复.\(ext)"
        panel.prompt = "另存为恢复"
        guard panel.runModal() == .OK, let targetURL = panel.url else { return }

        executeRestore(versionId: versionId, mode: "copy", targetPath: targetURL.path)
    }

    @objc private func handleOverwriteRestoreClicked() {
        guard let versionId = selectedVersionId,
              let ver = versions.first(where: { $0.versionId == versionId }) else { return }

        let alert = NSAlert()
        alert.messageText = "恢复到 \(ver.label)（\(ver.capturedAt)）？"
        alert.informativeText = """
        安全保护机制：
        1. 覆盖原文件前，系统会先为当前磁盘文件自动拍一份「恢复前安全快照」；
        2. 恢复完成后会立即重算 SHA-256 并与版本记录（\(ver.shortSha256)）逐字节核对。

        目标文件：\(ver.filePath)
        """
        alert.alertStyle = .warning
        alert.addButton(withTitle: "备份当前稿并恢复")
        alert.addButton(withTitle: "取消")
        guard alert.runModal() == .alertFirstButtonReturn else { return }

        executeRestore(versionId: versionId, mode: "overwrite", targetPath: nil)
    }

    private func executeRestore(versionId: String, mode: String, targetPath: String?) {
        saveAsRestoreButton.isEnabled = false
        overwriteRestoreButton.isEnabled = false
        applySecondaryButtonStyle(saveAsRestoreButton)
        setStatusBanner(mode == "overwrite" ? "正在先自动备份当前稿并安全恢复..." : "正在另存为恢复并校验 SHA-256...", color: .systemBlue)

        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.restoreFileVersion(versionId: versionId, mode: mode, targetPath: targetPath)
            DispatchQueue.main.async {
                guard let self else { return }
                self.updateActionButtonsState()
                if resp.ok && resp.sha256Verified {
                    let backupTip = (resp.backupVersionId?.isEmpty == false)
                        ? "（已自动备份当前稿：\(resp.backupVersionId!)）"
                        : ""
                    let shaShort = String(resp.actualSha256.prefix(12))
                    let msg = "恢复成功且 SHA-256 逐字节校验通过（\(shaShort)）\(backupTip) → \(resp.restoredPath)"
                    self.setStatusBanner(msg, color: .systemGreen)
                    if mode == "overwrite", let path = self.selectedFilePath {
                        self.loadVersions(for: path)
                    }
                    self.onVersionDataMutated?()
                } else {
                    let err = resp.error ?? (resp.message.isEmpty ? "恢复失败或 SHA-256 校验不一致" : resp.message)
                    self.setStatusBanner("恢复失败：\(err)", color: .systemRed)
                }
            }
        }
    }

    @objc private func handleRevealInFinderClicked() {
        guard let path = selectedFilePath, !path.isEmpty else { return }
        let url = URL(fileURLWithPath: path)
        if FileManager.default.fileExists(atPath: path) {
            NSWorkspace.shared.activateFileViewerSelecting([url])
        } else {
            let dir = url.deletingLastPathComponent()
            if FileManager.default.fileExists(atPath: dir.path) {
                NSWorkspace.shared.open(dir)
            } else {
                setStatusBanner("原文件与目录均不存在，但历史版本仍可安全另存为恢复：\(path)", color: .systemOrange)
            }
        }
    }
}

private final class FileHistoryFlippedView: NSView {
    override var isFlipped: Bool { true }
}

extension FileHistoryView {
    func applyStudioStyle(_ style: StudioStyle) {
        let accent = PDMDesign.accentTint
        scanNowButton.bezelColor = accent.withAlphaComponent(0.12)
        scanNowButton.contentTintColor = accent
        compareButton.bezelColor = PDMDesign.mutedFill
        compareButton.contentTintColor = .labelColor
        syncProgressLabel.textColor = accent
        for button in [saveAsRestoreButton, revealInFinderButton, refreshButton, filesPrevButton, filesNextButton, versionsPrevButton, versionsNextButton, compareButton, addWatchDirButton, removeWatchDirButton, addExcludeDirButton, pruneUntrackedButton, pauseSyncButton] {
            button.bezelColor = PDMDesign.mutedFill
            button.contentTintColor = .labelColor
            applySecondaryButtonStyle(button)
        }
        overwriteRestoreButton.bezelColor = accent.withAlphaComponent(0.12)
        overwriteRestoreButton.contentTintColor = accent
        for box in [topCardBox,leftPaneBox,timelinePaneBox,detailPaneBox] {
            box.cornerRadius = PDMDesign.cardRadius
            box.borderColor = PDMDesign.line.withAlphaComponent(0.48)
            box.fillColor = PDMDesign.surface
        }
        setLayerBorderColor(detailScrollView, color: PDMDesign.line.withAlphaComponent(0.45))
        setLayerShadowColor(detailScrollView, color: NSColor.black.withAlphaComponent(0.10))
    }
}
