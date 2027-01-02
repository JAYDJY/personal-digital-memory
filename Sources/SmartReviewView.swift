import AppKit
import Foundation

/// M7-1 独立「智能复盘」标签页（证据先行 + 两段可控式 + 顶部快捷可搜索模型选择器）：
/// - 第一段（纯本地毫秒级、断网可用）：检索并核验本地真实记录与文档版本演变，按项目分组列出，每条可勾选/剔除、看原文或跳文件历史对比
/// - 第二段（严格基于已勾选一手证据）：通过顶部快捷模型选择器切换纯本地汇总 / 本机 Ollama / 云端强模型，生成带 [E编号] 溯源的结构化复盘
public final class SmartReviewView: NSView, NSTextFieldDelegate, NSSplitViewDelegate {
    private var bridgeConfig: BridgeConfig
    private var currentModelConfig = ModelBudgetConfig()
    private var hasAppliedInitialSplitPosition = false

    // 顶部快捷模型与筛选栏
    private let enginePopup = NSPopUpButton()
    private let providerPopup = NSPopUpButton()
    private let modelPicker = SearchableModelPicker(
        initialModel: "deepseek-flash@low",
        options: ProviderCatalog.preset(for: "deepseek").presetModels
    )
    private let rangePopup = NSPopUpButton()
    private let projectPopup = NSPopUpButton()

    // 提问栏 + 快捷问题芯片
    private let queryField = NSTextField()
    private let gatherSpinner = NSProgressIndicator()
    private let gatherButton = NSButton(title: "① 核验证据", target: nil, action: nil)
    private var gatherTimer: Timer?
    private var gatherStartTime: CFAbsoluteTime = 0
    private let quickChipsStack = NSStackView()

    // 左右分栏
    private let splitView = NSSplitView()

    // 左栏：一手核验证据
    private let evidenceStatsLabel = NSTextField(labelWithString: "尚未检索：点击上方快捷问题或输入复盘主题开始")
    private let selectAllButton = NSButton(title: "全选", target: nil, action: nil)
    private let clearSelectButton = NSButton(title: "全不选", target: nil, action: nil)
    private let groupSummaryLabel = NSTextField(wrappingLabelWithString: "")
    private let evidenceScrollView = NSScrollView()
    private let evidenceListStack = NSStackView()

    // 右栏：AI 结构化复盘
    private let synthesizeButton = NSButton(title: "② 生成复盘", target: nil, action: nil)
    private let thinkingSpinner = NSProgressIndicator()
    private let thinkingStatusPill = NSTextField(labelWithString: "")
    private let reviewModeSegmented = NSSegmentedControl(
        labels: ["预览", "源码"],
        trackingMode: .selectOne,
        target: nil,
        action: nil
    )
    private let copyReviewButton = NSButton(title: "复制复盘", target: nil, action: nil)
    private let reviewMetaLabel = NSTextField(wrappingLabelWithString: "证据先行原则：先核验右侧一手记录，再决定是否调用大模型生成结构化复盘。")
    private let reviewPreviewView = MarkdownPreviewView()

    // 流式思考进度状态
    private var synthTimer: Timer?
    private var synthStartTime: Date?
    private var streamingPhase: String = ""
    private var streamingThinkingText: String = ""
    private var streamingContentText: String = ""
    private var lastStreamRenderTime: CFAbsoluteTime = 0

    // 状态数据
    private let providerPresets: [ProviderPresetItem] = ProviderCatalog.defaultProviders
    private var cachedModelsByProvider: [String: [ModelOptionItem]] = [:]
    private var gatheredItems: [ReviewEvidenceItem] = []
    private var selectedEvidenceIds: Set<String> = []
    private var lastGatherResponse: ReviewGatherResponse?
    private var currentReviewMarkdown: String = ""
    private var gatherRequestSeq: Int = 0
    private var synthRequestSeq: Int = 0

    // 所有会绘制胶囊、卡片或动态背景的控件都登记在这里。主题切换时统一重解析
    // 动态 NSColor，避免初始化时解析出的浅色值被深色外观永久锁定。
    private var themeObserver: NSObjectProtocol?
    private var themedPopups: [NSPopUpButton] = []
    private var themedChips: [NSButton] = []
    private var themedSecondaryButtons: [NSButton] = []
    private var themedPrimaryButtons: [NSButton] = []
    private var themedCardBoxes: [NSBox] = []
    private var evidenceCardRoots: [NSBox] = []

    private let rangeValues: [(label: String, days: Int)] = [
        ("近 7 天", 7),
        ("近 30 天", 30),
        ("近 90 天", 90),
        ("全部时间", 0), ("近 24 小时", 1)
    ]

    public var onOpenFileHistory: ((String, String?) -> Void)?
    public var onMonthlySpendUpdated: ((Double) -> Void)?

    public init(bridgeConfig: BridgeConfig) {
        self.bridgeConfig = bridgeConfig
        super.init(frame: .zero)
        setupUI()
        syncModelDefaults()
        themeObserver = NotificationCenter.default.addObserver(
            forName: Notification.Name("PDMThemeDidChange"),
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.applyThemeAndAppearance()
        }
        applyThemeAndAppearance()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    deinit {
        if let themeObserver {
            NotificationCenter.default.removeObserver(themeObserver)
        }
    }

    public override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        applyThemeAndAppearance()
    }

    public override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        applyThemeAndAppearance()
    }

    public func updateBridgeConfig(_ newConfig: BridgeConfig) {
        self.bridgeConfig = newConfig
    }

    public func invalidateStaleResults() {
        gatherRequestSeq += 1
        synthRequestSeq += 1
        stopThinkingProgressUI()
        gatheredItems = []
        selectedEvidenceIds = []
        lastGatherResponse = nil
        currentReviewMarkdown = ""
        clearEvidenceList()
        groupSummaryLabel.isHidden = true
        gatherButton.isEnabled = true
        synthesizeButton.isEnabled = false
        copyReviewButton.isEnabled = false
        evidenceStatsLabel.textColor = .secondaryLabelColor
        evidenceStatsLabel.stringValue = "数据已更新或清理，请重新点击「① 核验证据」"
        reviewPreviewView.setMarkdown("数据已变更，原有复盘与证据已清空。请重新点击上方「① 核验证据」。")
    }

    public func applyModelConfig(_ cfg: ModelBudgetConfig) {
        self.currentModelConfig = cfg
        syncModelDefaults()
    }

    public func updateAvailableProjects(_ projects: [String]) {
        let prev = projectPopup.titleOfSelectedItem ?? "全部项目"
        projectPopup.removeAllItems()
        projectPopup.addItem(withTitle: "全部项目")
        for p in projects where !p.isEmpty && p != "全部项目" {
            projectPopup.addItem(withTitle: p)
        }
        if projectPopup.itemTitles.contains(prev) {
            projectPopup.selectItem(withTitle: prev)
        } else {
            projectPopup.selectItem(at: 0)
        }
    }

    func startHomeReview(_ question: String, days: Int) {
        enginePopup.selectItem(at:0)
        updateModelPickerForSelectedEngine()
        projectPopup.selectItem(at:0)
        gather(query:question,days:days)
    }

    /// 供自动化 UI 回归自测直接触发检索核验
    public func runGatherForTesting(query: String, days: Int = 30) {
        gather(query:query,days:days)
    }

    private func gather(query: String, days: Int) {
        queryField.stringValue = query
        if let idx = rangeValues.firstIndex(where: { $0.days == days }) {
            rangePopup.selectItem(at: idx)
        }
        performGather()
    }

    // MARK: - UI 构建

    private func setupUI() {
        wantsLayer = true
        let root = NSStackView()
        root.orientation = .vertical
        root.alignment = .leading
        root.spacing = 8
        root.translatesAutoresizingMaskIntoConstraints = false
        addSubview(root)

        NSLayoutConstraint.activate([
            root.topAnchor.constraint(equalTo: topAnchor),
            root.leadingAnchor.constraint(equalTo: leadingAnchor),
            root.trailingAnchor.constraint(equalTo: trailingAnchor),
            root.bottomAnchor.constraint(equalTo: bottomAnchor)
        ])

        // 1. 顶部快捷模型选择器 + 时间/项目过滤条
        let toolbarCard = makeCardBox()
        let toolbarStack = NSStackView()
        toolbarStack.orientation = .vertical
        toolbarStack.alignment = .leading
        toolbarStack.spacing = 6

        let modelRow = NSStackView()
        modelRow.orientation = .horizontal
        modelRow.alignment = .centerY
        modelRow.spacing = 6

        let modelIconLbl = NSTextField(labelWithString: "模型")
        modelIconLbl.font = NSFont.systemFont(ofSize: 11.5, weight: .medium)
        modelIconLbl.setContentHuggingPriority(.required, for: .horizontal)

        enginePopup.controlSize = .small
        enginePopup.font = NSFont.systemFont(ofSize: 11.5)
        styleFilterPopup(enginePopup)
        enginePopup.addItems(withTitles: ["纯本地汇总（零费用）", "本机 Ollama", "云端强模型"])
        enginePopup.target = self
        enginePopup.action = #selector(handleEngineChanged)
        enginePopup.setContentHuggingPriority(.required, for: .horizontal)

        providerPopup.controlSize = .small
        providerPopup.font = NSFont.systemFont(ofSize: 11.5)
        styleFilterPopup(providerPopup)
        for p in providerPresets {
            providerPopup.addItem(withTitle: p.id.uppercased())
        }
        providerPopup.target = self
        providerPopup.action = #selector(handleQuickProviderChanged)
        providerPopup.setContentHuggingPriority(.required, for: .horizontal)

        modelPicker.setContentHuggingPriority(.defaultLow, for: .horizontal)
        modelPicker.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        modelPicker.widthAnchor.constraint(greaterThanOrEqualToConstant: 170).isActive = true
        modelPicker.onRefreshRequested = { [weak self] completion in
            self?.fetchModelsForQuickPicker(completion: completion)
        }
        modelPicker.onModelSelected = { [weak self] _ in
            self?.refreshCostHint()
        }

        rangePopup.controlSize = .small
        rangePopup.font = NSFont.systemFont(ofSize: 11.5)
        styleFilterPopup(rangePopup)
        for item in rangeValues {
            rangePopup.addItem(withTitle: item.label)
        }
        rangePopup.selectItem(at: 1) // 默认近 30 天
        rangePopup.setContentHuggingPriority(.required, for: .horizontal)

        projectPopup.controlSize = .small
        projectPopup.font = NSFont.systemFont(ofSize: 11.5)
        styleFilterPopup(projectPopup)
        projectPopup.addItem(withTitle: "全部项目")
        projectPopup.setContentHuggingPriority(.required, for: .horizontal)

        modelRow.addArrangedSubview(modelIconLbl)
        modelRow.addArrangedSubview(enginePopup)
        modelRow.addArrangedSubview(providerPopup)
        modelRow.addArrangedSubview(modelPicker)
        modelRow.addArrangedSubview(rangePopup)
        modelRow.addArrangedSubview(projectPopup)

        // 提问输入行
        let queryRow = NSStackView()
        queryRow.orientation = .horizontal
        queryRow.alignment = .centerY
        queryRow.spacing = 8

        queryField.placeholderString = "输入跨工具/跨文档复盘问题，例如：整理过去一个月在不同工具做的项目与文档重点变化"
        queryField.font = NSFont.systemFont(ofSize: 12.5)
        queryField.delegate = self
        queryField.isBordered = false
        queryField.drawsBackground = false
        queryField.focusRingType = .none
        queryField.wantsLayer = true
        queryField.layer?.cornerRadius = 13
        queryField.layer?.borderWidth = 0.8
        queryField.layer?.shadowColor = NSColor.black.withAlphaComponent(0.10).cgColor
        queryField.layer?.shadowOpacity = 1
        queryField.layer?.shadowRadius = 10
        queryField.layer?.shadowOffset = CGSize(width: 0, height: 3)
        queryField.setContentHuggingPriority(.defaultLow, for: .horizontal)

        gatherSpinner.style = .spinning
        gatherSpinner.controlSize = .small
        gatherSpinner.isDisplayedWhenStopped = false
        gatherSpinner.isHidden = true

        stylePrimaryButton(gatherButton)
        gatherButton.target = self
        gatherButton.action = #selector(handleGatherClicked)
        gatherButton.setContentHuggingPriority(.required, for: .horizontal)

        queryRow.addArrangedSubview(queryField)
        queryRow.addArrangedSubview(gatherSpinner)
        queryRow.addArrangedSubview(gatherButton)

        // 快捷问题芯片行
        quickChipsStack.orientation = .horizontal
        quickChipsStack.alignment = .centerY
        quickChipsStack.spacing = 6
        let chipHint = NSTextField(labelWithString: "快捷复盘：")
        chipHint.font = NSFont.systemFont(ofSize: 11)
        chipHint.textColor = .secondaryLabelColor
        quickChipsStack.addArrangedSubview(chipHint)

        let presets: [(title: String, query: String, days: Int)] = [
            ("近30天项目进展", "整理过去一个月在不同工具做的项目进展与产出", 30),
            ("本周文档变化", "总结本周文档重点变化与版本演变", 7),
            ("近期关键决策", "梳理近期做出的关键技术决策与待办事项", 30),
            ("全部工作复盘", "综合复盘当前本地记忆库中的所有项目与文档演变", 0)
        ]
        for (idx, p) in presets.enumerated() {
            let chip = QuickReviewChipButton(title: p.title, query: p.query, days: p.days)
            styleChip(chip)
            chip.controlSize = .small
            chip.font = NSFont.systemFont(ofSize: 11)
            chip.tag = idx
            chip.target = self
            chip.action = #selector(handleQuickChipClicked(_:))
            quickChipsStack.addArrangedSubview(chip)
        }

        toolbarStack.addArrangedSubview(modelRow)
        toolbarStack.addArrangedSubview(queryRow)
        toolbarStack.addArrangedSubview(quickChipsStack)
        modelRow.widthAnchor.constraint(equalTo: toolbarStack.widthAnchor).isActive = true
        queryRow.widthAnchor.constraint(equalTo: toolbarStack.widthAnchor).isActive = true

        embed(toolbarStack, in: toolbarCard)
        root.addArrangedSubview(toolbarCard)
        toolbarCard.widthAnchor.constraint(equalTo: root.widthAnchor).isActive = true

        // 2. 主分栏区（左：AI 结构化复盘，右：一手核验证据清单）
        splitView.isVertical = true
        splitView.dividerStyle = .thin
        splitView.delegate = self
        splitView.translatesAutoresizingMaskIntoConstraints = false

        let leftPane = buildReviewPane()
        let rightPane = buildEvidencePane()
        leftPane.frame = NSRect(x:0,y:0,width:450,height:320)
        rightPane.frame = NSRect(x:451,y:0,width:360,height:320)
        splitView.frame = NSRect(x:0,y:0,width:811,height:320)
        splitView.addArrangedSubview(leftPane)
        splitView.addArrangedSubview(rightPane)
        leftPane.widthAnchor.constraint(greaterThanOrEqualToConstant:310).isActive = true
        rightPane.widthAnchor.constraint(greaterThanOrEqualToConstant:290).isActive = true
        // 右栏高保持优先级 + 委托限宽：用户拖动分割线后稳稳停在目标位置，绝不反弹、绝不抖动
        splitView.setHoldingPriority(.defaultHigh, forSubviewAt: 1)
        splitView.setHoldingPriority(.defaultLow, forSubviewAt: 0)

        root.addArrangedSubview(splitView)
        splitView.widthAnchor.constraint(equalTo: root.widthAnchor).isActive = true
        splitView.heightAnchor.constraint(greaterThanOrEqualToConstant: 320).isActive = true
    }

    public override func layout() {
        super.layout()
        if !isHidden && splitView.bounds.width > 620 &&
            (!hasAppliedInitialSplitPosition || splitView.arrangedSubviews.last?.frame.width ?? 0 < 280) {
            hasAppliedInitialSplitPosition = true
            let preferredRight = max(350, min(420, round(splitView.bounds.width * 0.40)))
            splitView.setPosition(splitView.bounds.width - preferredRight, ofDividerAt: 0)
        }
    }

    func ensureEvidenceVisible() {
        guard splitView.bounds.width >= 620, let right = splitView.arrangedSubviews.last,
              right.frame.width < 280 || splitView.arrangedSubviews[0].frame.width < 300 else { return }
        splitView.setPosition(round(splitView.bounds.width * 0.55),ofDividerAt:0)
    }

    // MARK: - NSSplitViewDelegate（防抖动、防拖动后反弹）

    public func splitView(_ splitView: NSSplitView, constrainMinCoordinate proposedMinimumPosition: CGFloat, ofSubviewAt dividerIndex: Int) -> CGFloat {
        return max(proposedMinimumPosition, 300)
    }

    public func splitView(_ splitView: NSSplitView, constrainMaxCoordinate proposedMaximumPosition: CGFloat, ofSubviewAt dividerIndex: Int) -> CGFloat {
        return min(proposedMaximumPosition, max(340, splitView.bounds.width - 320))
    }

    public func splitView(_ splitView: NSSplitView, shouldAdjustSizeOfSubview view: NSView) -> Bool {
        // 窗口缩放时仅调整左栏，保持用户手动拖好的右栏宽度不变
        return true
    }

    private func buildEvidencePane() -> NSView {
        let box = makeCardBox()
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 6

        let headerRow = NSStackView()
        headerRow.orientation = .horizontal
        headerRow.alignment = .centerY
        headerRow.spacing = 6

        let title = NSTextField(labelWithString: "核验证据")
        title.font = NSFont.systemFont(ofSize: 12.5, weight: .semibold)
        title.setContentHuggingPriority(.defaultLow, for: .horizontal)

        styleSecondaryButton(selectAllButton, controlSize: .mini)
        selectAllButton.target = self
        selectAllButton.action = #selector(handleSelectAll)

        styleSecondaryButton(clearSelectButton, controlSize: .mini)
        clearSelectButton.target = self
        clearSelectButton.action = #selector(handleClearSelection)

        headerRow.addArrangedSubview(title)
        headerRow.addArrangedSubview(selectAllButton)
        headerRow.addArrangedSubview(clearSelectButton)

        evidenceStatsLabel.font = NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .regular)
        evidenceStatsLabel.textColor = .secondaryLabelColor
        evidenceStatsLabel.usesSingleLineMode = true
        evidenceStatsLabel.lineBreakMode = .byTruncatingTail
        evidenceStatsLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)
        evidenceStatsLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        groupSummaryLabel.font = NSFont.systemFont(ofSize: 11)
        groupSummaryLabel.isHidden = true

        evidenceScrollView.hasVerticalScroller = true
        evidenceScrollView.borderType = .noBorder
        evidenceScrollView.drawsBackground = true
        evidenceScrollView.translatesAutoresizingMaskIntoConstraints = false

        let docView = FlippedReviewContainerView()
        docView.translatesAutoresizingMaskIntoConstraints = false
        evidenceScrollView.documentView = docView

        evidenceListStack.orientation = .vertical
        evidenceListStack.alignment = .leading
        evidenceListStack.spacing = 6
        evidenceListStack.translatesAutoresizingMaskIntoConstraints = false
        docView.addSubview(evidenceListStack)

        NSLayoutConstraint.activate([
            docView.widthAnchor.constraint(equalTo: evidenceScrollView.contentView.widthAnchor),
            evidenceListStack.topAnchor.constraint(equalTo: docView.topAnchor, constant: 6),
            evidenceListStack.leadingAnchor.constraint(equalTo: docView.leadingAnchor, constant: 6),
            evidenceListStack.trailingAnchor.constraint(equalTo: docView.trailingAnchor, constant: -6),
            evidenceListStack.bottomAnchor.constraint(equalTo: docView.bottomAnchor, constant: -6)
        ])

        stack.addArrangedSubview(headerRow)
        stack.addArrangedSubview(evidenceStatsLabel)
        stack.addArrangedSubview(groupSummaryLabel)
        stack.addArrangedSubview(evidenceScrollView)

        headerRow.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        evidenceStatsLabel.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        groupSummaryLabel.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        evidenceScrollView.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        evidenceScrollView.heightAnchor.constraint(greaterThanOrEqualToConstant: 240).isActive = true

        embed(stack, in: box)
        return box
    }

    private func buildReviewPane() -> NSView {
        let box = makeCardBox()
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 6

        let actionRow = NSStackView()
        actionRow.orientation = .horizontal
        actionRow.alignment = .centerY
        actionRow.spacing = 8

        stylePrimaryButton(synthesizeButton)
        synthesizeButton.target = self
        synthesizeButton.action = #selector(handleSynthesizeClicked)
        synthesizeButton.isEnabled = false

        thinkingSpinner.style = .spinning
        thinkingSpinner.controlSize = .small
        thinkingSpinner.isDisplayedWhenStopped = false
        thinkingSpinner.isHidden = true

        thinkingStatusPill.font = NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .medium)
        thinkingStatusPill.wantsLayer = true
        thinkingStatusPill.layer?.cornerRadius = 6
        thinkingStatusPill.lineBreakMode = .byTruncatingTail
        thinkingStatusPill.isHidden = true

        reviewModeSegmented.selectedSegment = 0
        reviewModeSegmented.segmentStyle = .texturedRounded
        reviewModeSegmented.controlSize = .small
        reviewModeSegmented.target = self
        reviewModeSegmented.action = #selector(handleReviewModeChanged)

        styleSecondaryButton(copyReviewButton)
        copyReviewButton.controlSize = .small
        copyReviewButton.target = self
        copyReviewButton.action = #selector(handleCopyReview)
        copyReviewButton.isEnabled = false

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        actionRow.addArrangedSubview(synthesizeButton)
        actionRow.addArrangedSubview(thinkingSpinner)
        actionRow.addArrangedSubview(thinkingStatusPill)
        actionRow.addArrangedSubview(spacer)
        actionRow.addArrangedSubview(reviewModeSegmented)
        actionRow.addArrangedSubview(copyReviewButton)

        reviewMetaLabel.font = NSFont.systemFont(ofSize: 11)
        reviewMetaLabel.textColor = .secondaryLabelColor

        reviewPreviewView.translatesAutoresizingMaskIntoConstraints = false
        reviewPreviewView.setPreviewMode(true)
        reviewPreviewView.setMarkdown("""
        ## 想回顾哪段经历？

        从上方快捷问题开始，或输入想了解的事。

        1. 检索本地记忆，在右侧核对原文和文件版本。
        2. 勾选相关证据，再生成带引用的复盘。

        可随时切换本地汇总、Ollama 或已授权的云端模型。
        """)

        stack.addArrangedSubview(actionRow)
        stack.addArrangedSubview(reviewMetaLabel)
        stack.addArrangedSubview(reviewPreviewView)

        actionRow.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        reviewMetaLabel.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        reviewPreviewView.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        reviewPreviewView.heightAnchor.constraint(greaterThanOrEqualToConstant: 240).isActive = true

        embed(stack, in: box)
        return box
    }

    // MARK: - 模型选择器联动

    private func syncModelDefaults() {
        if currentModelConfig.mode == "offline" {
            enginePopup.selectItem(at: 0)
        } else if currentModelConfig.cloud.enabled {
            enginePopup.selectItem(at: 2)
        } else {
            enginePopup.selectItem(at: 0)
        }

        if let idx = providerPresets.firstIndex(where: { $0.id == currentModelConfig.cloud.provider }) {
            providerPopup.selectItem(at: idx)
        } else {
            providerPopup.selectItem(at: 0)
        }
        updateModelPickerForSelectedEngine()
    }

    private func selectedEngineKey() -> String {
        switch enginePopup.indexOfSelectedItem {
        case 1: return "ollama"
        case 2: return "cloud"
        default: return "local_only"
        }
    }

    private func selectedQuickProvider() -> String {
        let idx = providerPopup.indexOfSelectedItem
        if idx >= 0 && idx < providerPresets.count {
            return providerPresets[idx].id
        }
        return currentModelConfig.cloud.provider
    }

    private func updateModelPickerForSelectedEngine() {
        let engine = selectedEngineKey()
        switch engine {
        case "local_only":
            providerPopup.isHidden = true
            modelPicker.isEnabled = false
            modelPicker.setOptions([ModelOptionItem(id: "纯本地证据汇总", label: "断网可用 · 零费用", tag: "本地")])
            modelPicker.setSelectedModel("纯本地证据汇总")
        case "ollama":
            providerPopup.isHidden = true
            modelPicker.isEnabled = true
            let opts = cachedModelsByProvider["ollama"] ?? ProviderCatalog.defaultOllamaModels
            modelPicker.setOptions(opts, status: "本机 Ollama（点击「刷新列表」读取已安装模型）")
            modelPicker.setSelectedModel(currentModelConfig.ollama.model)
        default:
            providerPopup.isHidden = false
            modelPicker.isEnabled = true
            let prov = selectedQuickProvider()
            let preset = ProviderCatalog.preset(for: prov)
            let opts = cachedModelsByProvider[prov] ?? preset.presetModels
            let defaultModel = (prov == currentModelConfig.cloud.provider && !currentModelConfig.cloud.model.isEmpty)
                ? currentModelConfig.cloud.model
                : preset.defaultModel
            modelPicker.setOptions(opts, status: "云端 \(preset.label)（复用本机密钥与预算上限）")
            modelPicker.setSelectedModel(defaultModel)
        }
        refreshCostHint()
    }

    private func refreshCostHint() {
        let count = selectedEvidenceIds.count
        guard count > 0 else {
            reviewMetaLabel.stringValue = "已勾选 0 条，需选择可核验的证据才能生成复盘。"
            reviewMetaLabel.textColor = .secondaryLabelColor
            synthesizeButton.isEnabled = false
            return
        }
        synthesizeButton.isEnabled = true
        let engine = selectedEngineKey()
        if engine == "local_only" {
            reviewMetaLabel.textColor = .secondaryLabelColor
            reviewMetaLabel.stringValue = "已勾选 \(count) 条真实证据 · 当前模式：纯本地结构化汇总（零费用、不联网）。"
        } else if engine == "ollama" {
            reviewMetaLabel.textColor = PDMDesign.accentTint
            reviewMetaLabel.stringValue = "已勾选 \(count) 条真实证据 · 将调用本机 Ollama（\(modelPicker.selectedModelId)），发送脱敏片段，零云端费用。"
        } else {
            let prov = selectedQuickProvider()
            let estCost = lastGatherResponse?.estimatedCostCny ?? 0.004
            let hasKey = KeychainKeyStore.hasKey(forProvider: prov)
            let keyTip = hasKey ? "本机 Key 已就绪" : "⚠ 未配置 \(prov) Key（将自动降级本地汇总）"
            reviewMetaLabel.textColor = hasKey ? PDMDesign.accentTint : .systemOrange
            reviewMetaLabel.stringValue = String(
                format: "已勾选 %d 条证据 · 云端 %@ / %@（始终脱敏）· 预估约 ¥%.4f（%@，受预算保护）",
                count, prov, modelPicker.selectedModelId, estCost, keyTip
            )
        }
    }

    private func fetchModelsForQuickPicker(completion: @escaping ([ModelOptionItem], String) -> Void) {
        let engine = selectedEngineKey()
        let prov = (engine == "ollama") ? "ollama" : selectedQuickProvider()
        let baseUrl: String? = (engine == "ollama")
            ? currentModelConfig.ollama.baseUrl
            : (prov == currentModelConfig.cloud.provider ? currentModelConfig.cloud.baseUrl : ProviderCatalog.preset(for: prov).defaultBaseUrl)
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let res = backend.fetchProviderModels(provider: prov, baseUrl: baseUrl)
            DispatchQueue.main.async {
                if !res.models.isEmpty {
                    self?.cachedModelsByProvider[prov] = res.models
                }
                completion(res.models, res.message)
            }
        }
    }

    // MARK: - 交互事件

    public func control(_ control: NSControl, textView: NSTextView, doCommandBy commandSelector: Selector) -> Bool {
        if control === queryField && commandSelector == #selector(NSResponder.insertNewline(_:)) {
            performGather()
            return true
        }
        return false
    }

    @objc private func handleEngineChanged() {
        updateModelPickerForSelectedEngine()
    }

    @objc private func handleQuickProviderChanged() {
        updateModelPickerForSelectedEngine()
    }

    @objc private func handleQuickChipClicked(_ sender: NSButton) {
        guard let chip = sender as? QuickReviewChipButton else { return }
        queryField.stringValue = chip.chipQuery
        if let idx = rangeValues.firstIndex(where: { $0.days == chip.chipDays }) {
            rangePopup.selectItem(at: idx)
        }
        performGather()
    }

    @objc private func handleGatherClicked() {
        performGather()
    }

    private func stopGatherProgressUI() {
        gatherTimer?.invalidate()
        gatherTimer = nil
        gatherSpinner.stopAnimation(nil)
        gatherSpinner.isHidden = true
        StudioCompanion.shared.finishActivity(success: true, label: "证据核验完成")
    }

    private func performGather() {
        let q = queryField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let rangeIdx = rangePopup.indexOfSelectedItem
        let days = (rangeIdx >= 0 && rangeIdx < rangeValues.count) ? rangeValues[rangeIdx].days : 30
        let proj = projectPopup.titleOfSelectedItem
        let engine = selectedEngineKey()
        let prov = (engine == "cloud") ? selectedQuickProvider() : nil
        let model = (engine == "local_only") ? nil : modelPicker.selectedModelId
        let baseUrl: String? = {
            if engine == "ollama" { return currentModelConfig.ollama.baseUrl }
            if engine == "cloud", let p = prov {
                return (p == currentModelConfig.cloud.provider) ? currentModelConfig.cloud.baseUrl : ProviderCatalog.preset(for: p).defaultBaseUrl
            }
            return nil
        }()

        gatherRequestSeq += 1
        let reqSeq = gatherRequestSeq
        gatherButton.isEnabled = false
        synthesizeButton.isEnabled = false
        evidenceStatsLabel.textColor = PDMDesign.accentTint
        gatherTimer?.invalidate()
        gatherStartTime = CFAbsoluteTimeGetCurrent()
        gatherSpinner.isHidden = false
        gatherSpinner.startAnimation(nil)
        StudioCompanion.shared.setActivity(.reviewing, label: "正在核验证据…")
        let modeDesc = (engine == "cloud")
            ? "正在用 \(prov?.uppercased() ?? "AI") 提词并核验本地证据..."
            : (engine == "ollama" ? "正在用 Ollama 提词并核验本地证据..." : "正在全量检索并核验本地证据...")
        evidenceStatsLabel.stringValue = "\(modeDesc) 0.0s"
        gatherTimer = Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] _ in
            guard let self else { return }
            let elapsed = CFAbsoluteTimeGetCurrent() - self.gatherStartTime
            self.evidenceStatsLabel.stringValue = String(format: "%@ %.1fs", modeDesc, elapsed)
        }

        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.reviewGather(
                query: q,
                days: days,
                project: proj,
                limit: 45,
                targetEngine: engine,
                provider: prov,
                model: model,
                baseUrl: baseUrl
            )
            DispatchQueue.main.async {
                guard let self, reqSeq == self.gatherRequestSeq else { return }
                self.stopGatherProgressUI()
                self.gatherButton.isEnabled = true
                if !resp.ok {
                    self.evidenceStatsLabel.textColor = .systemRed
                    self.evidenceStatsLabel.stringValue = "检索证据失败：\(resp.error ?? resp.message)"
                    return
                }
                self.lastGatherResponse = resp
                self.gatheredItems = resp.items
                self.selectedEvidenceIds = Set(resp.items.filter { $0.selectedDefault && $0.verified }.map { $0.evidenceId })
                if !resp.availableProjects.isEmpty {
                    self.updateAvailableProjects(resp.availableProjects)
                }
                self.renderEvidenceList(response: resp)
                self.currentReviewMarkdown = resp.localSummary
                self.reviewPreviewView.setMarkdown(resp.localSummary)
                self.copyReviewButton.isEnabled = !resp.localSummary.isEmpty
                self.refreshCostHint()
            }
        }
    }

    private func renderEvidenceList(response: ReviewGatherResponse) {
        clearEvidenceList()

        updateEvidenceStatsText()

        if response.projectGroups.isEmpty {
            groupSummaryLabel.isHidden = true
        } else {
            let groupParts = response.projectGroups.prefix(6).map { g in
                "\(g.project)(\(g.eventCount + g.versionCount))"
            }
            groupSummaryLabel.stringValue = "涉及项目：" + groupParts.joined(separator: "  ·  ")
            groupSummaryLabel.isHidden = false
        }

        if gatheredItems.isEmpty {
            let emptyLbl = NSTextField(wrappingLabelWithString: "未命中本地真实记录或文件版本，可尝试放宽时间范围或切换「全部项目」。")
            emptyLbl.font = NSFont.systemFont(ofSize: 12)
            emptyLbl.textColor = .secondaryLabelColor
            evidenceListStack.addArrangedSubview(emptyLbl)
            emptyLbl.widthAnchor.constraint(equalTo: evidenceListStack.widthAnchor).isActive = true
            return
        }

        for item in gatheredItems {
            let card = makeEvidenceCard(for: item)
            evidenceListStack.addArrangedSubview(card)
            card.widthAnchor.constraint(equalTo: evidenceListStack.widthAnchor).isActive = true
        }
    }

    private func clearEvidenceList() {
        for sub in evidenceListStack.arrangedSubviews {
            evidenceListStack.removeArrangedSubview(sub)
            sub.removeFromSuperview()
        }
        evidenceCardRoots.removeAll(keepingCapacity: true)
    }

    private func makeEvidenceCard(for item: ReviewEvidenceItem) -> NSView {
        let box = NSBox()
        box.boxType = .custom
        box.cornerRadius = 11
        box.borderWidth = 0
        box.contentViewMargins = NSSize(width: 10, height: 8)
        box.wantsLayer = true
        box.layer?.masksToBounds = true

        let vStack = NSStackView()
        vStack.orientation = .vertical
        vStack.alignment = .leading
        vStack.spacing = 4

        let topRow = NSStackView()
        topRow.orientation = .horizontal
        topRow.alignment = .centerY
        topRow.spacing = 6

        let checkbox = EvidenceCheckButton(evidenceId: item.evidenceId)
        checkbox.setButtonType(.switch)
        checkbox.title = "[\(item.refCode)] \(item.project)"
        checkbox.font = NSFont.systemFont(ofSize: 11.5, weight: .semibold)
        checkbox.state = selectedEvidenceIds.contains(item.evidenceId) ? .on : .off
        checkbox.isEnabled = item.verified
        checkbox.target = self
        checkbox.action = #selector(handleEvidenceCheckboxToggled(_:))
        checkbox.setContentHuggingPriority(.required, for: .horizontal)

        let kindTag = item.kind == "file_version" ? "文档演变" : item.source
        let verifyStr = item.verified ? "✓ 已核验" : "⚠ 未核验"
        let meta = NSTextField(labelWithString: "\(kindTag) · \(item.displayTime) · \(verifyStr)")
        meta.font = NSFont.systemFont(ofSize: 10.5)
        meta.lineBreakMode = .byTruncatingTail
        meta.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        topRow.addArrangedSubview(checkbox)
        topRow.addArrangedSubview(meta)

        let snippetLbl = NSTextField(wrappingLabelWithString: item.snippet)
        snippetLbl.font = NSFont.systemFont(ofSize: 11.5)
        snippetLbl.textColor = .labelColor
        snippetLbl.maximumNumberOfLines = 3

        let btnRow = NSStackView()
        btnRow.orientation = .horizontal
        btnRow.alignment = .centerY
        btnRow.spacing = 6

        let detailBtn = EvidenceActionButton(title: "看原文", item: item)
        styleSecondaryButton(detailBtn, controlSize: .mini)
        detailBtn.target = self
        detailBtn.action = #selector(handleShowEvidenceDetail(_:))
        btnRow.addArrangedSubview(detailBtn)

        if item.kind == "file_version", let fp = item.sourceFile, !fp.isEmpty {
            let jumpTitle = item.versionCount <= 1 ? "在文件历史查看" : "跳文件历史对比"
            let diffBtn = EvidenceActionButton(title: jumpTitle, item: item)
            styleSecondaryButton(diffBtn, controlSize: .mini)
            diffBtn.controlSize = .mini
            diffBtn.target = self
            diffBtn.action = #selector(handleJumpToFileHistory(_:))
            btnRow.addArrangedSubview(diffBtn)
        }

        vStack.addArrangedSubview(topRow)
        vStack.addArrangedSubview(snippetLbl)
        vStack.addArrangedSubview(btnRow)
        topRow.widthAnchor.constraint(equalTo: vStack.widthAnchor).isActive = true
        snippetLbl.widthAnchor.constraint(equalTo: vStack.widthAnchor).isActive = true

        embed(vStack, in: box)
        evidenceCardRoots.append(box)
        effectiveAppearance.performAsCurrentDrawingAppearance {
            applyEvidenceCardAppearance(box)
        }
        return box
    }

    private func updateEvidenceStatsText() {
        guard let resp = lastGatherResponse else { return }
        evidenceStatsLabel.textColor = .labelColor
        evidenceStatsLabel.stringValue = "命中 \(resp.items.count) 条（记录 \(resp.totalEvents) · 文档演变 \(resp.totalVersions) · 核验 \(resp.verifiedCount)）· 已勾选 \(selectedEvidenceIds.count) 条"
    }

    @objc private func handleEvidenceCheckboxToggled(_ sender: NSButton) {
        guard let cb = sender as? EvidenceCheckButton else { return }
        if cb.state == .on {
            selectedEvidenceIds.insert(cb.evidenceId)
        } else {
            selectedEvidenceIds.remove(cb.evidenceId)
        }
        updateEvidenceStatsText()
        refreshCostHint()
    }

    @objc private func handleSelectAll() {
        selectedEvidenceIds = Set(gatheredItems.filter { $0.verified }.map { $0.evidenceId })
        if let resp = lastGatherResponse {
            renderEvidenceList(response: resp)
        }
        refreshCostHint()
    }

    @objc private func handleClearSelection() {
        selectedEvidenceIds.removeAll()
        if let resp = lastGatherResponse {
            renderEvidenceList(response: resp)
        }
        refreshCostHint()
    }

    @objc private func handleShowEvidenceDetail(_ sender: NSButton) {
        guard let btn = sender as? EvidenceActionButton else { return }
        let item = btn.item
        let alert = NSAlert()
        alert.messageText = "[\(item.refCode)] \(item.title)"
        let pathNote = item.sourceFile.map { "\n来源路径：\($0)" } ?? ""
        let verifyNote = item.verified ? "已通过原文/SHA-256 确定性核验" : "未找到原文件或未核验"
        alert.informativeText = "项目：\(item.project) | 来源：\(item.source) | 时间：\(item.displayTime)\n核验状态：\(verifyNote)\(pathNote)\n\n\(item.fullText)"
        alert.addButton(withTitle: "关闭")
        if let fp = item.sourceFile, FileManager.default.fileExists(atPath: fp) {
            alert.addButton(withTitle: "在 Finder 中显示")
        }
        let res = alert.runModal()
        if res == .alertSecondButtonReturn, let fp = item.sourceFile {
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: fp)])
        }
    }

    @objc private func handleJumpToFileHistory(_ sender: NSButton) {
        guard let btn = sender as? EvidenceActionButton, let fp = btn.item.sourceFile else { return }
        onOpenFileHistory?(fp, btn.item.versionId)
    }

    @objc private func handleSynthesizeClicked() {
        let chosen = gatheredItems.filter { selectedEvidenceIds.contains($0.evidenceId) }
        guard !chosen.isEmpty else {
            reviewMetaLabel.textColor = .systemOrange
            reviewMetaLabel.stringValue = "请先在右侧至少勾选 1 条真实证据。"
            return
        }

        let q = queryField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let engine = selectedEngineKey()
        let prov = (engine == "cloud") ? selectedQuickProvider() : nil
        let model = (engine == "local_only") ? nil : modelPicker.selectedModelId
        let baseUrl: String? = {
            if engine == "ollama" { return currentModelConfig.ollama.baseUrl }
            if engine == "cloud", let p = prov {
                return (p == currentModelConfig.cloud.provider) ? currentModelConfig.cloud.baseUrl : ProviderCatalog.preset(for: p).defaultBaseUrl
            }
            return nil
        }()
        let rangeIdx = rangePopup.indexOfSelectedItem
        let days = (rangeIdx >= 0 && rangeIdx < rangeValues.count) ? rangeValues[rangeIdx].days : 30

        synthesizeButton.isEnabled = false
        gatherButton.isEnabled = false
        streamingPhase = "connecting"
        streamingThinkingText = ""
        streamingContentText = ""
        lastStreamRenderTime = 0
        synthRequestSeq += 1
        let reqSeq = synthRequestSeq
        synthStartTime = Date()
        startThinkingProgressUI(modelLabel: model ?? "纯本地汇总")
        reviewMetaLabel.textColor = .secondaryLabelColor
        reviewMetaLabel.stringValue = "正在基于勾选的 \(chosen.count) 条一手证据生成结构化复盘（\(model ?? "纯本地")）..."

        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.reviewSynthesize(
                query: q,
                selectedEvidence: chosen,
                targetEngine: engine,
                provider: prov,
                model: model,
                baseUrl: baseUrl,
                days: days,
                onStreamProgress: { [weak self] evt in
                    DispatchQueue.main.async {
                        guard let self, reqSeq == self.synthRequestSeq else { return }
                        self.handleStreamProgressEvent(evt)
                    }
                }
            )
            DispatchQueue.main.async {
                guard let self, reqSeq == self.synthRequestSeq else { return }
                self.stopThinkingProgressUI()
                self.synthesizeButton.isEnabled = true
                self.gatherButton.isEnabled = true
                self.currentReviewMarkdown = resp.answerMarkdown
                let finalThinking = resp.thinkingText.isEmpty ? self.streamingThinkingText : resp.thinkingText
                let thinkTitle: String? = finalThinking.isEmpty
                    ? nil
                    : String(format: "查看模型思考过程（用时 %.1fs · %d 字）", max(resp.elapsedSec, self.elapsedSeconds()), finalThinking.count)
                self.reviewPreviewView.setMarkdown(
                    resp.answerMarkdown,
                    thinking: finalThinking.isEmpty ? nil : finalThinking,
                    thinkingTitle: thinkTitle,
                    thinkingExpanded: false
                )
                self.copyReviewButton.isEnabled = !resp.answerMarkdown.isEmpty
                self.reviewMetaLabel.textColor = resp.fallbackToLocal ? .systemOrange : PDMDesign.accentTint
                self.reviewMetaLabel.stringValue = resp.message
                if resp.usage.monthlyCostCny >= 0 {
                    self.onMonthlySpendUpdated?(resp.usage.monthlyCostCny)
                }
            }
        }
    }

    private func elapsedSeconds() -> Double {
        guard let start = synthStartTime else { return 0 }
        return Date().timeIntervalSince(start)
    }

    private func startThinkingProgressUI(modelLabel: String) {
        thinkingSpinner.isHidden = false
        thinkingSpinner.startAnimation(nil)
        StudioCompanion.shared.setActivity(.reviewing, label: "正在生成复盘…")
        thinkingStatusPill.isHidden = false
        thinkingStatusPill.stringValue = "  连接 \(modelLabel) · 0s  "
        synthTimer?.invalidate()
        synthTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
            self?.refreshThinkingStatusPill()
        }
    }

    private func stopThinkingProgressUI() {
        synthTimer?.invalidate()
        synthTimer = nil
        thinkingSpinner.stopAnimation(nil)
        thinkingSpinner.isHidden = true
        thinkingStatusPill.isHidden = true
        StudioCompanion.shared.finishActivity(success: true, label: "复盘已就绪")
    }

    private func refreshThinkingStatusPill() {
        let sec = Int(elapsedSeconds())
        switch streamingPhase {
        case "thinking":
            thinkingStatusPill.stringValue = "  深度思考中 · \(sec)s · \(streamingThinkingText.count) 字  "
        case "content":
            thinkingStatusPill.stringValue = "  生成复盘中 · \(sec)s · 正文 \(streamingContentText.count) 字  "
        default:
            thinkingStatusPill.stringValue = "  模型思考准备中 · \(sec)s  "
        }
    }

    private func handleStreamProgressEvent(_ evt: ReviewStreamEvent) {
        if !evt.phase.isEmpty {
            streamingPhase = evt.phase
        }
        if evt.phase == "thinking" && !evt.delta.isEmpty {
            streamingThinkingText += evt.delta
        } else if evt.phase == "content" && !evt.delta.isEmpty {
            streamingContentText += evt.delta
        }
        refreshThinkingStatusPill()

        // 节流（每 0.45s 刷新一次预览区），让用户实时看到思考过程和正在生成的正文，零卡顿
        let now = CFAbsoluteTimeGetCurrent()
        if now - lastStreamRenderTime >= 0.45 {
            lastStreamRenderTime = now
            let sec = Int(elapsedSeconds())
            let title = streamingPhase == "thinking"
                ? "模型正在深度思考中（已用 \(sec)s · \(streamingThinkingText.count) 字）..."
                : "模型思考已完成（\(streamingThinkingText.count) 字），正在撰写复盘..."
            let bodyMd = streamingContentText.isEmpty
                ? "> 正在梳理已勾选的一手证据，请稍候..."
                : streamingContentText
            reviewPreviewView.setMarkdown(
                bodyMd,
                thinking: streamingThinkingText.isEmpty ? nil : streamingThinkingText,
                thinkingTitle: title,
                thinkingExpanded: (streamingPhase == "thinking")
            )
        }
    }

    @objc private func handleReviewModeChanged() {
        reviewPreviewView.setPreviewMode(reviewModeSegmented.selectedSegment == 0)
    }

    @objc private func handleCopyReview() {
        guard !currentReviewMarkdown.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(currentReviewMarkdown, forType: .string)
        reviewMetaLabel.textColor = PDMDesign.accentTint
        reviewMetaLabel.stringValue = "已复制结构化复盘内容到剪贴板。"
    }

    // MARK: - 布局辅助

    private func styleFilterPopup(_ popup: NSPopUpButton) {
        popup.bezelStyle = .texturedRounded
        popup.isBordered = false
        popup.contentTintColor = .secondaryLabelColor
        popup.wantsLayer = true
        popup.layer?.cornerRadius = 13
        popup.layer?.borderWidth = 0.6
        popup.layer?.masksToBounds = true
        themedPopups.append(popup)
        effectiveAppearance.performAsCurrentDrawingAppearance {
            applyFilterPopupAppearance(popup)
        }
    }

    private func styleChip(_ button: NSButton) {
        button.bezelStyle = .rounded
        button.isBordered = false
        button.contentTintColor = .secondaryLabelColor
        button.wantsLayer = true
        button.layer?.cornerRadius = 13
        button.layer?.borderWidth = 0.6
        button.layer?.masksToBounds = true
        themedChips.append(button)
        effectiveAppearance.performAsCurrentDrawingAppearance {
            applyChipAppearance(button)
        }
    }

    private func styleSecondaryButton(_ button: NSButton, controlSize: NSControl.ControlSize = .small) {
        button.bezelStyle = .rounded
        button.controlSize = controlSize
        button.isBordered = false
        button.contentTintColor = .secondaryLabelColor
        button.wantsLayer = true
        button.layer?.cornerRadius = controlSize == .mini ? 10 : 13
        button.layer?.borderWidth = 0.6
        button.layer?.masksToBounds = true
        if !(button is EvidenceActionButton) {
            themedSecondaryButtons.append(button)
        }
        effectiveAppearance.performAsCurrentDrawingAppearance {
            applySecondaryButtonAppearance(button, controlSize: controlSize)
        }
    }

    private func stylePrimaryButton(_ button: NSButton) {
        button.bezelStyle = .rounded
        button.controlSize = .regular
        button.isBordered = false
        button.contentTintColor = .white
        button.wantsLayer = true
        button.layer?.cornerRadius = 13
        button.layer?.masksToBounds = true
        if !button.constraints.contains(where: {
            $0.firstAttribute == .height && $0.relation == .greaterThanOrEqual && $0.constant == 32
        }) {
            button.heightAnchor.constraint(greaterThanOrEqualToConstant: 32).isActive = true
        }
        themedPrimaryButtons.append(button)
        effectiveAppearance.performAsCurrentDrawingAppearance {
            applyPrimaryButtonAppearance(button)
        }
    }

    private func makeCardBox(fillColor: NSColor = PDMDesign.surface) -> NSBox {
        let box = NSBox()
        box.boxType = .custom
        box.cornerRadius = PDMDesign.cardRadius
        box.borderWidth = 0.8
        box.contentViewMargins = NSSize(width: 12, height: 10)
        box.wantsLayer = true
        box.layer?.masksToBounds = false
        box.layer?.shadowOpacity = 0.07
        box.layer?.shadowRadius = 12
        box.layer?.shadowOffset = CGSize(width: 0, height: 3)
        themedCardBoxes.append(box)
        effectiveAppearance.performAsCurrentDrawingAppearance {
            box.fillColor = fillColor
            applyCardBoxAppearance(box)
        }
        return box
    }

    private func embed(_ child: NSView, in box: NSBox) {
        child.translatesAutoresizingMaskIntoConstraints = false
        guard let content = box.contentView else { return }
        content.addSubview(child)
        NSLayoutConstraint.activate([
            child.topAnchor.constraint(equalTo: content.topAnchor),
            child.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            child.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            child.bottomAnchor.constraint(equalTo: content.bottomAnchor)
        ])
    }

    // MARK: - 主题与外观

    /// 在当前 NSAppearance 下重新解析所有动态颜色。这里集中处理 layer、NSBox、
    /// NSScrollView 及按钮标题，确保系统外观和应用主题切换后没有遗留的白底白字。
    private func applyThemeAndAppearance() {
        effectiveAppearance.performAsCurrentDrawingAppearance {
            wantsLayer = true
            layer?.backgroundColor = PDMDesign.canvas.cgColor

            splitView.wantsLayer = true
            splitView.layer?.backgroundColor = PDMDesign.canvas.cgColor

            queryField.wantsLayer = true
            queryField.textColor = .labelColor
            queryField.placeholderAttributedString = NSAttributedString(
                string: queryField.placeholderString ?? "",
                attributes: [.foregroundColor: NSColor.secondaryLabelColor]
            )
            queryField.layer?.backgroundColor = PDMDesign.surface.cgColor
            queryField.layer?.borderColor = PDMDesign.line.cgColor
            queryField.layer?.shadowColor = NSColor.black.withAlphaComponent(0.10).cgColor

            evidenceStatsLabel.textColor = evidenceStatsLabel.stringValue.contains("正在")
                ? PDMDesign.accentTint
                : NSColor.labelColor
            groupSummaryLabel.textColor = PDMDesign.accentTint
            reviewMetaLabel.textColor = reviewStatusColor(reviewMetaLabel.stringValue)
            thinkingStatusPill.textColor = PDMDesign.accentTint
            thinkingStatusPill.layer?.backgroundColor = PDMDesign.accentTint.withAlphaComponent(0.14).cgColor

            for popup in themedPopups {
                applyFilterPopupAppearance(popup)
            }
            for chip in themedChips {
                applyChipAppearance(chip)
            }
            for button in themedSecondaryButtons {
                applySecondaryButtonAppearance(button, controlSize: button.controlSize)
            }
            for button in themedPrimaryButtons {
                applyPrimaryButtonAppearance(button)
            }
            for box in themedCardBoxes {
                applyCardBoxAppearance(box)
            }
            for card in evidenceCardRoots {
                applyEvidenceCardAppearance(card)
            }

            applyModelPickerAppearance()
            applyScrollViewAppearance(evidenceScrollView)
            if let documentView = evidenceScrollView.documentView {
                documentView.wantsLayer = true
                documentView.layer?.backgroundColor = PDMDesign.surface.cgColor
            }
        }

        // WKWebView 需要重新加载带有当前颜色令牌的 HTML，源码视图也要同步刷新。
        reviewPreviewView.applyThemeAndAppearance()
    }

    private func reviewStatusColor(_ text: String) -> NSColor {
        if text.contains("⚠") || text.contains("失败") || text.contains("降级") || text.contains("未配置") {
            return .systemOrange
        }
        if text.contains("当前模式") || text.contains("调用本机") || text.contains("云端") || text.contains("已复制") {
            return PDMDesign.accentTint
        }
        return .secondaryLabelColor
    }

    private func applyFilterPopupAppearance(_ popup: NSPopUpButton) {
        popup.contentTintColor = .secondaryLabelColor
        popup.layer?.backgroundColor = PDMDesign.mutedFill.cgColor
        popup.layer?.borderColor = PDMDesign.line.cgColor
        popup.layer?.shadowColor = NSColor.black.withAlphaComponent(0.08).cgColor
        popup.layer?.shadowOpacity = 1
        popup.layer?.shadowRadius = 6
        popup.layer?.shadowOffset = CGSize(width: 0, height: 1)
        popup.attributedTitle = NSAttributedString(
            string: popup.title,
            attributes: [.foregroundColor: NSColor.secondaryLabelColor, .font: popup.font ?? NSFont.systemFont(ofSize: 11.5)]
        )
    }

    private func applyChipAppearance(_ button: NSButton) {
        button.contentTintColor = .secondaryLabelColor
        button.layer?.backgroundColor = PDMDesign.mutedFill.cgColor
        button.layer?.borderColor = PDMDesign.line.cgColor
        applyButtonTitle(button, color: .secondaryLabelColor)
    }

    private func applySecondaryButtonAppearance(_ button: NSButton, controlSize: NSControl.ControlSize) {
        button.contentTintColor = .secondaryLabelColor
        button.layer?.cornerRadius = controlSize == .mini ? 10 : 13
        button.layer?.backgroundColor = PDMDesign.mutedFill.cgColor
        button.layer?.borderColor = PDMDesign.line.cgColor
        if !button.constraints.contains(where: {
            $0.firstAttribute == .height && $0.relation == .greaterThanOrEqual && $0.constant == (controlSize == .mini ? 24 : 28)
        }) {
            button.heightAnchor.constraint(greaterThanOrEqualToConstant: controlSize == .mini ? 24 : 28).isActive = true
        }
        applyButtonTitle(button, color: .secondaryLabelColor)
    }

    private func applyPrimaryButtonAppearance(_ button: NSButton) {
        button.contentTintColor = .white
        button.alignment = .center
        button.setContentHuggingPriority(.required, for: .horizontal)
        button.layer?.backgroundColor = PDMDesign.accentTint.cgColor
        button.layer?.borderColor = PDMDesign.accentTint.cgColor
        button.layer?.cornerRadius = 13
        applyButtonTitle(button, color: .white)
    }

    private func applyButtonTitle(_ button: NSButton, color: NSColor) {
        button.attributedTitle = NSAttributedString(
            string: button.title,
            attributes: [.foregroundColor: color, .font: button.font ?? NSFont.systemFont(ofSize: 12)]
        )
    }

    private func applyCardBoxAppearance(_ box: NSBox) {
        box.cornerRadius = PDMDesign.cardRadius
        box.borderColor = PDMDesign.line
        box.fillColor = PDMDesign.surface
        box.layer?.backgroundColor = PDMDesign.surface.cgColor
        box.layer?.borderColor = PDMDesign.line.cgColor
        box.layer?.shadowColor = PDMDesign.cardShadow.cgColor
        box.layer?.shadowOpacity = 0.72
    }

    private func applyEvidenceCardAppearance(_ card: NSBox) {
        card.cornerRadius = 11
        card.borderColor = PDMDesign.line
        card.fillColor = PDMDesign.mutedFill
        card.layer?.backgroundColor = PDMDesign.mutedFill.cgColor
        card.layer?.borderColor = PDMDesign.line.cgColor

        func applyDescendants(of view: NSView) {
            for child in view.subviews {
                if let checkbox = child as? EvidenceCheckButton {
                    checkbox.contentTintColor = .labelColor
                    applyButtonTitle(checkbox, color: .labelColor)
                } else if let action = child as? EvidenceActionButton {
                    applySecondaryButtonAppearance(action, controlSize: action.controlSize)
                } else if let label = child as? NSTextField {
                    if label.stringValue.contains("⚠") {
                        label.textColor = .systemOrange
                    } else if label.stringValue.contains("✓") {
                        label.textColor = PDMDesign.accentTint
                    } else {
                        label.textColor = .labelColor
                    }
                }
                applyDescendants(of: child)
            }
        }
        applyDescendants(of: card)
    }

    private func applyScrollViewAppearance(_ scrollView: NSScrollView) {
        scrollView.drawsBackground = true
        scrollView.backgroundColor = PDMDesign.surface
        scrollView.layer?.backgroundColor = PDMDesign.surface.cgColor
        scrollView.contentView.drawsBackground = true
        scrollView.contentView.backgroundColor = PDMDesign.surface
        scrollView.contentView.layer?.backgroundColor = PDMDesign.surface.cgColor
    }

    private func applyModelPickerAppearance() {
        func visit(_ view: NSView) {
            for child in view.subviews {
                if let button = child as? NSButton {
                    button.bezelStyle = .rounded
                    button.isBordered = false
                    button.contentTintColor = .secondaryLabelColor
                    button.wantsLayer = true
                    button.layer?.cornerRadius = 13
                    button.layer?.backgroundColor = PDMDesign.mutedFill.cgColor
                    button.layer?.borderColor = PDMDesign.line.cgColor
                    button.layer?.borderWidth = 0.6
                    applyButtonTitle(button, color: .secondaryLabelColor)
                    if !button.constraints.contains(where: {
                        $0.firstAttribute == .height && $0.relation == .greaterThanOrEqual && $0.constant == 30
                    }) {
                        button.heightAnchor.constraint(greaterThanOrEqualToConstant: 30).isActive = true
                    }
                }
                visit(child)
            }
        }
        visit(modelPicker)
    }
}

private final class QuickReviewChipButton: NSButton {
    let chipQuery: String
    let chipDays: Int
    init(title: String, query: String, days: Int) {
        self.chipQuery = query
        self.chipDays = days
        super.init(frame: .zero)
        self.title = title
    }
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }
}

private final class EvidenceCheckButton: NSButton {
    let evidenceId: String
    init(evidenceId: String) {
        self.evidenceId = evidenceId
        super.init(frame: .zero)
    }
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }
}

private final class EvidenceActionButton: NSButton {
    let item: ReviewEvidenceItem
    init(title: String, item: ReviewEvidenceItem) {
        self.item = item
        super.init(frame: .zero)
        self.title = title
    }
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }
}

private final class FlippedReviewContainerView: NSView {
    override var isFlipped: Bool { true }
}

extension SmartReviewView {
    func applyStudioStyle(_ style: StudioStyle) {
        _ = style
        queryField.controlSize = .large
        applyThemeAndAppearance()
    }
}
