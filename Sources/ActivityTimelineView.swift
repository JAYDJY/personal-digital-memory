import SwiftUI
import AppKit
import Foundation

// MARK: - M7-3 过程记忆公开视图模型

public struct ActivityPrivacyState: Codable, Sendable, Equatable {
    public var browserSyncEnabled: Bool
    public var clipboardEnabled: Bool
    public var windowWatchEnabled: Bool
    public var windowFilterMode: String
    public var allowedApps: [String]
    public var excludedApps: [String]
    public var receiverPort: Int
    public var lastSyncSummary: String

    public init(
        browserSyncEnabled: Bool = false,
        clipboardEnabled: Bool = false,
        windowWatchEnabled: Bool = false,
        windowFilterMode: String = "whitelist",
        allowedApps: [String] = [],
        excludedApps: [String] = [],
        receiverPort: Int = 18766,
        lastSyncSummary: String = ""
    ) {
        self.browserSyncEnabled = browserSyncEnabled
        self.clipboardEnabled = clipboardEnabled
        self.windowWatchEnabled = windowWatchEnabled
        self.windowFilterMode = windowFilterMode
        self.allowedApps = allowedApps
        self.excludedApps = excludedApps
        self.receiverPort = receiverPort
        self.lastSyncSummary = lastSyncSummary
    }
}

public struct WorkflowItemVM: Codable, Sendable, Equatable {
    public var id: String
    public var kind: String
    public var sourceApp: String
    public var title: String
    public var content: String
    public var url: String?
    public var project: String
    public var durationSec: Int
    public var occurredAt: String
    public var canDelete: Bool

    public init(
        id: String,
        kind: String,
        sourceApp: String = "",
        title: String = "",
        content: String = "",
        url: String? = nil,
        project: String = "未分类",
        durationSec: Int = 0,
        occurredAt: String = "",
        canDelete: Bool = true
    ) {
        self.id = id
        self.kind = kind
        self.sourceApp = sourceApp
        self.title = title
        self.content = content
        self.url = url
        self.project = project
        self.durationSec = durationSec
        self.occurredAt = occurredAt
        self.canDelete = canDelete
    }
}

public struct WorkflowSessionVM: Codable, Sendable, Equatable {
    public var sessionId: String
    public var startedAt: String
    public var endedAt: String
    public var durationMinutes: Int
    public var primaryProject: String
    public var headline: String
    public var counts: [String: Int]
    public var items: [WorkflowItemVM]

    public init(
        sessionId: String,
        startedAt: String = "",
        endedAt: String = "",
        durationMinutes: Int = 0,
        primaryProject: String = "未分类",
        headline: String = "",
        counts: [String: Int] = [:],
        items: [WorkflowItemVM] = []
    ) {
        self.sessionId = sessionId
        self.startedAt = startedAt
        self.endedAt = endedAt
        self.durationMinutes = durationMinutes
        self.primaryProject = primaryProject
        self.headline = headline
        self.counts = counts
        self.items = items
    }
}

// MARK: - M7-3 过程记忆原生 AppKit 视图

/// M7-3「过程记忆」原生视图（纯 AppKit，严格 NSLayoutConstraint，无第三方依赖）：
/// - 顶部卡片：3 个隐私开关勾选框 + 立即同步浏览器 + 一键记一条 + Chrome 插件指引 + 刷新 + 时间范围/类型筛选；
/// - 左侧：工作流会话卡片列表（时间段、主项目、自动摘要标题、网页/剪贴板/手记/文档等数量）；
/// - 右侧：选中工作流内的完整串联事件时间线（彩色类型徽章、时间戳、正文预览、URL 可点击打开、单条删除按钮）。
public final class ActivityTimelineView: NSView, NSSplitViewDelegate {
    // MARK: - 公开回调闭包

    public var onPrivacyChanged: ((ActivityPrivacyState) -> Void)?
    public var onSyncBrowserClicked: (() -> Void)?
    public var onQuickNoteRequested: (() -> Void)?
    public var onDeleteItemClicked: ((String) -> Void)?
    public var onRefreshRequested: (() -> Void)?
    /// 回调参数：`(days, kindFilter)`；`days == 0` 表示全部时间，`kindFilter == ""` 表示全部类型
    public var onFilterChanged: ((Int, String) -> Void)?

    // MARK: - 内部状态

    private var privacyState = ActivityPrivacyState()
    private var sessions: [WorkflowSessionVM] = []
    private var selectedSessionId: String?
    private var isApplyingStateProgrammatically: Bool = false
    private var themeObserver: NSObjectProtocol?

    private let dayFilterOptions: [(label: String, days: Int)] = [
        ("近 1 天", 1),
        ("近 7 天", 7),
        ("近 30 天", 30),
        ("全部时间", 0)
    ]

    private let kindFilterOptions: [(label: String, kind: String)] = [
        ("全部类型", ""),
        ("网页", "browser_visit"),
        ("正文剪藏", "web_clip"),
        ("剪贴板", "clipboard"),
        ("窗口停留", "window_focus"),
        ("快速手记", "quick_note"),
        ("文档演变", "file_version"),
        ("AI对话", "ai_chat"),
        ("聊天记录", "wechat_chat")
    ]

    // MARK: - 顶部隐私总控与筛选控件

    private let browserSyncCheck = NSButton(checkboxWithTitle: "浏览器历史同步", target: nil, action: nil)
    private let clipboardCheck = NSButton(checkboxWithTitle: "剪贴板记忆", target: nil, action: nil)
    private let windowWatchCheck = NSButton(checkboxWithTitle: "窗口过程监听", target: nil, action: nil)
    /// Apple 风格的多选分段控件，内部复用原有开关状态与回调。
    private let privacySegment = NSSegmentedControl(
        labels: ["浏览器同步", "剪贴板", "窗口监听"],
        trackingMode: .selectAny,
        target: nil,
        action: nil
    )
    private let windowFilterModeButton = NSButton(title: "白名单模式", target: nil, action: nil)

    private let syncBrowserButton = NSButton(title: "立即同步浏览器", target: nil, action: nil)
    private let quickNoteButton = NSButton(title: "一键记一条", target: nil, action: nil)
    private let chromeGuideButton = NSButton(title: "Chrome 插件指引", target: nil, action: nil)
    private let refreshButton = NSButton(title: "刷新", target: nil, action: nil)

    private let rangePopup = NSPopUpButton()
    private let startDatePicker = NSDatePicker()
    private let endDatePicker = NSDatePicker()
    private let kindPopup = NSPopUpButton()
    private let syncSpinner = NSProgressIndicator()
    private let statusLabel = NSTextField(labelWithString: "所有监听默认关闭，仅在勾选后本机本地记录。")

    // 排序与日期筛选状态（默认全部最新在前：倒序 ↓）
    private var sessionsDescending: Bool = true
    private var timelineDescending: Bool = true
    private var customDateFilterActive: Bool = false

    // MARK: - 左右分栏控件

    private let splitView = NSSplitView()

    // 左侧：工作流会话列表
    private let sessionCountLabel = NSTextField(labelWithString: "0 个工作流")
    private let sessionOrderButton = NSButton(title: "倒序 ↓", target: nil, action: nil)
    private let sessionScrollView = NSScrollView()
    private let sessionDocumentView = ActivityTimelineFlippedView()
    private let sessionListStack = NSStackView()

    // 右侧：选中会话的事件时间线
    private let detailTitleLabel = NSTextField(labelWithString: "请选择左侧工作流会话")
    private let timelineOrderButton = NSButton(title: "倒序 ↓", target: nil, action: nil)
    private let detailMetaLabel = NSTextField(labelWithString: "")
    private let timelineScrollView = NSScrollView()
    private let timelineDocumentView = ActivityTimelineFlippedView()
    private let timelineListStack = NSStackView()

    // MARK: - 初始化

    public override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        setupUI()
        installThemeObserver()
        renderSessions()
        applyThemeAndAppearance()
    }

    deinit {
        if let themeObserver { NotificationCenter.default.removeObserver(themeObserver) }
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
        renderSessions()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    // MARK: - 公开状态更新 API

    public func applyPrivacyState(_ state: ActivityPrivacyState) {
        isApplyingStateProgrammatically = true
        privacyState = state
        browserSyncCheck.state = state.browserSyncEnabled ? .on : .off
        clipboardCheck.state = state.clipboardEnabled ? .on : .off
        windowWatchCheck.state = state.windowWatchEnabled ? .on : .off
        privacySegment.setSelected(state.browserSyncEnabled, forSegment: 0)
        privacySegment.setSelected(state.clipboardEnabled, forSegment: 1)
        privacySegment.setSelected(state.windowWatchEnabled, forSegment: 2)
        windowFilterModeButton.title = (state.windowFilterMode == "blacklist") ? "黑名单模式" : "白名单模式"
        applySecondaryButtonStyle(windowFilterModeButton)
        if !state.lastSyncSummary.isEmpty {
            statusLabel.textColor = .secondaryLabelColor
            statusLabel.stringValue = state.lastSyncSummary
        }
        isApplyingStateProgrammatically = false
    }

    public func updateSessions(_ newSessions: [WorkflowSessionVM], statusMessage: String? = nil) {
        sessions = newSessions
        if let currentId = selectedSessionId,
           newSessions.contains(where: { $0.sessionId == currentId }) {
            // 保留已选会话
        } else {
            selectedSessionId = newSessions.first?.sessionId
        }
        if let msg = statusMessage {
            statusLabel.textColor = .secondaryLabelColor
            statusLabel.stringValue = msg
        }
        renderSessions()
    }

    public func setSyncing(_ syncing: Bool, message: String? = nil) {
        syncBrowserButton.isEnabled = !syncing
        applySecondaryButtonStyle(syncBrowserButton)
        if syncing {
            syncSpinner.isHidden = false
            syncSpinner.startAnimation(nil)
        } else {
            syncSpinner.stopAnimation(nil)
            syncSpinner.isHidden = true
        }
        if let msg = message {
            statusLabel.textColor = .secondaryLabelColor
            statusLabel.stringValue = msg
        }
    }

    public func setStatusBanner(_ message: String, isError: Bool = false) {
        statusLabel.textColor = isError ? .systemRed : .secondaryLabelColor
        statusLabel.stringValue = message
    }

    public var currentSelectedDays: Int {
        let idx = rangePopup.indexOfSelectedItem
        guard idx >= 0, idx < dayFilterOptions.count else { return 7 }
        return dayFilterOptions[idx].days
    }

    public var currentSelectedKind: String {
        let idx = kindPopup.indexOfSelectedItem
        guard idx >= 0, idx < kindFilterOptions.count else { return "" }
        return kindFilterOptions[idx].kind
    }

    // MARK: - UI 构建（严格 NSLayoutConstraint）

    private func setupUI() {
        let topCard = buildTopControlCard()
        topCard.translatesAutoresizingMaskIntoConstraints = false

        splitView.isVertical = true
        splitView.dividerStyle = .thin
        splitView.delegate = self
        splitView.translatesAutoresizingMaskIntoConstraints = false

        let leftPane = buildLeftSessionsPane()
        let rightPane = buildRightTimelinePane()
        splitView.addArrangedSubview(leftPane)
        splitView.addArrangedSubview(rightPane)
        splitView.setHoldingPriority(.defaultHigh, forSubviewAt: 0)
        splitView.setHoldingPriority(.defaultLow, forSubviewAt: 1)

        topCard.setContentHuggingPriority(.required, for: .vertical)
        topCard.setContentCompressionResistancePriority(.required, for: .vertical)
        splitView.setContentHuggingPriority(.defaultLow, for: .vertical)
        splitView.setContentCompressionResistancePriority(.defaultLow, for: .vertical)

        addSubview(topCard)
        addSubview(splitView)

        NSLayoutConstraint.activate([
            topCard.topAnchor.constraint(equalTo: topAnchor),
            topCard.leadingAnchor.constraint(equalTo: leadingAnchor),
            topCard.trailingAnchor.constraint(equalTo: trailingAnchor),
            topCard.heightAnchor.constraint(lessThanOrEqualToConstant: 96),

            splitView.topAnchor.constraint(equalTo: topCard.bottomAnchor, constant: 10),
            splitView.leadingAnchor.constraint(equalTo: leadingAnchor),
            splitView.trailingAnchor.constraint(equalTo: trailingAnchor),
            splitView.bottomAnchor.constraint(equalTo: bottomAnchor),
            splitView.heightAnchor.constraint(greaterThanOrEqualToConstant: 320),
            leftPane.widthAnchor.constraint(greaterThanOrEqualToConstant: 250)
        ])
    }

    private func buildTopControlCard() -> NSBox {
        let box = makeCardBox(fillColor: PDMDesign.surface, cornerRadius: PDMDesign.cardRadius)

        // 第一行：隐私总控分段控件 + 操作按钮
        for check in [browserSyncCheck, clipboardCheck, windowWatchCheck] {
            check.font = NSFont.systemFont(ofSize: 12, weight: .medium)
            check.target = self
            check.action = #selector(handlePrivacyToggleChanged)
            check.setContentHuggingPriority(.required, for: .horizontal)
        }

        privacySegment.segmentStyle = .rounded
        privacySegment.controlSize = .small
        privacySegment.font = NSFont.systemFont(ofSize: 11.5, weight: .medium)
        privacySegment.setContentHuggingPriority(.required, for: .horizontal)
        privacySegment.target = self
        privacySegment.action = #selector(handlePrivacySegmentChanged)

        windowFilterModeButton.bezelStyle = .rounded
        windowFilterModeButton.controlSize = .small
        windowFilterModeButton.font = NSFont.systemFont(ofSize: 11.5, weight: .medium)
        windowFilterModeButton.toolTip = "点击切换「白名单模式（隐私优先）」或「黑名单模式（省心全记）」，并直接点选本机软件（按 Bundle ID 识别，改名不失效）"
        windowFilterModeButton.target = self
        windowFilterModeButton.action = #selector(handleWindowFilterSettingsClicked)
        windowFilterModeButton.setContentHuggingPriority(.required, for: .horizontal)
        windowFilterModeButton.setContentCompressionResistancePriority(.required, for: .horizontal)

        syncBrowserButton.bezelStyle = .rounded
        syncBrowserButton.controlSize = .small
        syncBrowserButton.target = self
        syncBrowserButton.action = #selector(handleSyncBrowserClicked)

        quickNoteButton.bezelStyle = .rounded
        quickNoteButton.controlSize = .small
        quickNoteButton.target = self
        quickNoteButton.action = #selector(handleQuickNoteClicked)

        chromeGuideButton.bezelStyle = .rounded
        chromeGuideButton.controlSize = .small
        chromeGuideButton.target = self
        chromeGuideButton.action = #selector(handleChromeGuideClicked)

        refreshButton.bezelStyle = .rounded
        refreshButton.controlSize = .small
        refreshButton.target = self
        refreshButton.action = #selector(handleRefreshClicked)

        let topSpacer = NSView()
        topSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        let topRow = NSStackView(views: [
            privacySegment,
            windowFilterModeButton,
            topSpacer,
            syncBrowserButton,
            quickNoteButton,
            chromeGuideButton,
            refreshButton
        ])
        topRow.orientation = .horizontal
        topRow.alignment = .centerY
        topRow.spacing = 10
        topRow.translatesAutoresizingMaskIntoConstraints = false

        // 第二行：时间范围/类型筛选 + 状态提示
        let rangeTitle = NSTextField(labelWithString: "时间范围：")
        rangeTitle.font = NSFont.systemFont(ofSize: 11.5)
        rangeTitle.textColor = .secondaryLabelColor
        rangeTitle.setContentHuggingPriority(.required, for: .horizontal)

        rangePopup.controlSize = .small
        rangePopup.font = NSFont.systemFont(ofSize: 11.5)
        rangePopup.addItems(withTitles: dayFilterOptions.map { $0.label })
        rangePopup.selectItem(at: 1) // 默认近 7 天
        rangePopup.target = self
        rangePopup.action = #selector(handleRangePopupChanged)
        rangePopup.setContentHuggingPriority(.required, for: .horizontal)

        let now = Date()
        let weekAgo = Calendar.current.date(byAdding: .day, value: -7, to: now) ?? now
        for (picker, initDate) in [(startDatePicker, weekAgo), (endDatePicker, now)] {
            picker.datePickerStyle = .textField
            picker.datePickerElements = .yearMonthDay
            picker.controlSize = .small
            picker.font = NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .regular)
            picker.dateValue = initDate
            picker.target = self
            picker.action = #selector(handleDateRangeChanged)
            picker.setContentHuggingPriority(.required, for: .horizontal)
        }
        let dashLabel = NSTextField(labelWithString: "至")
        dashLabel.font = NSFont.systemFont(ofSize: 11)
        dashLabel.textColor = .secondaryLabelColor
        dashLabel.setContentHuggingPriority(.required, for: .horizontal)

        let kindTitle = NSTextField(labelWithString: "类型：")
        kindTitle.font = NSFont.systemFont(ofSize: 11.5)
        kindTitle.textColor = .secondaryLabelColor
        kindTitle.setContentHuggingPriority(.required, for: .horizontal)

        kindPopup.controlSize = .small
        kindPopup.font = NSFont.systemFont(ofSize: 11.5)
        kindPopup.addItems(withTitles: kindFilterOptions.map { $0.label })
        kindPopup.selectItem(at: 0)
        kindPopup.target = self
        kindPopup.action = #selector(handleFilterChanged)
        kindPopup.setContentHuggingPriority(.required, for: .horizontal)

        syncSpinner.style = .spinning
        syncSpinner.controlSize = .small
        syncSpinner.isDisplayedWhenStopped = false
        syncSpinner.isHidden = true

        statusLabel.font = NSFont.systemFont(ofSize: 11.5)
        statusLabel.textColor = .secondaryLabelColor
        statusLabel.lineBreakMode = .byTruncatingTail
        statusLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        let filterRow = NSStackView(views: [
            rangeTitle,
            rangePopup,
            startDatePicker,
            dashLabel,
            endDatePicker,
            kindTitle,
            kindPopup,
            syncSpinner,
            statusLabel
        ])
        filterRow.orientation = .horizontal
        filterRow.alignment = .centerY
        filterRow.spacing = 8
        filterRow.translatesAutoresizingMaskIntoConstraints = false

        guard let content = box.contentView else { return box }

        content.addSubview(topRow)
        content.addSubview(filterRow)

        NSLayoutConstraint.activate([
            topRow.topAnchor.constraint(equalTo: content.topAnchor, constant: 10),
            topRow.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 12),
            topRow.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -12),

            filterRow.topAnchor.constraint(equalTo: topRow.bottomAnchor, constant: 8),
            filterRow.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 12),
            filterRow.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -12),
            filterRow.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -10)
        ])

        return box
    }

    private func buildLeftSessionsPane() -> NSBox {
        let box = makeCardBox(fillColor: PDMDesign.surface, cornerRadius: PDMDesign.cardRadius)
        guard let content = box.contentView else { return box }

        let titleLabel = NSTextField(labelWithString: "工作流会话")
        titleLabel.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
        titleLabel.setContentHuggingPriority(.required, for: .horizontal)

        sessionCountLabel.font = NSFont.systemFont(ofSize: 11.5)
        sessionCountLabel.textColor = .secondaryLabelColor
        sessionCountLabel.alignment = .right

        sessionOrderButton.bezelStyle = .rounded
        sessionOrderButton.controlSize = .mini
        sessionOrderButton.font = NSFont.systemFont(ofSize: 10.5)
        sessionOrderButton.toolTip = "切换左侧工作流按时间倒序（最新在前）或正序（最早在前）"
        sessionOrderButton.target = self
        sessionOrderButton.action = #selector(handleToggleSessionOrder)
        sessionOrderButton.setContentHuggingPriority(.required, for: .horizontal)

        let headerRow = NSStackView(views: [titleLabel, NSView(), sessionCountLabel, sessionOrderButton])
        headerRow.orientation = .horizontal
        headerRow.alignment = .centerY
        headerRow.translatesAutoresizingMaskIntoConstraints = false

        let divider = NSBox()
        divider.boxType = .separator
        divider.translatesAutoresizingMaskIntoConstraints = false

        configureVerticalScroll(
            scrollView: sessionScrollView,
            documentView: sessionDocumentView,
            stackView: sessionListStack,
            spacing: 8
        )

        content.addSubview(headerRow)
        content.addSubview(divider)
        content.addSubview(sessionScrollView)

        NSLayoutConstraint.activate([
            box.widthAnchor.constraint(greaterThanOrEqualToConstant: 260),

            headerRow.topAnchor.constraint(equalTo: content.topAnchor, constant: 10),
            headerRow.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 12),
            headerRow.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -12),

            divider.topAnchor.constraint(equalTo: headerRow.bottomAnchor, constant: 8),
            divider.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            divider.trailingAnchor.constraint(equalTo: content.trailingAnchor),

            sessionScrollView.topAnchor.constraint(equalTo: divider.bottomAnchor),
            sessionScrollView.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            sessionScrollView.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            sessionScrollView.bottomAnchor.constraint(equalTo: content.bottomAnchor)
        ])

        return box
    }

    private func buildRightTimelinePane() -> NSBox {
        let box = makeCardBox(fillColor: PDMDesign.surface, cornerRadius: PDMDesign.cardRadius)
        guard let content = box.contentView else { return box }

        detailTitleLabel.font = NSFont.systemFont(ofSize: 13.5, weight: .semibold)
        detailTitleLabel.lineBreakMode = .byTruncatingTail
        detailTitleLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        detailTitleLabel.translatesAutoresizingMaskIntoConstraints = false

        timelineOrderButton.bezelStyle = .rounded
        timelineOrderButton.controlSize = .small
        timelineOrderButton.font = NSFont.systemFont(ofSize: 11)
        timelineOrderButton.toolTip = "切换右侧时间线按时间倒序（最新在前）或正序（最早在前）"
        timelineOrderButton.target = self
        timelineOrderButton.action = #selector(handleToggleTimelineOrder)
        timelineOrderButton.setContentHuggingPriority(.required, for: .horizontal)
        timelineOrderButton.setContentCompressionResistancePriority(.required, for: .horizontal)
        timelineOrderButton.translatesAutoresizingMaskIntoConstraints = false

        detailMetaLabel.font = NSFont.systemFont(ofSize: 11.5)
        detailMetaLabel.textColor = .secondaryLabelColor
        detailMetaLabel.lineBreakMode = .byTruncatingTail
        detailMetaLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        detailMetaLabel.translatesAutoresizingMaskIntoConstraints = false

        let divider = NSBox()
        divider.boxType = .separator
        divider.translatesAutoresizingMaskIntoConstraints = false

        configureVerticalScroll(
            scrollView: timelineScrollView,
            documentView: timelineDocumentView,
            stackView: timelineListStack,
            spacing: 10
        )

        content.addSubview(detailTitleLabel)
        content.addSubview(timelineOrderButton)
        content.addSubview(detailMetaLabel)
        content.addSubview(divider)
        content.addSubview(timelineScrollView)

        NSLayoutConstraint.activate([
            box.widthAnchor.constraint(greaterThanOrEqualToConstant: 380),

            detailTitleLabel.topAnchor.constraint(equalTo: content.topAnchor, constant: 10),
            detailTitleLabel.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 14),
            detailTitleLabel.trailingAnchor.constraint(lessThanOrEqualTo: timelineOrderButton.leadingAnchor, constant: -8),

            timelineOrderButton.centerYAnchor.constraint(equalTo: detailTitleLabel.centerYAnchor),
            timelineOrderButton.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -14),

            detailMetaLabel.topAnchor.constraint(equalTo: detailTitleLabel.bottomAnchor, constant: 3),
            detailMetaLabel.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 14),
            detailMetaLabel.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -14),

            divider.topAnchor.constraint(equalTo: detailMetaLabel.bottomAnchor, constant: 8),
            divider.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            divider.trailingAnchor.constraint(equalTo: content.trailingAnchor),

            timelineScrollView.topAnchor.constraint(equalTo: divider.bottomAnchor),
            timelineScrollView.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            timelineScrollView.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            timelineScrollView.bottomAnchor.constraint(equalTo: content.bottomAnchor)
        ])

        return box
    }

    private func configureVerticalScroll(
        scrollView: NSScrollView,
        documentView: ActivityTimelineFlippedView,
        stackView: NSStackView,
        spacing: CGFloat
    ) {
        scrollView.hasVerticalScroller = true
        scrollView.hasHorizontalScroller = false
        scrollView.drawsBackground = false
        scrollView.borderType = .noBorder
        scrollView.autohidesScrollers = true
        scrollView.translatesAutoresizingMaskIntoConstraints = false

        documentView.translatesAutoresizingMaskIntoConstraints = false
        scrollView.documentView = documentView

        stackView.orientation = .vertical
        stackView.alignment = .leading
        stackView.spacing = spacing
        stackView.translatesAutoresizingMaskIntoConstraints = false
        documentView.addSubview(stackView)

        NSLayoutConstraint.activate([
            documentView.leadingAnchor.constraint(equalTo: scrollView.contentView.leadingAnchor),
            documentView.trailingAnchor.constraint(equalTo: scrollView.contentView.trailingAnchor),
            documentView.topAnchor.constraint(equalTo: scrollView.contentView.topAnchor),
            documentView.widthAnchor.constraint(equalTo: scrollView.contentView.widthAnchor),

            stackView.topAnchor.constraint(equalTo: documentView.topAnchor, constant: 10),
            stackView.leadingAnchor.constraint(equalTo: documentView.leadingAnchor, constant: 10),
            stackView.trailingAnchor.constraint(equalTo: documentView.trailingAnchor, constant: -10),
            stackView.bottomAnchor.constraint(equalTo: documentView.bottomAnchor, constant: -12)
        ])
    }

    // MARK: - 渲染左侧工作流列表与右侧时间线

    private var sessionCardsById: [String: ActivityClickableCardBox] = [:]

    private func visibleSessions() -> [WorkflowSessionVM] {
        var list = sessions
        if customDateFilterActive {
            let cal = Calendar.current
            let startDay = cal.startOfDay(for: min(startDatePicker.dateValue, endDatePicker.dateValue))
            let endBase = cal.startOfDay(for: max(startDatePicker.dateValue, endDatePicker.dateValue))
            let endDay = cal.date(byAdding: .day, value: 1, to: endBase) ?? endBase
            let iso1 = ISO8601DateFormatter()
            iso1.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
            let iso2 = ISO8601DateFormatter()
            iso2.formatOptions = [.withInternetDateTime]
            list = list.filter { s in
                let raw = s.endedAt.isEmpty ? s.startedAt : s.endedAt
                guard let dt = iso1.date(from: raw) ?? iso2.date(from: raw) else { return true }
                return dt >= startDay && dt < endDay
            }
        }
        list.sort { a, b in
            let ta = a.endedAt.isEmpty ? a.startedAt : a.endedAt
            let tb = b.endedAt.isEmpty ? b.startedAt : b.endedAt
            return sessionsDescending ? (ta > tb) : (ta < tb)
        }
        return list
    }

    private func renderSessions() {
        clearStack(sessionListStack)
        sessionCardsById.removeAll()
        let filtered = visibleSessions()
        sessionCountLabel.stringValue = "\(filtered.count) 个工作流"

        if filtered.isEmpty {
            let emptyCard = makeEmptyHintView(
                title: "暂无过程记忆工作流",
                subtitle: "可在顶部勾选开启浏览器历史同步 / 剪贴板记忆 / 窗口监听，或调整起止日期范围。"
            )
            sessionListStack.addArrangedSubview(emptyCard)
            emptyCard.widthAnchor.constraint(equalTo: sessionListStack.widthAnchor).isActive = true
            renderSelectedTimeline()
            return
        }

        if selectedSessionId == nil || !filtered.contains(where: { $0.sessionId == selectedSessionId }) {
            selectedSessionId = filtered.first?.sessionId
        }

        for session in filtered {
            let isSelected = (session.sessionId == selectedSessionId)
            let card = buildSessionCard(session: session, isSelected: isSelected)
            sessionCardsById[session.sessionId] = card
            sessionListStack.addArrangedSubview(card)
            card.widthAnchor.constraint(equalTo: sessionListStack.widthAnchor).isActive = true
        }

        renderSelectedTimeline()
    }

    /// 仅原地更新左侧选中卡片高亮样式，绝不重建列表、不重置滚动位置
    private func updateSessionCardSelection() {
        for (sid, card) in sessionCardsById {
            let isSelected = (sid == selectedSessionId)
            card.borderWidth = isSelected ? 1.5 : 1.0
            card.borderColor = isSelected ? PDMDesign.accentTint : PDMDesign.line
            card.fillColor = isSelected
                ? PDMDesign.accentTint.withAlphaComponent(0.14)
                : PDMDesign.surface
        }
        renderSelectedTimeline()
    }

    private func renderSelectedTimeline() {
        clearStack(timelineListStack)

        guard let session = sessions.first(where: { $0.sessionId == selectedSessionId }) else {
            detailTitleLabel.stringValue = "工作流串联时间线"
            detailMetaLabel.stringValue = "选择左侧工作流卡片查看完整串联的网页、剪贴板、窗口、手记、文档与 AI 对话事件"
            let emptyCard = makeEmptyHintView(
                title: "暂无选中事件",
                subtitle: "点击左侧任意工作流会话卡片，此处将按时间顺序展示该段工作流中的所有过程记录。"
            )
            timelineListStack.addArrangedSubview(emptyCard)
            emptyCard.widthAnchor.constraint(equalTo: timelineListStack.widthAnchor).isActive = true
            return
        }

        detailTitleLabel.stringValue = session.headline.isEmpty ? "工作流会话 · \(session.primaryProject)" : session.headline
        let timeRange = formatSessionRange(startedAt: session.startedAt, endedAt: session.endedAt, durationMinutes: session.durationMinutes)
        detailMetaLabel.stringValue = "\(timeRange)  ·  项目：\(session.primaryProject)  ·  共 \(session.items.count) 条串联记录"

        if session.items.isEmpty {
            let emptyCard = makeEmptyHintView(
                title: "当前筛选条件下无记录",
                subtitle: "可尝试切换顶部的事件类型或时间范围筛选。"
            )
            timelineListStack.addArrangedSubview(emptyCard)
            emptyCard.widthAnchor.constraint(equalTo: timelineListStack.widthAnchor).isActive = true
            return
        }

        let orderedItems = session.items.sorted { a, b in
            return timelineDescending ? (a.occurredAt > b.occurredAt) : (a.occurredAt < b.occurredAt)
        }
        let points = orderedItems.enumerated().compactMap { index, item -> SessionAxis.Event? in
            guard let date = parseISOToLocalDate(item.occurredAt) else { return nil }
            return SessionAxis.Event(label:item.sourceApp.isEmpty ? item.kind : item.sourceApp,
                start:date,duration:item.durationSec,title:formatTimestamp(item.occurredAt) + " " + item.title,index:index)
        }
        if !points.isEmpty {
            let chart = NSHostingView(rootView: SessionAxis(events:points) { [weak self] index in
                guard let stack = self?.timelineListStack, stack.arrangedSubviews.indices.contains(index+1) else { return }
                let card = stack.arrangedSubviews[index+1]
                card.scrollToVisible(card.bounds)
            })
            timelineListStack.addArrangedSubview(chart)
            chart.widthAnchor.constraint(equalTo:timelineListStack.widthAnchor).isActive = true
            chart.heightAnchor.constraint(equalToConstant:100).isActive = true
        }
        for item in orderedItems {
            let card = buildTimelineItemCard(item: item)
            timelineListStack.addArrangedSubview(card)
            card.widthAnchor.constraint(equalTo: timelineListStack.widthAnchor).isActive = true
        }
    }

    private func buildSessionCard(session: WorkflowSessionVM, isSelected: Bool) -> ActivityClickableCardBox {
        let card = ActivityClickableCardBox()
        card.boxType = .custom
        card.cornerRadius = PDMDesign.cardRadius
        card.borderWidth = isSelected ? 1.5 : 1.0
        card.borderColor = isSelected ? PDMDesign.accentTint : PDMDesign.line
        card.fillColor = isSelected
            ? PDMDesign.accentTint.withAlphaComponent(0.14)
            : PDMDesign.surface
        card.translatesAutoresizingMaskIntoConstraints = false
        card.onClicked = { [weak self] in
            self?.selectedSessionId = session.sessionId
            self?.updateSessionCardSelection()
        }

        guard let content = card.contentView else { return card }

        // 第一行：时间段 + 主项目标签
        let timeText = formatSessionRange(startedAt: session.startedAt, endedAt: session.endedAt, durationMinutes: session.durationMinutes)
        let timeLabel = NSTextField(labelWithString: timeText)
        timeLabel.font = NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .medium)
        timeLabel.textColor = .secondaryLabelColor
        timeLabel.lineBreakMode = .byTruncatingTail
        timeLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        let projectBadge = makeBadgeView(
            text: session.primaryProject.isEmpty ? "未分类" : session.primaryProject,
            tint: .systemBlue
        )

        let topRow = NSStackView(views: [timeLabel, NSView(), projectBadge])
        topRow.orientation = .horizontal
        topRow.alignment = .centerY
        topRow.spacing = 6
        topRow.translatesAutoresizingMaskIntoConstraints = false

        // 第二行：自动摘要标题
        let headlineText = session.headline.isEmpty ? "未命名工作流（\(session.items.count) 条记录）" : session.headline
        let headlineLabel = NSTextField(wrappingLabelWithString: headlineText)
        headlineLabel.font = NSFont.systemFont(ofSize: 12.5, weight: .semibold)
        headlineLabel.textColor = .labelColor
        headlineLabel.maximumNumberOfLines = 2
        headlineLabel.lineBreakMode = .byWordWrapping
        headlineLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        headlineLabel.translatesAutoresizingMaskIntoConstraints = false

        // 第三行：网页/剪贴板/手记/文档/AI数量汇总
        let countsSummary = formatSessionCounts(counts: session.counts, items: session.items)
        let countsLabel = NSTextField(wrappingLabelWithString: countsSummary)
        countsLabel.font = NSFont.systemFont(ofSize: 11)
        countsLabel.textColor = .secondaryLabelColor
        countsLabel.maximumNumberOfLines = 2
        countsLabel.lineBreakMode = .byWordWrapping
        countsLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        countsLabel.translatesAutoresizingMaskIntoConstraints = false

        content.addSubview(topRow)
        content.addSubview(headlineLabel)
        content.addSubview(countsLabel)

        NSLayoutConstraint.activate([
            topRow.topAnchor.constraint(equalTo: content.topAnchor, constant: 9),
            topRow.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 10),
            topRow.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -10),

            headlineLabel.topAnchor.constraint(equalTo: topRow.bottomAnchor, constant: 6),
            headlineLabel.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 10),
            headlineLabel.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -10),

            countsLabel.topAnchor.constraint(equalTo: headlineLabel.bottomAnchor, constant: 5),
            countsLabel.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 10),
            countsLabel.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -10),
            countsLabel.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -9)
        ])

        return card
    }

    private func buildTimelineItemCard(item: WorkflowItemVM) -> NSView {
        let card = makeCardBox(fillColor: PDMDesign.surface, cornerRadius: PDMDesign.cardRadius)
        guard let content = card.contentView else { return card }

        // 顶部元信息行：彩色类型徽章 + 来源/时长 + 时间戳 + 删除按钮
        let badgeMeta = Self.badgeStyle(for: item.kind)
        let typeBadge = makeBadgeView(text: badgeMeta.label, tint: badgeMeta.color)

        var metaParts: [String] = []
        if !item.sourceApp.isEmpty {
            metaParts.append(item.sourceApp)
        }
        if item.durationSec > 0 {
            metaParts.append(formatDuration(seconds: item.durationSec))
        }
        if !item.project.isEmpty && item.project != "未分类" {
            metaParts.append("#\(item.project)")
        }
        let metaLabel = NSTextField(labelWithString: metaParts.joined(separator: " · "))
        metaLabel.font = NSFont.systemFont(ofSize: 11)
        metaLabel.textColor = .secondaryLabelColor
        metaLabel.lineBreakMode = .byTruncatingTail
        metaLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        let timeLabel = NSTextField(labelWithString: formatTimestamp(item.occurredAt))
        timeLabel.font = NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .regular)
        timeLabel.textColor = .tertiaryLabelColor
        timeLabel.setContentHuggingPriority(.required, for: .horizontal)

        var headerViews: [NSView] = [typeBadge, metaLabel, NSView(), timeLabel]
        if item.kind == "clipboard" || item.kind == "quick_note" || item.kind == "web_clip" {
            let copyBtn = ActivityClosureButton(title: "复制") { [weak self] in
                let textToCopy = item.content.isEmpty ? item.title : item.content
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(textToCopy, forType: .string)
                self?.setStatusBanner("✓ 已复制到剪贴板：\(String(textToCopy.prefix(32)))")
            }
            copyBtn.bezelStyle = .rounded
            copyBtn.controlSize = .mini
            copyBtn.font = NSFont.systemFont(ofSize: 10.5)
            copyBtn.setContentHuggingPriority(.required, for: .horizontal)
            applySecondaryButtonStyle(copyBtn)
            headerViews.append(copyBtn)
        }
        if item.canDelete {
            let deleteBtn = ActivityClosureButton(title: "删除") { [weak self] in
                self?.onDeleteItemClicked?(item.id)
            }
            deleteBtn.bezelStyle = .rounded
            deleteBtn.controlSize = .mini
            deleteBtn.font = NSFont.systemFont(ofSize: 10.5)
            deleteBtn.contentTintColor = .systemRed
            applySecondaryButtonStyle(deleteBtn)
            deleteBtn.setContentHuggingPriority(.required, for: .horizontal)
            headerViews.append(deleteBtn)
        }

        let headerRow = NSStackView(views: headerViews)
        headerRow.orientation = .horizontal
        headerRow.alignment = .centerY
        headerRow.spacing = 6
        headerRow.translatesAutoresizingMaskIntoConstraints = false

        let bodyStack = NSStackView()
        bodyStack.orientation = .vertical
        bodyStack.alignment = .leading
        bodyStack.spacing = 5
        bodyStack.translatesAutoresizingMaskIntoConstraints = false

        if !item.title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            let titleLabel = NSTextField(wrappingLabelWithString: item.title)
            titleLabel.font = NSFont.systemFont(ofSize: 12.5, weight: .semibold)
            titleLabel.textColor = .labelColor
            titleLabel.maximumNumberOfLines = 2
            titleLabel.lineBreakMode = .byWordWrapping
            titleLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            bodyStack.addArrangedSubview(titleLabel)
            titleLabel.widthAnchor.constraint(equalTo: bodyStack.widthAnchor).isActive = true
        }

        let previewText = item.content.trimmingCharacters(in: .whitespacesAndNewlines)
        if !previewText.isEmpty {
            let clipped = previewText.count > 420 ? String(previewText.prefix(420)) + "…" : previewText
            let contentLabel = NSTextField(wrappingLabelWithString: clipped)
            contentLabel.font = NSFont.systemFont(ofSize: 12)
            contentLabel.textColor = .secondaryLabelColor
            contentLabel.maximumNumberOfLines = 6
            contentLabel.lineBreakMode = .byWordWrapping
            contentLabel.isSelectable = true
            contentLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            bodyStack.addArrangedSubview(contentLabel)
            contentLabel.widthAnchor.constraint(equalTo: bodyStack.widthAnchor).isActive = true
        }

        if let rawUrl = item.url?.trimmingCharacters(in: .whitespacesAndNewlines),
           !rawUrl.isEmpty,
           let parsedUrl = URL(string: rawUrl) {
            let displayUrl = rawUrl.count > 96 ? String(rawUrl.prefix(96)) + "…" : rawUrl
            let urlButton = ActivityClosureButton(title: displayUrl) {
                NSWorkspace.shared.open(parsedUrl)
            }
            urlButton.isBordered = false
            urlButton.alignment = .left
            urlButton.font = NSFont.systemFont(ofSize: 11.5)
            urlButton.contentTintColor = .linkColor
            urlButton.lineBreakMode = .byTruncatingMiddle
            urlButton.toolTip = rawUrl
            urlButton.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            bodyStack.addArrangedSubview(urlButton)
            urlButton.widthAnchor.constraint(lessThanOrEqualTo: bodyStack.widthAnchor).isActive = true
        }

        content.addSubview(headerRow)
        content.addSubview(bodyStack)

        NSLayoutConstraint.activate([
            headerRow.topAnchor.constraint(equalTo: content.topAnchor, constant: 9),
            headerRow.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 12),
            headerRow.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -12),

            bodyStack.topAnchor.constraint(equalTo: headerRow.bottomAnchor, constant: 6),
            bodyStack.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 12),
            bodyStack.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -12),
            bodyStack.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -10)
        ])

        return card
    }

    // MARK: - 交互响应

    private struct InstalledAppEntry {
        let name: String
        let bundleId: String
        var entryKey: String { bundleId.isEmpty ? name : "\(name)|\(bundleId)" }
    }

    private func discoverInstalledApps() -> [InstalledAppEntry] {
        var byKey: [String: InstalledAppEntry] = [:]
        // 1. 当前正在运行的常规桌面 App
        for app in NSWorkspace.shared.runningApplications where app.activationPolicy == .regular {
            let name = (app.localizedName ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let bid = (app.bundleIdentifier ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !name.isEmpty else { continue }
            let dedup = bid.isEmpty ? name.lowercased() : bid.lowercased()
            byKey[dedup] = InstalledAppEntry(name: name, bundleId: bid)
        }
        // 2. 扫描 /Applications 与 ~/Applications 已安装软件（读取原生 Bundle ID，改名后依然精准识别）
        let fm = FileManager.default
        let appDirs = [
            "/Applications",
            (NSHomeDirectory() as NSString).appendingPathComponent("Applications")
        ]
        for dir in appDirs {
            guard let items = try? fm.contentsOfDirectory(atPath: dir) else { continue }
            for item in items where item.hasSuffix(".app") {
                let fullPath = (dir as NSString).appendingPathComponent(item)
                let bundle = Bundle(path: fullPath)
                let bid = (bundle?.bundleIdentifier ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let displayName = (bundle?.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String)
                    ?? (bundle?.object(forInfoDictionaryKey: "CFBundleName") as? String)
                    ?? (item as NSString).deletingPathExtension
                let cleanName = displayName.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !cleanName.isEmpty else { continue }
                let dedup = bid.isEmpty ? cleanName.lowercased() : bid.lowercased()
                if byKey[dedup] == nil {
                    byKey[dedup] = InstalledAppEntry(name: cleanName, bundleId: bid)
                }
            }
        }
        return byKey.values.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }

    @objc private func handleWindowFilterSettingsClicked() {
        let alert = NSAlert()
        alert.messageText = "窗口监听模式与软件名单（直接点选，改名不失效）"
        alert.informativeText = "按系统唯一 Bundle ID 识别应用（例如把 Google Chrome 改名成「谷歌」也能精准识别）。"

        let panelW: CGFloat = 460
        let panelH: CGFloat = 320
        let container = NSView(frame: NSRect(x: 0, y: 0, width: panelW, height: panelH))

        let modeSeg = NSSegmentedControl(
            labels: ["白名单模式（隐私优先：仅记勾选）", "黑名单模式（省心全记：排除勾选）"],
            trackingMode: .selectOne,
            target: nil,
            action: nil
        )
        modeSeg.selectedSegment = (privacyState.windowFilterMode == "blacklist") ? 1 : 0
        modeSeg.frame = NSRect(x: 0, y: panelH - 30, width: panelW, height: 26)
        container.addSubview(modeSeg)

        let hintLabel = NSTextField(labelWithString: "")
        hintLabel.font = NSFont.systemFont(ofSize: 11.5)
        hintLabel.textColor = .secondaryLabelColor
        hintLabel.frame = NSRect(x: 0, y: panelH - 54, width: panelW, height: 18)
        container.addSubview(hintLabel)

        let scroll = NSScrollView(frame: NSRect(x: 0, y: 36, width: panelW, height: panelH - 96))
        scroll.hasVerticalScroller = true
        scroll.borderType = .bezelBorder
        container.addSubview(scroll)

        var allApps = discoverInstalledApps()
        var whitelistSet = Set(privacyState.allowedApps.map { $0.lowercased() })
        var blacklistSet = Set(
            (privacyState.excludedApps.isEmpty
                ? ["微信", "WeChat", "QQ", "1Password", "Bitwarden", "钥匙串访问", "Clash", "系统设置"]
                : privacyState.excludedApps
            ).map { $0.lowercased() }
        )

        func isAppChecked(_ app: InstalledAppEntry, inSet set: Set<String>) -> Bool {
            let n = app.name.lowercased()
            let b = app.bundleId.lowercased()
            let k = app.entryKey.lowercased()
            if set.contains(k) || set.contains(n) || (!b.isEmpty && set.contains(b)) { return true }
            return set.contains { entry in
                if entry.contains("|") {
                    let parts = entry.split(separator: "|", maxSplits: 1).map(String.init)
                    return (!b.isEmpty && parts.count > 1 && parts[1] == b) || parts[0] == n
                }
                return (!b.isEmpty && b.contains(entry)) || n.contains(entry)
            }
        }

        var checkButtons: [(app: InstalledAppEntry, btn: NSButton)] = []

        func rebuildChecklist() {
            let isBlacklist = (modeSeg.selectedSegment == 1)
            hintLabel.stringValue = isBlacklist
                ? "勾选你不想被记录的软件（已自动按 Bundle ID 绑定，改名不影响）："
                : "勾选你允许被记录的工作/学习软件（未勾选的软件一律不记录）："

            let activeSet = isBlacklist ? blacklistSet : whitelistSet
            let sortedApps = allApps.sorted { a, b in
                let ca = isAppChecked(a, inSet: activeSet)
                let cb = isAppChecked(b, inSet: activeSet)
                if ca != cb { return ca && !cb }
                return a.name.localizedCaseInsensitiveCompare(b.name) == .orderedAscending
            }

            let rowH: CGFloat = 24
            let docH = max(scroll.contentSize.height, CGFloat(sortedApps.count) * rowH + 12)
            let doc = ActivityTimelineFlippedView(frame: NSRect(x: 0, y: 0, width: panelW - 18, height: docH))
            checkButtons.removeAll()

            for (idx, app) in sortedApps.enumerated() {
                let bidTag = app.bundleId.isEmpty ? "" : "  (\(app.bundleId))"
                let btn = NSButton(checkboxWithTitle: "\(app.name)\(bidTag)", target: nil, action: nil)
                btn.font = NSFont.systemFont(ofSize: 12)
                btn.state = isAppChecked(app, inSet: activeSet) ? .on : .off
                btn.frame = NSRect(x: 8, y: 6 + CGFloat(idx) * rowH, width: panelW - 34, height: 20)
                doc.addSubview(btn)
                checkButtons.append((app, btn))
            }
            scroll.documentView = doc
        }

        func commitCurrentChecks() {
            let isBlacklist = (modeSeg.selectedSegment == 1)
            var next: [String] = []
            for pair in checkButtons where pair.btn.state == .on {
                next.append(pair.app.entryKey)
            }
            if isBlacklist {
                blacklistSet = Set(next.map { $0.lowercased() })
                privacyState.excludedApps = next
            } else {
                whitelistSet = Set(next.map { $0.lowercased() })
                privacyState.allowedApps = next
            }
        }

        let segHandler = ActivityClosureTarget {
            // 切换模式前暂存当前模式勾选，再渲染另一模式列表
            let wasBlacklist = (modeSeg.selectedSegment == 0) // 已切完，原模式相反
            var prev: [String] = []
            for pair in checkButtons where pair.btn.state == .on {
                prev.append(pair.app.entryKey)
            }
            if wasBlacklist {
                blacklistSet = Set(prev.map { $0.lowercased() })
                self.privacyState.excludedApps = prev
            } else {
                whitelistSet = Set(prev.map { $0.lowercased() })
                self.privacyState.allowedApps = prev
            }
            rebuildChecklist()
        }
        modeSeg.target = segHandler
        modeSeg.action = #selector(ActivityClosureTarget.invoke)

        let pickAppBtn = ActivityClosureButton(title: "+ 从访达选择其他 App…") {
            let openPanel = NSOpenPanel()
            openPanel.canChooseFiles = true
            openPanel.canChooseDirectories = false
            openPanel.allowsMultipleSelection = true
            openPanel.directoryURL = URL(fileURLWithPath: "/Applications")
            openPanel.prompt = "添加到名单"
            guard openPanel.runModal() == .OK else { return }
            commitCurrentChecks()
            let isBlacklist = (modeSeg.selectedSegment == 1)
            for url in openPanel.urls where url.pathExtension.lowercased() == "app" {
                let bundle = Bundle(url: url)
                let bid = (bundle?.bundleIdentifier ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let name = (bundle?.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String)
                    ?? (bundle?.object(forInfoDictionaryKey: "CFBundleName") as? String)
                    ?? url.deletingPathExtension().lastPathComponent
                let entry = InstalledAppEntry(name: name, bundleId: bid)
                if !allApps.contains(where: { $0.entryKey.lowercased() == entry.entryKey.lowercased() }) {
                    allApps.append(entry)
                }
                if isBlacklist {
                    blacklistSet.insert(entry.entryKey.lowercased())
                } else {
                    whitelistSet.insert(entry.entryKey.lowercased())
                }
            }
            rebuildChecklist()
        }
        pickAppBtn.bezelStyle = .rounded
        pickAppBtn.controlSize = .small
        pickAppBtn.frame = NSRect(x: 0, y: 2, width: 170, height: 26)
        container.addSubview(pickAppBtn)

        rebuildChecklist()

        alert.accessoryView = container
        alert.addButton(withTitle: "保存设置")
        alert.addButton(withTitle: "取消")

        let modalResp = alert.runModal()
        _ = segHandler // 保持强引用直至弹窗关闭
        guard modalResp == .alertFirstButtonReturn else { return }

        commitCurrentChecks()
        privacyState.windowFilterMode = (modeSeg.selectedSegment == 1) ? "blacklist" : "whitelist"
        windowFilterModeButton.title = (privacyState.windowFilterMode == "blacklist") ? "黑名单模式" : "白名单模式"
        applySecondaryButtonStyle(windowFilterModeButton)
        onPrivacyChanged?(privacyState)
    }

    @objc private func handlePrivacySegmentChanged() {
        browserSyncCheck.state = privacySegment.isSelected(forSegment: 0) ? .on : .off
        clipboardCheck.state = privacySegment.isSelected(forSegment: 1) ? .on : .off
        windowWatchCheck.state = privacySegment.isSelected(forSegment: 2) ? .on : .off
        handlePrivacyToggleChanged()
    }

    @objc private func handlePrivacyToggleChanged() {
        guard !isApplyingStateProgrammatically else { return }
        privacyState.browserSyncEnabled = (browserSyncCheck.state == .on)
        privacyState.clipboardEnabled = (clipboardCheck.state == .on)
        privacyState.windowWatchEnabled = (windowWatchCheck.state == .on)
        onPrivacyChanged?(privacyState)
    }

    @objc private func handleSyncBrowserClicked() {
        onSyncBrowserClicked?()
    }

    @objc private func handleQuickNoteClicked() {
        onQuickNoteRequested?()
    }

    @objc private func handleRefreshClicked() {
        onRefreshRequested?()
    }

    @objc private func handleRangePopupChanged() {
        customDateFilterActive = false
        let days = currentSelectedDays
        let now = Date()
        endDatePicker.dateValue = now
        if days > 0 {
            startDatePicker.dateValue = Calendar.current.date(byAdding: .day, value: -days, to: now) ?? now
        } else {
            startDatePicker.dateValue = Calendar.current.date(byAdding: .year, value: -1, to: now) ?? now
        }
        onFilterChanged?(days, currentSelectedKind)
    }

    @objc private func handleDateRangeChanged() {
        customDateFilterActive = true
        // 若用户选了比当前拉取窗口更早的起止日期，先确保加载足够天数，再按起止日期精确过滤
        let daysSpan = max(1, Calendar.current.dateComponents([.day], from: min(startDatePicker.dateValue, endDatePicker.dateValue), to: Date()).day ?? 30) + 2
        if currentSelectedDays > 0 && daysSpan > currentSelectedDays {
            rangePopup.selectItem(at: dayFilterOptions.count - 1) // 切到全部时间再按起止日期过滤
            onFilterChanged?(0, currentSelectedKind)
        } else {
            renderSessions()
        }
    }

    @objc private func handleToggleSessionOrder() {
        sessionsDescending.toggle()
        sessionOrderButton.title = sessionsDescending ? "倒序 ↓" : "顺序 ↑"
        applySecondaryButtonStyle(sessionOrderButton)
        renderSessions()
    }

    @objc private func handleToggleTimelineOrder() {
        timelineDescending.toggle()
        timelineOrderButton.title = timelineDescending ? "倒序 ↓" : "顺序 ↑"
        applySecondaryButtonStyle(timelineOrderButton)
        renderSelectedTimeline()
    }

    @objc private func handleFilterChanged() {
        onFilterChanged?(currentSelectedDays, currentSelectedKind)
    }

    @objc private func handleChromeGuideClicked() {
        let port = privacyState.receiverPort > 0 ? privacyState.receiverPort : 18766
        let alert = NSAlert()
        alert.messageText = "Chrome 网页正文剪藏插件加载指引"
        alert.informativeText = """
        安装轻量 Chrome 扩展后，可一键剪藏当前网页正文或高亮选段到「过程记忆」：

        1. 打开 Chrome 地址栏并访问：chrome://extensions
        2. 开启页面右上角的「开发者模式」开关
        3. 点击左上角「加载已解压的扩展程序」
        4. 选择本软件配套目录中的 ChromeExtension 文件夹
        5. 点击浏览器右上角扩展图标即可一键剪藏当前页面正文

        隐私说明：插件仅向本机环回地址 http://127.0.0.1:\(port)/clip 发送数据，不经过任何外部服务器；密码页与敏感域名会自动忽略。
        """
        alert.alertStyle = .informational
        alert.addButton(withTitle: "知道了")
        if let hostWindow = window {
            alert.beginSheetModal(for: hostWindow, completionHandler: nil)
        } else {
            alert.runModal()
        }
    }

    // MARK: - NSSplitViewDelegate

    public func splitView(_ splitView: NSSplitView, constrainMinCoordinate proposedMinimumPosition: CGFloat, ofSubviewAt dividerIndex: Int) -> CGFloat {
        return max(proposedMinimumPosition, 260)
    }

    public func splitView(_ splitView: NSSplitView, constrainMaxCoordinate proposedMaximumPosition: CGFloat, ofSubviewAt dividerIndex: Int) -> CGFloat {
        return min(proposedMaximumPosition, max(320, splitView.bounds.width - 380))
    }

    // MARK: - 样式与格式化辅助

    private func setLayerBackgroundColor(_ view: NSView, color: NSColor) {
        view.wantsLayer = true
        effectiveAppearance.performAsCurrentDrawingAppearance {
            view.layer?.backgroundColor = color.cgColor
        }
    }

    private func makeCardBox(fillColor: NSColor, cornerRadius: CGFloat) -> NSBox {
        let box = NSBox()
        box.boxType = .custom
        box.cornerRadius = cornerRadius
        box.borderWidth = 0.5
        box.borderColor = PDMDesign.line.withAlphaComponent(0.55)
        box.fillColor = fillColor
        box.contentViewMargins = NSSize(width: 14, height: 12)
        box.translatesAutoresizingMaskIntoConstraints = false
        return box
    }

    private func makeBadgeView(text: String, tint: NSColor) -> NSView {
        let container = NSBox()
        container.boxType = .custom
        container.cornerRadius = PDMDesign.smallRadius
        container.borderWidth = 0
        container.fillColor = tint.withAlphaComponent(0.16)
        container.translatesAutoresizingMaskIntoConstraints = false
        container.setContentHuggingPriority(.required, for: .horizontal)

        let label = NSTextField(labelWithString: text)
        label.font = NSFont.systemFont(ofSize: 10.5, weight: .semibold)
        label.textColor = tint
        label.translatesAutoresizingMaskIntoConstraints = false
        label.setContentHuggingPriority(.required, for: .horizontal)

        guard let wrapper = container.contentView else { return container }
        wrapper.addSubview(label)

        NSLayoutConstraint.activate([
            label.topAnchor.constraint(equalTo: wrapper.topAnchor, constant: 2),
            label.bottomAnchor.constraint(equalTo: wrapper.bottomAnchor, constant: -2),
            label.leadingAnchor.constraint(equalTo: wrapper.leadingAnchor, constant: 6),
            label.trailingAnchor.constraint(equalTo: wrapper.trailingAnchor, constant: -6)
        ])

        return container
    }

    private func makeEmptyHintView(title: String, subtitle: String) -> NSView {
        let card = makeCardBox(fillColor: PDMDesign.surface, cornerRadius: PDMDesign.cardRadius)
        guard let content = card.contentView else { return card }

        let titleLbl = NSTextField(labelWithString: title)
        titleLbl.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
        titleLbl.textColor = .secondaryLabelColor
        titleLbl.translatesAutoresizingMaskIntoConstraints = false

        let subLbl = NSTextField(wrappingLabelWithString: subtitle)
        subLbl.font = NSFont.systemFont(ofSize: 11.5)
        subLbl.textColor = .tertiaryLabelColor
        subLbl.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        subLbl.translatesAutoresizingMaskIntoConstraints = false

        content.addSubview(titleLbl)
        content.addSubview(subLbl)

        NSLayoutConstraint.activate([
            titleLbl.topAnchor.constraint(equalTo: content.topAnchor, constant: 16),
            titleLbl.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 14),
            titleLbl.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -14),

            subLbl.topAnchor.constraint(equalTo: titleLbl.bottomAnchor, constant: 6),
            subLbl.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 14),
            subLbl.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -14),
            subLbl.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -16)
        ])
        return card
    }

    private func clearStack(_ stack: NSStackView) {
        for view in stack.arrangedSubviews {
            stack.removeArrangedSubview(view)
            view.removeFromSuperview()
        }
    }

    private static func badgeStyle(for kind: String) -> (label: String, color: NSColor) {
        switch kind.lowercased() {
        case "browser_visit", "web", "browser":
            return ("网页", .systemBlue)
        case "web_clip", "clip":
            return ("正文", .systemTeal)
        case "clipboard":
            return ("剪贴板", .systemPurple)
        case "window_focus", "window":
            return ("窗口", .systemGray)
        case "quick_note", "note":
            return ("手记", .systemOrange)
        case "file_version", "document", "file":
            return ("文档", .systemGreen)
        case "wechat", "wechat_chat", "chat", "message":
            return ("聊天", .systemTeal)
        case "ai_chat", "ai_event", "event", "ai":
            return ("AI对话", .systemPink)
        default:
            return (kind.isEmpty ? "事件" : kind, .secondaryLabelColor)
        }
    }

    private func formatSessionCounts(counts: [String: Int], items: [WorkflowItemVM]) -> String {
        var merged = counts
        if merged.isEmpty {
            for item in items {
                let srcLower = item.sourceApp.lowercased()
                let isWeChat = srcLower.contains("wechat") || item.sourceApp.contains("微信")
                if isWeChat && (item.kind == "ai_chat" || item.kind == "event") {
                    merged["wechat_chat", default: 0] += 1
                } else {
                    merged[item.kind, default: 0] += 1
                }
            }
        }

        let webCount = (merged["browser_visit"] ?? 0) + (merged["web_clip"] ?? 0)
        let clipCount = merged["clipboard"] ?? 0
        let noteCount = merged["quick_note"] ?? 0
        let docCount = (merged["file_version"] ?? 0) + (merged["document"] ?? 0)
        let winCount = merged["window_focus"] ?? 0
        let chatCount = (merged["wechat_chat"] ?? 0) + (merged["wechat"] ?? 0) + (merged["chat"] ?? 0)
        let aiCount = (merged["ai_chat"] ?? 0) + (merged["ai_event"] ?? 0) + (merged["event"] ?? 0)

        var parts: [String] = []
        if webCount > 0 { parts.append("网页 \(webCount)") }
        if clipCount > 0 { parts.append("剪贴板 \(clipCount)") }
        if noteCount > 0 { parts.append("手记 \(noteCount)") }
        if docCount > 0 { parts.append("文档 \(docCount)") }
        if chatCount > 0 { parts.append("聊天 \(chatCount)") }
        if aiCount > 0 { parts.append("AI对话 \(aiCount)") }
        if winCount > 0 { parts.append("窗口 \(winCount)") }

        return parts.isEmpty ? "共 \(items.count) 条记录" : parts.joined(separator: " · ")
    }

    private func formatSessionRange(startedAt: String, endedAt: String, durationMinutes: Int) -> String {
        let startShort = formatTimestamp(startedAt)
        let endShort = formatTimeOnly(endedAt)
        var text = startShort
        if !endShort.isEmpty && !startShort.hasSuffix(endShort) {
            text += " - \(endShort)"
        }
        if durationMinutes > 0 {
            text += " · \(durationMinutes)分钟"
        }
        return text.isEmpty ? "时间未知" : text
    }

    private static let isoParserFrac: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let isoParserStd: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    private static let localDateTimeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.timeZone = .current
        f.dateFormat = "MM-dd HH:mm"
        return f
    }()

    private static let localTimeOnlyFormatter: DateFormatter = {
        let f = DateFormatter()
        f.timeZone = .current
        f.dateFormat = "HH:mm"
        return f
    }()

    private func parseISOToLocalDate(_ iso: String) -> Date? {
        let cleaned = iso.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return nil }
        if let dt = Self.isoParserFrac.date(from: cleaned) ?? Self.isoParserStd.date(from: cleaned) {
            return dt
        }
        if cleaned.contains(" ") {
            let normalized = cleaned.replacingOccurrences(of: " ", with: "T", options: [], range: cleaned.range(of: " "))
            return Self.isoParserFrac.date(from: normalized) ?? Self.isoParserStd.date(from: normalized)
        }
        return nil
    }

    private func formatTimestamp(_ iso: String) -> String {
        if let dt = parseISOToLocalDate(iso) {
            return Self.localDateTimeFormatter.string(from: dt)
        }
        let cleaned = iso.trimmingCharacters(in: .whitespacesAndNewlines)
        guard cleaned.count >= 16 else { return cleaned }
        let normalized = cleaned.replacingOccurrences(of: "T", with: " ")
        let startIdx = normalized.index(normalized.startIndex, offsetBy: 5)
        let endIdx = normalized.index(normalized.startIndex, offsetBy: 16)
        return String(normalized[startIdx..<endIdx])
    }

    private func formatTimeOnly(_ iso: String) -> String {
        if let dt = parseISOToLocalDate(iso) {
            return Self.localTimeOnlyFormatter.string(from: dt)
        }
        let cleaned = iso.trimmingCharacters(in: .whitespacesAndNewlines)
        guard cleaned.count >= 16 else { return "" }
        let normalized = cleaned.replacingOccurrences(of: "T", with: " ")
        let startIdx = normalized.index(normalized.startIndex, offsetBy: 11)
        let endIdx = normalized.index(normalized.startIndex, offsetBy: 16)
        return String(normalized[startIdx..<endIdx])
    }

    private func formatDuration(seconds: Int) -> String {
        if seconds < 60 {
            return "\(seconds)秒"
        }
        let mins = seconds / 60
        let rem = seconds % 60
        return rem > 0 ? "\(mins)分\(rem)秒" : "\(mins)分钟"
    }
}

// MARK: - 私有辅助视图（避免全局命名冲突）

private final class ActivityTimelineFlippedView: NSView {
    override var isFlipped: Bool { true }
}

private final class ActivityClickableCardBox: NSBox {
    var onClicked: (() -> Void)?

    override func mouseDown(with event: NSEvent) {
        super.mouseDown(with: event)
        onClicked?()
    }
}

private final class ActivityClosureTarget: NSObject {
    private let handler: () -> Void
    init(_ handler: @escaping () -> Void) {
        self.handler = handler
        super.init()
    }
    @objc func invoke() {
        handler()
    }
}

private final class ActivityClosureButton: NSButton {
    private let handler: () -> Void

    init(title: String, handler: @escaping () -> Void) {
        self.handler = handler
        super.init(frame: .zero)
        self.title = title
        self.target = self
        self.action = #selector(handlePressed)
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    @objc private func handlePressed() {
        handler()
    }
}

extension ActivityTimelineView {
    func applyStudioStyle(_ style: StudioStyle) {
        let accent = PDMDesign.accentTint
        quickNoteButton.bezelColor = accent.withAlphaComponent(0.12)
        quickNoteButton.contentTintColor = accent
        for button in [syncBrowserButton, windowFilterModeButton, chromeGuideButton, refreshButton, sessionOrderButton, timelineOrderButton] {
            button.bezelColor = PDMDesign.mutedFill
            button.contentTintColor = .labelColor
            applySecondaryButtonStyle(button)
        }
        syncBrowserButton.contentTintColor = accent
        for card in sessionCardsById.values {
            let active = card === sessionCardsById[selectedSessionId ?? ""]
            card.borderColor = active ? accent : PDMDesign.line
            card.fillColor = active ? accent.withAlphaComponent(0.14) : PDMDesign.surface
        }
    }
}
