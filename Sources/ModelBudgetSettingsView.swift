import AppKit
import Foundation

/// M3「模型与预算」设置面板（纯原生 AppKit，无第三方依赖）：
/// - 默认模式：无模型纯离线检索（不联网、不加载模型，保留核心检索与原文校验）
/// - 本地模型（Ollama）：服务地址、模型选择（qwen3:8b / qwen3:4b 等）、思考模式开关（think: true/false）、空闲卸载策略、连接测试
/// - 云端模型（默认关闭，用户显式开启）：DeepSeek Flash Low（默认低档），预留 OpenAI / Claude / Gemini / 自定义兼容 API（API Key 安全保存于本机凭据文件，绝不写入源码或日志）
/// - 真实预算管理：单次/每日/每月上限（元）、已用估算与调用/Token 统计、超预算强制拦截云端调用并自动降级回本地检索
public final class ModelBudgetSettingsView: NSView {
    private var bridgeConfig: BridgeConfig
    private var modelConfig = ModelBudgetConfig()
    private var usageStats = ModelUsageStats()
    private var themeObserver: NSObjectProtocol?

    // 1. 运行模式（默认无感自动兜底：平时纯本地秒搜，仅 UNKNOWN 时自动兜底）
    private let modeSegment = NSSegmentedControl(
        labels: ["无感自动兜底（默认）", "仅纯离线（不调模型）"],
        trackingMode: .selectOne,
        target: nil,
        action: nil
    )
    private let modeHintLabel = NSTextField(wrappingLabelWithString: "")

    // 2. 本地 Ollama 配置
    private let ollamaUrlField = NSTextField()
    private let ollamaModelPicker = SearchableModelPicker(
        initialModel: "qwen3:8b",
        options: ProviderCatalog.defaultOllamaModels
    )
    private let ollamaThinkSwitch = NSSwitch()
    private let ollamaKeepAlivePopup = NSPopUpButton()
    private let testOllamaButton = NSButton(title: "测试并拉取模型", target: nil, action: nil)
    private let ollamaStatusLabel = NSTextField(wrappingLabelWithString: "")

    // 3. 云端模型配置
    private let cloudEnabledSwitch = NSSwitch()
    private let cloudProviderPopup = NSPopUpButton()
    private let cloudModelPicker = SearchableModelPicker(
        initialModel: "deepseek-flash@low",
        options: ProviderCatalog.preset(for: "deepseek").presetModels
    )
    private let fetchCloudModelsButton = NSButton(title: "刷新 /v1/models", target: nil, action: nil)
    private let cloudBaseUrlField = NSTextField()
    private let cloudApiKeyField = NSSecureTextField()
    private let saveKeyButton = NSButton(title: "保存到本机凭据文件", target: nil, action: nil)
    private let testCloudButton = NSButton(title: "测试云端连接", target: nil, action: nil)
    private let clearKeyButton = NSButton(title: "清除 Key", target: nil, action: nil)
    private let keyStatusLabel = NSTextField(labelWithString: "")
    private let cloudStatusLabel = NSTextField(wrappingLabelWithString: "")

    // 4. 预算管理与统计
    private let perCallLimitField = NSTextField()
    private let dailyLimitField = NSTextField()
    private let monthlyLimitField = NSTextField()
    private let saveAllButton = NSButton(title: "保存模型与预算配置", target: nil, action: nil)
    private let simulateOverBudgetButton = NSButton(title: "验证超预算拦截降级", target: nil, action: nil)
    private let resetUsageButton = NSButton(title: "重置用量统计", target: nil, action: nil)
    private let usageSummaryLabel = NSTextField(wrappingLabelWithString: "")
    private let feedbackLabel = NSTextField(wrappingLabelWithString: "")

    private var providerPresets: [ProviderPresetItem] = ProviderCatalog.defaultProviders
    private var cachedModelsByProvider: [String: [ModelOptionItem]] = [:]
    private let keepAliveValues = ["0", "5m", "15m", "30m"]
    private let keepAliveLabels = ["立即卸载（0）", "空闲 5 分钟卸载（5m）", "空闲 15 分钟卸载（15m）", "空闲 30 分钟卸载（30m）"]

    public var onModelConfigChanged: ((ModelBudgetConfig) -> Void)?
    public var onMonthlySpendUpdated: ((Double) -> Void)?

    public init(bridgeConfig: BridgeConfig) {
        self.bridgeConfig = bridgeConfig
        super.init(frame: .zero)
        setupUI()
        installThemeObserver()
        reloadFromBackend()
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

    private func setLayerBackgroundColor(_ view: NSView, color: NSColor) {
        view.wantsLayer = true
        effectiveAppearance.performAsCurrentDrawingAppearance {
            view.layer?.backgroundColor = color.cgColor
        }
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

    private func refreshSecondaryButtons() {
        for button in [testOllamaButton, fetchCloudModelsButton, saveKeyButton, testCloudButton, clearKeyButton, simulateOverBudgetButton, resetUsageButton] {
            applySecondaryButtonStyle(button)
        }
    }

    private func applyThemeAndAppearance() {
        window?.appearance = StudioStyle.shared.appearance
        setLayerBackgroundColor(self, color: PDMDesign.canvas)
        applyStudioStyle(StudioStyle.shared)
        renderState()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    public func updateBridgeConfig(_ newConfig: BridgeConfig) {
        self.bridgeConfig = newConfig
        reloadFromBackend()
    }

    public func reloadFromBackend() {
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.getModelConfig()
            DispatchQueue.main.async {
                guard let self else { return }
                if resp.ok {
                    self.modelConfig = resp.config
                    self.usageStats = resp.usage
                    self.renderState()
                    self.onModelConfigChanged?(resp.config)
                    self.onMonthlySpendUpdated?(resp.usage.monthlyCostCny)
                } else {
                    self.feedbackLabel.textColor = .systemRed
                    self.feedbackLabel.stringValue = "加载模型与预算配置失败：\(resp.error ?? "未知错误")"
                }
            }
        }
    }

    // MARK: - UI 构建

    private func setupUI() {
        let scrollView = NSScrollView()
        scrollView.hasVerticalScroller = true
        scrollView.borderType = .noBorder
        scrollView.drawsBackground = false
        scrollView.translatesAutoresizingMaskIntoConstraints = false
        addSubview(scrollView)

        NSLayoutConstraint.activate([
            scrollView.topAnchor.constraint(equalTo: topAnchor),
            scrollView.leadingAnchor.constraint(equalTo: leadingAnchor),
            scrollView.trailingAnchor.constraint(equalTo: trailingAnchor),
            scrollView.bottomAnchor.constraint(equalTo: bottomAnchor)
        ])

        let container = FlippedSettingsContainerView()
        container.translatesAutoresizingMaskIntoConstraints = false
        scrollView.documentView = container

        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 12
        stack.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(stack)

        NSLayoutConstraint.activate([
            container.widthAnchor.constraint(equalTo: scrollView.contentView.widthAnchor),
            stack.topAnchor.constraint(equalTo: container.topAnchor, constant: 4),
            stack.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 2),
            stack.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -14),
            stack.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -8)
        ])

        // 0. 顶部原则提示
        let banner = makeCardBox(fillColor: NSColor.systemGreen.withAlphaComponent(0.08))
        let bannerLbl = NSTextField(
            wrappingLabelWithString: "无感兜底、始终脱敏与费用透明：默认平时 100% 纯本地秒搜（不联网、不占内存、零费用）；仅当纯本地搜不到（UNKNOWN）时，才自动叫醒本地 Ollama（用完立即卸载）或已开启且未超预算的云端模型兜底，发往模型的片段始终脱敏且所有结果仍须通过 SHA-256 原文校验。"
        )
        bannerLbl.font = NSFont.systemFont(ofSize: 12)
        embed(bannerLbl, in: banner)
        stack.addArrangedSubview(banner)
        banner.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 1. 模式选择卡片
        let modeCard = makeCardBox()
        let modeStack = makeSectionStack(title: "1. 检索增强模式", subtitle: "无需手动来回切换，平时纯本地秒搜，搜不到才无感兜底")
        modeSegment.selectedSegment = 0
        modeSegment.segmentStyle = .rounded
        modeSegment.target = self
        modeSegment.action = #selector(handleModeChanged)
        modeHintLabel.font = NSFont.systemFont(ofSize: 12)
        modeHintLabel.textColor = .secondaryLabelColor
        modeStack.addArrangedSubview(modeSegment)
        modeStack.addArrangedSubview(modeHintLabel)
        modeHintLabel.widthAnchor.constraint(equalTo: modeStack.widthAnchor).isActive = true
        embed(modeStack, in: modeCard)
        stack.addArrangedSubview(modeCard)
        modeCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 2. 本地模型（Ollama）卡片
        let ollamaCard = makeCardBox()
        let ollamaStack = makeSectionStack(title: "2. 本地模型（Ollama）", subtitle: "仅连接本机服务，零云端费用")

        ollamaUrlField.placeholderString = "http://127.0.0.1:11434"
        ollamaUrlField.font = NSFont.monospacedSystemFont(ofSize: 12, weight: .regular)

        ollamaModelPicker.onRefreshRequested = { [weak self] completion in
            self?.fetchOllamaModelsForPicker(completion: completion)
        }

        ollamaKeepAlivePopup.addItems(withTitles: keepAliveLabels)

        stylePillButton(testOllamaButton)
        testOllamaButton.target = self
        testOllamaButton.action = #selector(handleTestOllama)

        ollamaStatusLabel.font = NSFont.systemFont(ofSize: 11)
        ollamaStatusLabel.textColor = .secondaryLabelColor
        ollamaStatusLabel.stringValue = "提示：点击模型下拉框可搜索或拉取本机 Ollama 已安装模型；未运行 Ollama 不影响离线检索。"

        ollamaStack.addArrangedSubview(makeLabeledRow(label: "服务地址：", control: ollamaUrlField))
        ollamaStack.addArrangedSubview(makeLabeledRow(label: "本地模型：", control: ollamaModelPicker))

        let thinkRow = NSStackView()
        thinkRow.orientation = .horizontal
        thinkRow.alignment = .centerY
        thinkRow.spacing = 8
        let thinkLbl = makeRowLabel("思考模式（think）：")
        let thinkDesc = NSTextField(labelWithString: "控制 Ollama think: true/false 开关（关闭更快、省内存）")
        thinkDesc.font = NSFont.systemFont(ofSize: 11)
        thinkDesc.textColor = .secondaryLabelColor
        thinkRow.addArrangedSubview(thinkLbl)
        thinkRow.addArrangedSubview(ollamaThinkSwitch)
        thinkRow.addArrangedSubview(thinkDesc)
        ollamaStack.addArrangedSubview(thinkRow)

        let keepRow = makeLabeledRow(label: "空闲卸载策略：", control: ollamaKeepAlivePopup)
        keepRow.addArrangedSubview(testOllamaButton)
        ollamaStack.addArrangedSubview(keepRow)
        ollamaStack.addArrangedSubview(ollamaStatusLabel)
        ollamaStatusLabel.widthAnchor.constraint(equalTo: ollamaStack.widthAnchor).isActive = true

        embed(ollamaStack, in: ollamaCard)
        stack.addArrangedSubview(ollamaCard)
        ollamaCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 3. 云端模型（默认关闭）卡片
        let cloudCard = makeCardBox()
        let cloudStack = makeSectionStack(title: "3. 云端模型（默认关闭，需显式开启）", subtitle: "API Key 存在本机 cloud_api_keys.json，文件权限设为仅当前用户可读写")

        let cloudSwitchRow = NSStackView()
        cloudSwitchRow.orientation = .horizontal
        cloudSwitchRow.alignment = .centerY
        cloudSwitchRow.spacing = 8
        cloudEnabledSwitch.target = self
        cloudEnabledSwitch.action = #selector(handleCloudToggleChanged)
        let cloudSwitchDesc = NSTextField(labelWithString: "显式启用云端模型（开启后仍受下方单次/每日/每月预算严格保护）")
        cloudSwitchDesc.font = NSFont.systemFont(ofSize: 12)
        cloudSwitchRow.addArrangedSubview(makeRowLabel("启用云端模型："))
        cloudSwitchRow.addArrangedSubview(cloudEnabledSwitch)
        cloudSwitchRow.addArrangedSubview(cloudSwitchDesc)
        cloudStack.addArrangedSubview(cloudSwitchRow)

        for preset in providerPresets {
            cloudProviderPopup.addItem(withTitle: preset.label)
        }
        cloudProviderPopup.target = self
        cloudProviderPopup.action = #selector(handleProviderChanged)

        cloudModelPicker.onRefreshRequested = { [weak self] completion in
            self?.fetchCloudModelsForPicker(completion: completion)
        }
        stylePillButton(fetchCloudModelsButton)
        fetchCloudModelsButton.controlSize = .small
        fetchCloudModelsButton.target = self
        fetchCloudModelsButton.action = #selector(handleFetchCloudModelsClicked)

        cloudBaseUrlField.font = NSFont.monospacedSystemFont(ofSize: 12, weight: .regular)
        cloudApiKeyField.placeholderString = "输入 API Key（按服务商保存在本机凭据文件）"

        stylePillButton(saveKeyButton)
        saveKeyButton.controlSize = .small
        saveKeyButton.target = self
        saveKeyButton.action = #selector(handleSaveApiKey)

        stylePillButton(testCloudButton)
        testCloudButton.controlSize = .small
        testCloudButton.target = self
        testCloudButton.action = #selector(handleTestCloud)

        stylePillButton(clearKeyButton)
        clearKeyButton.controlSize = .small
        clearKeyButton.target = self
        clearKeyButton.action = #selector(handleClearApiKey)

        keyStatusLabel.font = NSFont.systemFont(ofSize: 11)
        keyStatusLabel.textColor = .secondaryLabelColor

        cloudStatusLabel.font = NSFont.systemFont(ofSize: 11)
        cloudStatusLabel.textColor = .secondaryLabelColor
        cloudStatusLabel.stringValue = "提示：点击模型下拉框支持实时搜索、手动输入任意 Model ID，或一键拉取 /v1/models 最新模型列表。"

        cloudStack.addArrangedSubview(makeLabeledRow(label: "服务商档位：", control: cloudProviderPopup))
        let cloudModelRow = makeLabeledRow(label: "模型选择：", control: cloudModelPicker)
        cloudModelRow.addArrangedSubview(fetchCloudModelsButton)
        cloudStack.addArrangedSubview(cloudModelRow)
        cloudStack.addArrangedSubview(makeLabeledRow(label: "接口地址：", control: cloudBaseUrlField))

        let keyRow = makeLabeledRow(label: "API Key：", control: cloudApiKeyField)
        keyRow.addArrangedSubview(saveKeyButton)
        keyRow.addArrangedSubview(testCloudButton)
        keyRow.addArrangedSubview(clearKeyButton)
        cloudStack.addArrangedSubview(keyRow)
        cloudStack.addArrangedSubview(keyStatusLabel)
        cloudStack.addArrangedSubview(cloudStatusLabel)
        cloudStatusLabel.widthAnchor.constraint(equalTo: cloudStack.widthAnchor).isActive = true

        embed(cloudStack, in: cloudCard)
        stack.addArrangedSubview(cloudCard)
        cloudCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 4. 真实预算管理与统计卡片
        let budgetCard = makeCardBox()
        let budgetStack = makeSectionStack(title: "4. 预算上限与用量统计（人民币 · 元）", subtitle: "超限时强制拦截云端调用并自动降级回本地离线检索")

        let limitsRow = NSStackView()
        limitsRow.orientation = .horizontal
        limitsRow.alignment = .centerY
        limitsRow.spacing = 10

        for (title, field) in [
            ("单次上限(元)：", perCallLimitField),
            ("每日上限(元)：", dailyLimitField),
            ("每月上限(元)：", monthlyLimitField)
        ] {
            let lbl = NSTextField(labelWithString: title)
            lbl.font = NSFont.systemFont(ofSize: 12)
            field.font = NSFont.monospacedSystemFont(ofSize: 12, weight: .regular)
            field.alignment = .right
            field.widthAnchor.constraint(equalToConstant: 72).isActive = true
            limitsRow.addArrangedSubview(lbl)
            limitsRow.addArrangedSubview(field)
        }
        budgetStack.addArrangedSubview(limitsRow)

        usageSummaryLabel.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        usageSummaryLabel.textColor = .labelColor
        budgetStack.addArrangedSubview(usageSummaryLabel)
        usageSummaryLabel.widthAnchor.constraint(equalTo: budgetStack.widthAnchor).isActive = true

        let actionRow = NSStackView()
        actionRow.orientation = .horizontal
        actionRow.alignment = .centerY
        actionRow.spacing = 8

        stylePillButton(saveAllButton, emphasis: true)
        saveAllButton.contentTintColor = PDMDesign.accentTint
        saveAllButton.target = self
        saveAllButton.action = #selector(handleSaveAllConfig)

        stylePillButton(simulateOverBudgetButton)
        simulateOverBudgetButton.target = self
        simulateOverBudgetButton.action = #selector(handleSimulateOverBudget)

        stylePillButton(resetUsageButton)
        resetUsageButton.target = self
        resetUsageButton.action = #selector(handleResetUsage)

        actionRow.addArrangedSubview(saveAllButton)
        actionRow.addArrangedSubview(simulateOverBudgetButton)
        actionRow.addArrangedSubview(resetUsageButton)
        budgetStack.addArrangedSubview(actionRow)

        feedbackLabel.font = NSFont.systemFont(ofSize: 12)
        feedbackLabel.textColor = .secondaryLabelColor
        feedbackLabel.stringValue = "就绪：修改后点击「保存模型与预算配置」立即生效。"
        budgetStack.addArrangedSubview(feedbackLabel)
        feedbackLabel.widthAnchor.constraint(equalTo: budgetStack.widthAnchor).isActive = true

        embed(budgetStack, in: budgetCard)
        stack.addArrangedSubview(budgetCard)
        budgetCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
    }

    // MARK: - 状态渲染

    private func renderState() {
        switch modelConfig.mode {
        case "offline":
            modeSegment.selectedSegment = 1
            modeHintLabel.stringValue = "当前模式：仅纯离线检索（永不调用本地或云端模型，零延迟、零内存、零费用）。"
        default:
            modeSegment.selectedSegment = 0
            let cloudDesc = modelConfig.cloud.enabled ? " → 云端 \(modelConfig.cloud.provider)（预算保护）" : "（云端未开启）"
            modeHintLabel.stringValue = "当前模式：无感自动兜底（默认）——平时纯本地秒搜，仅搜不到（UNKNOWN）时自动叫醒本地 Ollama（\(modelConfig.ollama.model)，卸载 \(modelConfig.ollama.keepAlive)）\(cloudDesc)。"
        }

        ollamaUrlField.stringValue = modelConfig.ollama.baseUrl
        ollamaModelPicker.setSelectedModel(modelConfig.ollama.model)
        ollamaThinkSwitch.state = modelConfig.ollama.think ? .on : .off
        if let idx = keepAliveValues.firstIndex(of: modelConfig.ollama.keepAlive) {
            ollamaKeepAlivePopup.selectItem(at: idx)
        } else {
            ollamaKeepAlivePopup.selectItem(at: 0)
        }

        cloudEnabledSwitch.state = modelConfig.cloud.enabled ? .on : .off
        if let pIdx = providerPresets.firstIndex(where: { $0.id == modelConfig.cloud.provider }) {
            cloudProviderPopup.selectItem(at: pIdx)
        } else {
            cloudProviderPopup.selectItem(at: 0)
        }
        let prov = currentSelectedProvider()
        let provOptions = cachedModelsByProvider[prov] ?? ProviderCatalog.preset(for: prov).presetModels
        cloudModelPicker.setOptions(provOptions)
        cloudModelPicker.setSelectedModel(modelConfig.cloud.model)
        cloudBaseUrlField.stringValue = modelConfig.cloud.baseUrl
        updateCloudFieldsEnabled()
        updateKeyStatusLabel()

        perCallLimitField.stringValue = String(format: "%.2f", modelConfig.budget.perCallLimitCny)
        dailyLimitField.stringValue = String(format: "%.2f", modelConfig.budget.dailyLimitCny)
        monthlyLimitField.stringValue = String(format: "%.2f", modelConfig.budget.monthlyLimitCny)

        let dailyStr = String(format: "¥%.4f / ¥%.2f", usageStats.dailyCostCny, modelConfig.budget.dailyLimitCny)
        let monthlyStr = String(format: "¥%.4f / ¥%.2f", usageStats.monthlyCostCny, modelConfig.budget.monthlyLimitCny)
        let blockedNote = usageStats.lastBlockedReason.map { "\n最近拦截：\($0)" } ?? ""
        usageSummaryLabel.stringValue = """
        今日已用估算：\(dailyStr)   |   本月已用估算：\(monthlyStr)
        本地调用：\(usageStats.localCalls) 次（\(usageStats.localTokens) tokens）   |   云端调用：\(usageStats.cloudCalls) 次（\(usageStats.cloudTokens) tokens）   |   超预算拦截：\(usageStats.blockedCount) 次\(blockedNote)
        """
    }

    private func updateCloudFieldsEnabled() {
        let on = (cloudEnabledSwitch.state == .on)
        cloudProviderPopup.isEnabled = on
        cloudModelPicker.isEnabled = on
        fetchCloudModelsButton.isEnabled = on
        cloudBaseUrlField.isEnabled = on
        cloudApiKeyField.isEnabled = on
        saveKeyButton.isEnabled = on
        testCloudButton.isEnabled = on
        clearKeyButton.isEnabled = on
        refreshSecondaryButtons()
    }

    private func updateKeyStatusLabel() {
        let provider = currentSelectedProvider()
        let inKeychain = KeychainKeyStore.hasKey(forProvider: provider)
        if inKeychain {
            keyStatusLabel.textColor = .systemGreen
            keyStatusLabel.stringValue = "当前服务商（\(provider)）API Key：已安全保存（仅存本机凭据文件，不落盘日志）"
        } else {
            keyStatusLabel.textColor = .secondaryLabelColor
            keyStatusLabel.stringValue = "当前服务商（\(provider)）API Key：未配置（调用时将自动降级回本地离线检索）"
        }
    }

    private func currentSelectedProvider() -> String {
        let idx = cloudProviderPopup.indexOfSelectedItem
        if idx >= 0 && idx < providerPresets.count {
            return providerPresets[idx].id
        }
        return "deepseek"
    }

    private func collectConfigFromUI() -> ModelBudgetConfig {
        let cloudOn = (cloudEnabledSwitch.state == .on)
        let mode = (modeSegment.selectedSegment == 1) ? "offline" : "auto"

        let keepIdx = ollamaKeepAlivePopup.indexOfSelectedItem
        let keepAlive = (keepIdx >= 0 && keepIdx < keepAliveValues.count) ? keepAliveValues[keepIdx] : "0"
        let provider = currentSelectedProvider()
        let hasKey = KeychainKeyStore.hasKey(forProvider: provider)

        let perCall = Double(perCallLimitField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)) ?? modelConfig.budget.perCallLimitCny
        let daily = Double(dailyLimitField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)) ?? modelConfig.budget.dailyLimitCny
        let monthly = Double(monthlyLimitField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)) ?? modelConfig.budget.monthlyLimitCny

        let selectedOllamaModel = ollamaModelPicker.selectedModelId.trimmingCharacters(in: .whitespacesAndNewlines)
        let selectedCloudModel = cloudModelPicker.selectedModelId.trimmingCharacters(in: .whitespacesAndNewlines)

        return ModelBudgetConfig(
            mode: mode,
            ollama: OllamaModelConfig(
                baseUrl: ollamaUrlField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines),
                model: selectedOllamaModel.isEmpty ? "qwen3:8b" : selectedOllamaModel,
                think: ollamaThinkSwitch.state == .on,
                keepAlive: keepAlive
            ),
            cloud: CloudModelConfig(
                enabled: cloudOn,
                provider: provider,
                model: selectedCloudModel.isEmpty ? ProviderCatalog.preset(for: provider).defaultModel : selectedCloudModel,
                baseUrl: cloudBaseUrlField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines),
                apiKeyConfigured: hasKey
            ),
            budget: BudgetConfig(
                perCallLimitCny: max(0, perCall),
                dailyLimitCny: max(0, daily),
                monthlyLimitCny: max(0, monthly)
            )
        )
    }

    // MARK: - 交互事件

    @objc private func handleModeChanged() {
        let draft = collectConfigFromUI()
        modelConfig = draft
        renderState()
    }

    @objc private func handleCloudToggleChanged() {
        updateCloudFieldsEnabled()
        let draft = collectConfigFromUI()
        modelConfig = draft
        renderState()
    }

    @objc private func handleTestCloud() {
        let provider = currentSelectedProvider()
        let preset = ProviderCatalog.preset(for: provider)
        let baseUrlRaw = cloudBaseUrlField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let baseUrl = baseUrlRaw.isEmpty ? preset.defaultBaseUrl : baseUrlRaw
        let inputKey = cloudApiKeyField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let apiKey = inputKey.isEmpty ? (KeychainKeyStore.loadKey(forProvider: provider) ?? "") : inputKey

        guard !apiKey.isEmpty else {
            cloudStatusLabel.textColor = .systemOrange
            cloudStatusLabel.stringValue = "未检测到 \(provider) 的 API Key：请先输入并点击「保存到本机凭据文件」后再测试连接。"
            return
        }

        let trimmedBase = baseUrl.hasSuffix("/") ? String(baseUrl.dropLast()) : baseUrl
        let targetUrlStr = trimmedBase.hasSuffix("/models") ? trimmedBase : "\(trimmedBase)/models"
        guard let url = URL(string: targetUrlStr) else {
            cloudStatusLabel.textColor = .systemRed
            cloudStatusLabel.stringValue = "接口地址格式无效：\(baseUrl)"
            return
        }
        // 安全护栏：预设供应商仅允许连接官方可信域名，防止同供应商改地址偷发密钥
        if !preset.allowedHosts.isEmpty {
            let hosts = Set(preset.allowedHosts.map { $0.lowercased() })
            let host = (url.host ?? "").lowercased()
            guard url.scheme?.lowercased() == "https", hosts.contains(host) else {
                cloudStatusLabel.textColor = .systemRed
                cloudStatusLabel.stringValue = "已拦截不可信地址（\(host)）：\(provider) 密钥仅允许发往官方 HTTPS 域名 \(hosts.sorted().joined(separator: ", "))；如需自定义地址请切换为「自定义 OpenAI 兼容 API」并重新保存专属密钥。"
                return
            }
        }

        testCloudButton.isEnabled = false
        applySecondaryButtonStyle(testCloudButton)
        cloudStatusLabel.textColor = .secondaryLabelColor
        cloudStatusLabel.stringValue = "正在测试云端 \(provider) 连接（\(targetUrlStr)）..."

        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 8.0)
        req.httpMethod = "GET"
        if provider == "claude" {
            req.setValue(apiKey, forHTTPHeaderField: "x-api-key")
            req.setValue("2023-06-01", forHTTPHeaderField: "anthropic-version")
        } else {
            req.setValue("Bearer \(apiKey)", forHTTPHeaderField: "Authorization")
        }

        let start = Date()
        URLSession.shared.dataTask(with: req) { [weak self] _, response, error in
            let ms = Int(Date().timeIntervalSince(start) * 1000)
            DispatchQueue.main.async {
                guard let self else { return }
                self.testCloudButton.isEnabled = (self.cloudEnabledSwitch.state == .on)
                self.applySecondaryButtonStyle(self.testCloudButton)
                if let error {
                    self.cloudStatusLabel.textColor = .systemOrange
                    self.cloudStatusLabel.stringValue = "连接失败（\(ms) ms）：\(error.localizedDescription)（不影响本地离线检索）"
                    return
                }
                let code = (response as? HTTPURLResponse)?.statusCode ?? 0
                if (200...299).contains(code) {
                    self.cloudStatusLabel.textColor = .systemGreen
                    self.cloudStatusLabel.stringValue = "已连接云端 \(provider)（\(ms) ms · HTTP \(code)），API Key 有效！"
                } else if code == 401 || code == 403 {
                    self.cloudStatusLabel.textColor = .systemRed
                    self.cloudStatusLabel.stringValue = "认证失败（HTTP \(code) · \(ms) ms）：请检查 \(provider) API Key 是否正确或有效。"
                } else {
                    self.cloudStatusLabel.textColor = .systemOrange
                    self.cloudStatusLabel.stringValue = "服务端返回 HTTP \(code)（\(ms) ms）：网络可达，但接口路径或权限需核对。"
                }
            }
        }.resume()
    }

    @objc private func handleProviderChanged() {
        let key = currentSelectedProvider()
        let preset = ProviderCatalog.preset(for: key)
        cloudBaseUrlField.stringValue = preset.defaultBaseUrl
        let opts = cachedModelsByProvider[key] ?? preset.presetModels
        cloudModelPicker.setOptions(opts, status: "已切换至 \(preset.label)（\(opts.count) 个可选模型）")
        cloudModelPicker.setSelectedModel(preset.defaultModel)
        updateKeyStatusLabel()
    }

    @objc private func handleFetchCloudModelsClicked() {
        cloudModelPicker.triggerRefresh()
    }

    private func fetchCloudModelsForPicker(completion: @escaping ([ModelOptionItem], String) -> Void) {
        let provider = currentSelectedProvider()
        let baseUrl = cloudBaseUrlField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let res = backend.fetchProviderModels(provider: provider, baseUrl: baseUrl)
            DispatchQueue.main.async {
                guard let self else { return }
                if !res.models.isEmpty {
                    self.cachedModelsByProvider[provider] = res.models
                }
                self.cloudStatusLabel.textColor = res.fetchedLive ? .systemGreen : .systemOrange
                self.cloudStatusLabel.stringValue = res.message
                completion(res.models, res.message)
            }
        }
    }

    private func fetchOllamaModelsForPicker(completion: @escaping ([ModelOptionItem], String) -> Void) {
        let rawUrl = ollamaUrlField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let url = rawUrl.isEmpty ? "http://127.0.0.1:11434" : rawUrl
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let res = backend.fetchProviderModels(provider: "ollama", baseUrl: url)
            DispatchQueue.main.async {
                guard let self else { return }
                self.ollamaStatusLabel.textColor = res.fetchedLive ? .systemGreen : .systemOrange
                self.ollamaStatusLabel.stringValue = res.message
                completion(res.models, res.message)
            }
        }
    }

    @objc private func handleSaveApiKey() {
        let provider = currentSelectedProvider()
        let rawKey = cloudApiKeyField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !rawKey.isEmpty else {
            feedbackLabel.textColor = .systemOrange
            feedbackLabel.stringValue = "请先输入 API Key 再点击保存。"
            return
        }
        let saved = KeychainKeyStore.saveKey(rawKey, forProvider: provider)
        cloudApiKeyField.stringValue = ""
        if saved {
            modelConfig.cloud.apiKeyConfigured = true
            updateKeyStatusLabel()
            feedbackLabel.textColor = .systemGreen
            feedbackLabel.stringValue = "已将 \(provider) API Key 安全存入 本机凭据文件（未写入源码或日志），请点击「保存模型与预算配置」同步状态。"
        } else {
            feedbackLabel.textColor = .systemRed
            feedbackLabel.stringValue = "写入本机凭据文件失败，请检查本机凭据文件访问权限。"
        }
    }

    @objc private func handleClearApiKey() {
        let provider = currentSelectedProvider()
        let deleted = KeychainKeyStore.deleteKey(forProvider: provider)
        guard deleted else {
            feedbackLabel.textColor = .systemRed
            feedbackLabel.stringValue = "清除 \(provider) API Key 失败：本机凭据文件拒绝删除，请检查权限。"
            return
        }
        modelConfig.cloud.apiKeyConfigured = false
        cloudApiKeyField.stringValue = ""
        updateKeyStatusLabel()
        feedbackLabel.textColor = .systemOrange
        feedbackLabel.stringValue = "已清除 \(provider) API Key（含会话内存缓存），正在同步持久配置..."

        let draft = collectConfigFromUI()
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.saveModelConfig(draft)
            DispatchQueue.main.async {
                guard let self else { return }
                if resp.ok {
                    self.modelConfig = resp.config
                    self.usageStats = resp.usage
                    self.renderState()
                    self.onModelConfigChanged?(resp.config)
                    self.onMonthlySpendUpdated?(resp.usage.monthlyCostCny)
                    self.feedbackLabel.textColor = .systemGreen
                    self.feedbackLabel.stringValue = "已从本机凭据文件、内存缓存与本地配置彻底清除 \(provider) API Key。"
                } else {
                    self.feedbackLabel.textColor = .systemRed
                    self.feedbackLabel.stringValue = "本机凭据已清除，但同步配置失败：\(resp.error ?? "未知错误")"
                }
            }
        }
    }

    @objc private func handleTestOllama() {
        let rawUrl = ollamaUrlField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let url = rawUrl.isEmpty ? "http://127.0.0.1:11434" : rawUrl
        if let parsed = URL(string: url) {
            let host = (parsed.host ?? "").lowercased()
            if !["127.0.0.1", "localhost", "::1"].contains(host) {
                ollamaStatusLabel.textColor = .systemRed
                ollamaStatusLabel.stringValue = "已拦截非本机地址（\(url)）：本地 Ollama 仅允许连接 127.0.0.1 / localhost / ::1。"
                return
            }
        }
        testOllamaButton.isEnabled = false
        applySecondaryButtonStyle(testOllamaButton)
        ollamaStatusLabel.textColor = .secondaryLabelColor
        ollamaStatusLabel.stringValue = "正在检测本地 Ollama 服务（\(url)）..."

        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let res = backend.fetchProviderModels(provider: "ollama", baseUrl: url)
            DispatchQueue.main.async {
                guard let self else { return }
                self.testOllamaButton.isEnabled = true
                self.applySecondaryButtonStyle(self.testOllamaButton)
                if res.fetchedLive {
                    self.ollamaStatusLabel.textColor = .systemGreen
                    self.ollamaStatusLabel.stringValue = res.message
                    self.ollamaModelPicker.setOptions(res.models, status: res.message)
                } else {
                    self.ollamaStatusLabel.textColor = .systemOrange
                    self.ollamaStatusLabel.stringValue = res.message
                }
            }
        }
    }

    @objc private func handleSaveAllConfig() {
        let draft = collectConfigFromUI()
        saveAllButton.isEnabled = false
        feedbackLabel.textColor = .secondaryLabelColor
        feedbackLabel.stringValue = "正在保存模型与预算配置..."

        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.saveModelConfig(draft)
            DispatchQueue.main.async {
                guard let self else { return }
                self.saveAllButton.isEnabled = true
                if resp.ok {
                    self.modelConfig = resp.config
                    self.usageStats = resp.usage
                    self.renderState()
                    self.onModelConfigChanged?(resp.config)
                    self.onMonthlySpendUpdated?(resp.usage.monthlyCostCny)
                    self.feedbackLabel.textColor = .systemGreen
                    self.feedbackLabel.stringValue = "已保存模型与预算配置（当前生效模式：\(resp.config.mode)）。"
                } else {
                    self.feedbackLabel.textColor = .systemRed
                    self.feedbackLabel.stringValue = "保存失败：\(resp.error ?? "未知错误")"
                }
            }
        }
    }

    @objc private func handleSimulateOverBudget() {
        let draft = collectConfigFromUI()
        let overCost = max(draft.budget.perCallLimitCny + 0.10, 0.20)
        simulateOverBudgetButton.isEnabled = false
        applySecondaryButtonStyle(simulateOverBudgetButton)
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            // 先保存当前配置再校验超预算
            _ = backend.saveModelConfig(draft)
            let check = backend.checkBudget(estimatedTokens: 2000, overrideCostCny: overCost, recordOnAllow: false)
            DispatchQueue.main.async {
                guard let self else { return }
                self.simulateOverBudgetButton.isEnabled = true
                self.applySecondaryButtonStyle(self.simulateOverBudgetButton)
                self.usageStats = check.usage
                self.renderState()
                if check.intercepted && check.fallbackToOffline {
                    self.feedbackLabel.textColor = .systemOrange
                    self.feedbackLabel.stringValue = "拦截校验通过：\(check.message)"
                } else {
                    self.feedbackLabel.textColor = .systemBlue
                    self.feedbackLabel.stringValue = "当前模式（\(check.effectiveMode)）：\(check.message)"
                }
            }
        }
    }

    @objc private func handleResetUsage() {
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.resetUsage()
            DispatchQueue.main.async {
                guard let self else { return }
                if resp.ok {
                    self.usageStats = resp.usage
                    self.renderState()
                    self.feedbackLabel.textColor = .systemGreen
                    self.feedbackLabel.stringValue = "已重置本地/云端调用与预算统计。"
                }
            }
        }
    }

    // MARK: - 布局辅助

    private func makeCardBox(fillColor: NSColor = PDMDesign.surface) -> NSBox {
        let box = NSBox()
        box.boxType = .custom
        box.cornerRadius = PDMDesign.cardRadius
        box.borderWidth = 0.5
        box.borderColor = PDMDesign.line.withAlphaComponent(0.55)
        box.fillColor = fillColor
        box.contentViewMargins = NSSize(width: 16, height: 14)
        return box
    }

    private func stylePillButton(_ button: NSButton, emphasis: Bool = false) {
        button.bezelStyle = .rounded
        button.controlSize = .small
        button.font = NSFont.systemFont(ofSize: 11.5, weight: .medium)
        button.bezelColor = emphasis ? PDMDesign.accentTint : PDMDesign.mutedFill
        button.contentTintColor = emphasis ? NSColor.labelColor : NSColor.labelColor
        if !emphasis { applySecondaryButtonStyle(button) }
    }

    private func makeSectionStack(title: String, subtitle: String) -> NSStackView {
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 10

        let header = NSStackView()
        header.orientation = .horizontal
        header.alignment = .firstBaseline
        header.spacing = 8

        let t = NSTextField(labelWithString: title)
        t.font = NSFont.systemFont(ofSize: 13.5, weight: .semibold)
        let s = NSTextField(labelWithString: subtitle)
        s.font = NSFont.systemFont(ofSize: 11)
        s.textColor = .secondaryLabelColor
        s.lineBreakMode = .byTruncatingTail
        s.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        header.addArrangedSubview(t)
        header.addArrangedSubview(s)
        stack.addArrangedSubview(header)
        return stack
    }

    private func makeRowLabel(_ text: String) -> NSTextField {
        let lbl = NSTextField(labelWithString: text)
        lbl.font = NSFont.systemFont(ofSize: 12)
        lbl.alignment = .right
        lbl.widthAnchor.constraint(equalToConstant: 112).isActive = true
        return lbl
    }

    private func makeLabeledRow(label: String, control: NSView) -> NSStackView {
        let row = NSStackView()
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 8
        control.setContentHuggingPriority(.defaultLow, for: .horizontal)
        control.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        row.addArrangedSubview(makeRowLabel(label))
        row.addArrangedSubview(control)
        row.widthAnchor.constraint(greaterThanOrEqualToConstant: 520).isActive = true
        return row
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
}

private final class FlippedSettingsContainerView: NSView {
    override var isFlipped: Bool { true }
}


extension ModelBudgetSettingsView {
    func applyStudioStyle(_ style: StudioStyle) {
        let accent = PDMDesign.accentTint
        for button in [testOllamaButton, fetchCloudModelsButton, saveKeyButton, testCloudButton, clearKeyButton, simulateOverBudgetButton, resetUsageButton] {
            button.bezelColor = PDMDesign.mutedFill
            button.contentTintColor = .labelColor
            applySecondaryButtonStyle(button)
        }
        saveAllButton.bezelColor = accent
        saveAllButton.contentTintColor = NSColor.labelColor
    }
}
