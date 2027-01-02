import AppKit
import Foundation

/// M2 授权导入与隐私设置面板（纯原生 AppKit）：
/// - 来源开关：Codex、Antigravity（反重力）独立开关；DSH / Claude Code 灰显占位“即将支持”
/// - 授权目录选择：原生 NSOpenPanel 手动选择（默认空，绝不自动扫描全盘或默认读取隐私路径）
/// - 排除目录管理：支持添加/移除排除目录
/// - 操作按钮：立即增量导入（展示新增/跳过/排除统计）与清除已导入记录（带二次确认弹窗，支持按来源或全部清除）
public final class ImportSettingsView: NSView {
    private var bridgeConfig: BridgeConfig
    private var settings = ImportSettingsConfig()
    private var recordCounts: [String: Int] = [:]
    private let configSerialQueue = DispatchQueue(label: "com.titan.pdm.import-config.serial", qos: .userInitiated)
    private var configRequestSeq: Int = 0
    private var pendingSaveCount: Int = 0
    private var themeObserver: NSObjectProtocol?

    // 来源开关控件
    private let codexSwitch = NSSwitch()
    private let antigravitySwitch = NSSwitch()
    private let wechatSwitch = NSSwitch()
    private let documentsSwitch = NSSwitch()
    private let dshSwitch = NSSwitch()
    private let claudeSwitch = NSSwitch()
    private let otherAIPopup = NSPopUpButton()
    private let otherAISwitch = NSSwitch()
    private let otherAIEnabledSummaryLabel = NSTextField(labelWithString: "")
    private let otherAIAdapters: [(key: String, label: String)] = [
        ("kimi", "Kimi（导出 JSON/MD）"),
        ("qwen", "通义千问 Qwen（导出 JSON/MD）"),
        ("chatgpt", "ChatGPT（conversations.json / MD）"),
        ("deepseek_export", "DeepSeek 网页/App 导出"),
        ("doubao", "豆包（导出 JSON/MD）"),
        ("cursor", "Cursor / Windsurf 对话导出"),
        ("other_ai", "通用 AI 对话导出（JSON/JSONL/MD）")
    ]
    private let timezonePopup = NSPopUpButton()
    private var timezoneValues: [String] = []

    // 目录列表容器
    private let authorizedDirsStack = NSStackView()
    private let excludedDirsStack = NSStackView()

    // 操作与状态反馈控件
    private let previewImportButton = NSButton(title: "导入前预览", target: nil, action: nil)
    private let importButton = NSButton(title: "立即增量导入", target: nil, action: nil)
    private let clearScopePopup = NSPopUpButton()
    private var clearScopeItems: [(title: String, value: String)] = []
    private let clearButton = NSButton(title: "清除已导入记录...", target: nil, action: nil)
    private let statsSummaryLabel = NSTextField(wrappingLabelWithString: "")
    private let recordCountLabel = NSTextField(labelWithString: "")

    public var onDataMutated: (() -> Void)?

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

    private func refreshSecondaryButtons(in root: NSView) {
        for subview in root.subviews {
            if let button = subview as? NSButton, button.bezelStyle == .rounded, button !== importButton {
                applySecondaryButtonStyle(button)
            }
            refreshSecondaryButtons(in: subview)
        }
    }

    private func applyThemeAndAppearance() {
        window?.appearance = StudioStyle.shared.appearance
        setLayerBackgroundColor(self, color: PDMDesign.canvas)
        refreshSecondaryButtons(in: self)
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
        // 如果当前仍有未落盘的开关保存请求，跳过并发拉取，防止旧配置把刚拨开的开关覆盖回关
        guard pendingSaveCount == 0 else { return }
        configRequestSeq += 1
        let reqSeq = configRequestSeq
        let backend = PythonBridgeBackend(config: bridgeConfig)
        configSerialQueue.async { [weak self] in
            let response = backend.listConfig()
            DispatchQueue.main.async {
                guard let self, reqSeq == self.configRequestSeq, self.pendingSaveCount == 0 else { return }
                if response.ok {
                    self.settings = response.config
                    self.recordCounts = response.recordCounts
                    self.renderState()
                } else {
                    self.statsSummaryLabel.stringValue = "加载配置失败：\(response.error ?? "未知错误")"
                    self.statsSummaryLabel.textColor = .systemRed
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

        let container = NSView()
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

        // 隐私承诺提示条
        let privacyBanner = makeCardBox(fillColor: NSColor.systemBlue.withAlphaComponent(0.08))
        let privacyLabel = NSTextField(
            wrappingLabelWithString: "隐私与授权边界：关闭来源开关仅暂停增量导入；移除授权目录即撤权（立即停止原文读取与检索共享，保留隐藏的脱敏索引以便重新授权，独立文件历史不受影响）；如需彻底删除本地索引请使用下方「清除已导入记录」，所有操作绝不修改或删除硬盘原文件。"
        )
        privacyLabel.font = NSFont.systemFont(ofSize: 12)
        privacyLabel.textColor = .labelColor
        embedSingleView(privacyLabel, in: privacyBanner)
        stack.addArrangedSubview(privacyBanner)
        privacyBanner.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 1. 来源开关卡片
        let sourcesCard = makeCardBox()
        let sourcesStack = makeSectionStack(title: "1. 数据来源开关与时区", subtitle: "普通文档与微信聊天独立归类；关闭仅暂停增量导入")

        codexSwitch.target = self
        codexSwitch.action = #selector(handleSourceToggleChanged)

        antigravitySwitch.target = self
        antigravitySwitch.action = #selector(handleSourceToggleChanged)

        wechatSwitch.target = self
        wechatSwitch.action = #selector(handleSourceToggleChanged)

        documentsSwitch.target = self
        documentsSwitch.action = #selector(handleSourceToggleChanged)

        dshSwitch.target = self
        dshSwitch.action = #selector(handleSourceToggleChanged)

        claudeSwitch.target = self
        claudeSwitch.action = #selector(handleSourceToggleChanged)

        otherAIPopup.removeAllItems()
        for item in otherAIAdapters {
            otherAIPopup.addItem(withTitle: item.label)
        }
        otherAIPopup.controlSize = .small
        otherAIPopup.target = self
        otherAIPopup.action = #selector(handleOtherAISelectionChanged)

        otherAISwitch.target = self
        otherAISwitch.action = #selector(handleOtherAIToggleChanged)

        sourcesStack.addArrangedSubview(makeSourceRow(name: "Codex", badge: "已支持 · 只读增量", control: codexSwitch, enabled: true))
        sourcesStack.addArrangedSubview(makeSourceRow(name: "Antigravity（反重力）", badge: "已支持 · 只读增量", control: antigravitySwitch, enabled: true))
        sourcesStack.addArrangedSubview(makeSourceRow(name: "DSH", badge: "已支持 · 官方/社区/旧版 CLI 只读增量（绝不干扰锁文件）", control: dshSwitch, enabled: true))
        sourcesStack.addArrangedSubview(makeSourceRow(name: "Claude Code", badge: "已支持 · ~/.claude/projects 只读增量", control: claudeSwitch, enabled: true))
        sourcesStack.addArrangedSubview(makeSourceRow(name: "微信导出记录（只读）", badge: "已支持 · 微信聊天导出（txt/csv/json 等，默认脱敏）", control: wechatSwitch, enabled: true))
        sourcesStack.addArrangedSubview(makeSourceRow(name: "普通文档（documents）", badge: "已支持 · pdf/docx/xlsx/pptx/md/txt/csv 独立来源", control: documentsSwitch, enabled: true))

        // 更多 AI 适配下拉行（Kimi / 通义千问 / ChatGPT / DeepSeek / 豆包 / Cursor 等）
        let otherAIRow = NSStackView()
        otherAIRow.orientation = .horizontal
        otherAIRow.alignment = .centerY
        otherAIRow.spacing = 8
        let otherAILabel = NSTextField(labelWithString: "更多 AI 适配：")
        otherAILabel.font = NSFont.systemFont(ofSize: 13, weight: .medium)
        otherAILabel.textColor = .labelColor
        otherAIEnabledSummaryLabel.font = NSFont.systemFont(ofSize: 11)
        otherAIEnabledSummaryLabel.textColor = .secondaryLabelColor
        otherAIEnabledSummaryLabel.lineBreakMode = .byTruncatingTail
        let otherSpacer = NSView()
        otherSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        otherAIRow.addArrangedSubview(otherAILabel)
        otherAIRow.addArrangedSubview(otherAIPopup)
        otherAIRow.addArrangedSubview(otherAIEnabledSummaryLabel)
        otherAIRow.addArrangedSubview(otherSpacer)
        otherAIRow.addArrangedSubview(otherAISwitch)
        sourcesStack.addArrangedSubview(otherAIRow)
        otherAIRow.widthAnchor.constraint(equalTo: sourcesStack.widthAnchor).isActive = true

        let tzRow = NSStackView()
        tzRow.orientation = .horizontal
        tzRow.alignment = .centerY
        tzRow.spacing = 8
        let tzLabel = NSTextField(labelWithString: "无时区记录默认时区：")
        tzLabel.font = NSFont.systemFont(ofSize: 12)
        tzLabel.textColor = .secondaryLabelColor

        let localTz = TimeZone.current.identifier
        let tzCandidates = [localTz, "Asia/Shanghai", "UTC", "Asia/Tokyo", "America/New_York", "America/Los_Angeles", "Europe/London"]
        var uniqueTz: [String] = []
        for tz in tzCandidates where !uniqueTz.contains(tz) {
            uniqueTz.append(tz)
        }
        timezoneValues = uniqueTz
        timezonePopup.removeAllItems()
        for (idx, tz) in timezoneValues.enumerated() {
            let label = idx == 0 ? "\(tz)（本机默认）" : tz
            timezonePopup.addItem(withTitle: label)
        }
        timezonePopup.controlSize = .small
        timezonePopup.target = self
        timezonePopup.action = #selector(handleTimezoneChanged)

        tzRow.addArrangedSubview(tzLabel)
        tzRow.addArrangedSubview(timezonePopup)
        sourcesStack.addArrangedSubview(tzRow)

        embedSingleView(sourcesStack, in: sourcesCard)
        stack.addArrangedSubview(sourcesCard)
        sourcesCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 2. 授权目录选择卡片
        let authCard = makeCardBox()
        let authStack = makeSectionStack(title: "2. 授权导入目录（默认为空）", subtitle: "通过 macOS 原生文件面板手动选择授权目录")

        authorizedDirsStack.orientation = .vertical
        authorizedDirsStack.alignment = .leading
        authorizedDirsStack.spacing = 6

        let addAuthButton = NSButton(title: "+ 添加授权目录...", target: self, action: #selector(handleAddAuthorizedDir))
        stylePillButton(addAuthButton)

        let detectStandardButton = NSButton(
            title: "检测并添加本机 AI 工具目录",
            target: self,
            action: #selector(handleDetectStandardToolDirs)
        )
        stylePillButton(detectStandardButton)

        let authBtnRow = NSStackView()
        authBtnRow.orientation = .horizontal
        authBtnRow.alignment = .centerY
        authBtnRow.spacing = 8
        authBtnRow.addArrangedSubview(addAuthButton)
        authBtnRow.addArrangedSubview(detectStandardButton)

        authStack.addArrangedSubview(authorizedDirsStack)
        authorizedDirsStack.widthAnchor.constraint(equalTo: authStack.widthAnchor).isActive = true
        authStack.addArrangedSubview(authBtnRow)

        embedSingleView(authStack, in: authCard)
        stack.addArrangedSubview(authCard)
        authCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 3. 排除目录管理卡片
        let excludeCard = makeCardBox()
        let excludeStack = makeSectionStack(title: "3. 排除目录管理", subtitle: "排除目录及其子目录内的所有文件在导入时将被严格跳过")

        excludedDirsStack.orientation = .vertical
        excludedDirsStack.alignment = .leading
        excludedDirsStack.spacing = 6

        let addExcludeButton = NSButton(title: "+ 添加排除目录...", target: self, action: #selector(handleAddExcludedDir))
        stylePillButton(addExcludeButton)

        excludeStack.addArrangedSubview(excludedDirsStack)
        excludedDirsStack.widthAnchor.constraint(equalTo: excludeStack.widthAnchor).isActive = true
        excludeStack.addArrangedSubview(addExcludeButton)

        embedSingleView(excludeStack, in: excludeCard)
        stack.addArrangedSubview(excludeCard)
        excludeCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 4. 操作与统计卡片
        let actionCard = makeCardBox()
        let actionStack = makeSectionStack(title: "4. 增量导入与记录清理", subtitle: "所有操作仅作用于本地索引库，绝不修改或删除您的原始文件")

        let buttonRow = NSStackView()
        buttonRow.orientation = .horizontal
        buttonRow.alignment = .centerY
        buttonRow.spacing = 10

        stylePillButton(previewImportButton)
        previewImportButton.target = self
        previewImportButton.action = #selector(handlePreviewImportClicked)

        stylePillButton(importButton, emphasis: true)
        importButton.contentTintColor = PDMDesign.accentTint
        importButton.target = self
        importButton.action = #selector(handlePreviewImportClicked)

        let clearLabel = NSTextField(labelWithString: "清除范围：")
        clearLabel.font = NSFont.systemFont(ofSize: 12)
        clearLabel.textColor = .secondaryLabelColor

        rebuildClearScopePopup()
        clearScopePopup.controlSize = .regular

        stylePillButton(clearButton)
        clearButton.contentTintColor = .systemRed
        clearButton.target = self
        clearButton.action = #selector(handleClearRecordsClicked)

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        buttonRow.addArrangedSubview(previewImportButton)
        buttonRow.addArrangedSubview(importButton)
        buttonRow.addArrangedSubview(spacer)
        buttonRow.addArrangedSubview(clearLabel)
        buttonRow.addArrangedSubview(clearScopePopup)
        buttonRow.addArrangedSubview(clearButton)

        recordCountLabel.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        recordCountLabel.textColor = .secondaryLabelColor

        statsSummaryLabel.font = NSFont.systemFont(ofSize: 12)
        statsSummaryLabel.textColor = .labelColor
        statsSummaryLabel.stringValue = "就绪：点击「立即增量导入」查看新增、跳过与排除统计。"

        actionStack.addArrangedSubview(buttonRow)
        buttonRow.widthAnchor.constraint(equalTo: actionStack.widthAnchor).isActive = true
        actionStack.addArrangedSubview(recordCountLabel)
        actionStack.addArrangedSubview(statsSummaryLabel)
        statsSummaryLabel.widthAnchor.constraint(equalTo: actionStack.widthAnchor).isActive = true

        embedSingleView(actionStack, in: actionCard)
        stack.addArrangedSubview(actionCard)
        actionCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
    }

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

        let headerRow = NSStackView()
        headerRow.orientation = .horizontal
        headerRow.alignment = .firstBaseline
        headerRow.spacing = 8

        let titleLbl = NSTextField(labelWithString: title)
        titleLbl.font = NSFont.systemFont(ofSize: 13.5, weight: .semibold)
        let subLbl = NSTextField(labelWithString: subtitle)
        subLbl.font = NSFont.systemFont(ofSize: 11)
        subLbl.textColor = .secondaryLabelColor

        headerRow.addArrangedSubview(titleLbl)
        headerRow.addArrangedSubview(subLbl)
        stack.addArrangedSubview(headerRow)
        return stack
    }

    private func embedSingleView(_ child: NSView, in box: NSBox) {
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

    private func makeSourceRow(name: String, badge: String, control: NSSwitch, enabled: Bool) -> NSStackView {
        let row = NSStackView()
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 10

        let nameLbl = NSTextField(labelWithString: name)
        nameLbl.font = NSFont.systemFont(ofSize: 13, weight: enabled ? .medium : .regular)
        nameLbl.textColor = enabled ? .labelColor : .tertiaryLabelColor

        let badgeLbl = NSTextField(labelWithString: badge)
        badgeLbl.font = NSFont.systemFont(ofSize: 11)
        badgeLbl.textColor = enabled ? .systemGreen : .tertiaryLabelColor

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        row.addArrangedSubview(nameLbl)
        row.addArrangedSubview(badgeLbl)
        row.addArrangedSubview(spacer)
        row.addArrangedSubview(control)
        return row
    }

    private func rebuildClearScopePopup() {
        let prevIdx = clearScopePopup.indexOfSelectedItem
        clearScopeItems = [
            ("全部来源", "all"),
            ("Codex", "Codex"),
            ("Antigravity（反重力）", "Antigravity"),
            ("DSH", "dsh"),
            ("Claude Code", "claude_code"),
            ("微信导出", "wechat"),
            ("普通文档 (documents)", "documents"),
            ("Kimi", "kimi"),
            ("通义千问 (Qwen)", "qwen"),
            ("ChatGPT 导出", "chatgpt"),
            ("DeepSeek 导出", "deepseek_export"),
            ("豆包", "doubao"),
            ("Cursor / Windsurf", "cursor"),
            ("通用 AI 导出", "other_ai")
        ]
        clearScopePopup.removeAllItems()
        for item in clearScopeItems {
            clearScopePopup.addItem(withTitle: item.title)
        }
        if prevIdx >= 0 && prevIdx < clearScopeItems.count {
            clearScopePopup.selectItem(at: prevIdx)
        } else {
            clearScopePopup.selectItem(at: 0)
        }
    }

    // MARK: - 状态渲染

    private func renderState() {
        codexSwitch.state = (settings.sources["codex"]?.enabled ?? false) ? .on : .off
        antigravitySwitch.state = (settings.sources["antigravity"]?.enabled ?? false) ? .on : .off
        dshSwitch.state = (settings.sources["dsh"]?.enabled ?? false) ? .on : .off
        dshSwitch.isEnabled = true
        claudeSwitch.state = (settings.sources["claude_code"]?.enabled ?? false) ? .on : .off
        claudeSwitch.isEnabled = true
        wechatSwitch.state = (settings.sources["wechat"]?.enabled ?? false) ? .on : .off
        documentsSwitch.state = (settings.sources["documents"]?.enabled ?? false) ? .on : .off
        syncOtherAIControls()

        let savedTz = settings.timezoneName.trimmingCharacters(in: .whitespacesAndNewlines)
        if !savedTz.isEmpty {
            if let idx = timezoneValues.firstIndex(of: savedTz) {
                timezonePopup.selectItem(at: idx)
            } else {
                timezoneValues.append(savedTz)
                timezonePopup.addItem(withTitle: savedTz)
                timezonePopup.selectItem(at: timezoneValues.count - 1)
            }
        } else if !timezoneValues.isEmpty {
            timezonePopup.selectItem(at: 0)
        }

        renderDirectoryList(
            dirs: settings.authorizedDirs,
            into: authorizedDirsStack,
            emptyText: "尚未授权任何目录（默认为空，请手动点击下方按钮授权）",
            removeAction: #selector(handleRemoveAuthorizedDir(_:))
        )

        renderDirectoryList(
            dirs: settings.excludedDirs,
            into: excludedDirsStack,
            emptyText: "暂无排除目录",
            removeAction: #selector(handleRemoveExcludedDir(_:))
        )

        let total = recordCounts["total"] ?? 0
        let codexCnt = recordCounts["Codex"] ?? recordCounts["codex"] ?? 0
        let agyCnt = recordCounts["Antigravity"] ?? recordCounts["antigravity"] ?? 0
        let dshCnt = recordCounts["dsh"] ?? recordCounts["DSH"] ?? 0
        let claudeCnt = recordCounts["claude_code"] ?? recordCounts["Claude Code"] ?? 0
        let wechatCnt = recordCounts["wechat"] ?? recordCounts["WeChat"] ?? 0
        let docsCnt = recordCounts["documents"] ?? recordCounts["Documents"] ?? 0
        recordCountLabel.stringValue = "当前本地库索引统计：共 \(total) 条（Codex: \(codexCnt) · 反重力: \(agyCnt) · DSH: \(dshCnt) · Claude: \(claudeCnt) · 微信: \(wechatCnt) · 文档: \(docsCnt)）"
    }

    private func syncOtherAIControls() {
        let idx = max(0, min(otherAIPopup.indexOfSelectedItem, otherAIAdapters.count - 1))
        let currentKey = otherAIAdapters[idx].key
        otherAISwitch.state = (settings.sources[currentKey]?.enabled ?? false) ? .on : .off
        let activeNames = otherAIAdapters
            .filter { settings.sources[$0.key]?.enabled == true }
            .map { CandidateMeta.prettySourceName($0.key) }
        if activeNames.isEmpty {
            otherAIEnabledSummaryLabel.stringValue = "可按需下拉开启（未启用）"
            otherAIEnabledSummaryLabel.textColor = .secondaryLabelColor
        } else {
            otherAIEnabledSummaryLabel.stringValue = "已启用：" + activeNames.joined(separator: "、")
            otherAIEnabledSummaryLabel.textColor = .systemGreen
        }
    }

    private func renderDirectoryList(
        dirs: [String],
        into stack: NSStackView,
        emptyText: String,
        removeAction: Selector
    ) {
        for view in stack.arrangedSubviews {
            stack.removeArrangedSubview(view)
            view.removeFromSuperview()
        }

        if dirs.isEmpty {
            let emptyLbl = NSTextField(labelWithString: emptyText)
            emptyLbl.font = NSFont.systemFont(ofSize: 12)
            emptyLbl.textColor = .secondaryLabelColor
            stack.addArrangedSubview(emptyLbl)
            return
        }

        for dirPath in dirs {
            let row = NSStackView()
            row.orientation = .horizontal
            row.alignment = .centerY
            row.spacing = 8

            let pathLbl = NSTextField(labelWithString: dirPath)
            pathLbl.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
            pathLbl.lineBreakMode = .byTruncatingMiddle
            pathLbl.setContentHuggingPriority(.defaultLow, for: .horizontal)

            let removeBtn = NSButton(title: "移除", target: self, action: removeAction)
            stylePillButton(removeBtn)
            removeBtn.controlSize = .small
            removeBtn.identifier = NSUserInterfaceItemIdentifier(dirPath)

            row.addArrangedSubview(pathLbl)
            row.addArrangedSubview(removeBtn)
            stack.addArrangedSubview(row)
            row.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        }
    }

    private func persistSettings(notice: String? = nil, notifyMutation: Bool = false) {
        configRequestSeq += 1
        let reqSeq = configRequestSeq
        pendingSaveCount += 1
        let backend = PythonBridgeBackend(config: bridgeConfig)
        let snapshot = settings
        configSerialQueue.async { [weak self] in
            let response = backend.saveConfig(snapshot)
            DispatchQueue.main.async {
                guard let self else { return }
                self.pendingSaveCount = max(0, self.pendingSaveCount - 1)
                guard reqSeq == self.configRequestSeq else { return }
                if response.ok {
                    self.settings = response.config
                    self.recordCounts = response.recordCounts
                    self.renderState()
                    if let notice {
                        self.statsSummaryLabel.textColor = .labelColor
                        self.statsSummaryLabel.stringValue = notice
                    }
                    if notifyMutation {
                        self.onDataMutated?()
                    }
                } else {
                    self.statsSummaryLabel.textColor = .systemRed
                    self.statsSummaryLabel.stringValue = "保存配置失败：\(response.error ?? "未知错误")"
                }
            }
        }
    }

    // MARK: - 交互事件

    @objc private func handleSourceToggleChanged() {
        var codex = settings.sources["codex"] ?? SourceToggleSpec(enabled: false, supported: true, label: "Codex")
        codex.enabled = (codexSwitch.state == .on)
        settings.sources["codex"] = codex

        var agy = settings.sources["antigravity"] ?? SourceToggleSpec(enabled: false, supported: true, label: "Antigravity（反重力）")
        agy.enabled = (antigravitySwitch.state == .on)
        settings.sources["antigravity"] = agy

        var wechat = settings.sources["wechat"] ?? SourceToggleSpec(enabled: false, supported: true, label: "微信导出记录（只读）")
        wechat.enabled = (wechatSwitch.state == .on)
        settings.sources["wechat"] = wechat

        var dsh = settings.sources["dsh"] ?? SourceToggleSpec(enabled: false, supported: true, label: "DSH（DeepSeek Harness）")
        dsh.enabled = (dshSwitch.state == .on)
        settings.sources["dsh"] = dsh

        var claude = settings.sources["claude_code"] ?? SourceToggleSpec(enabled: false, supported: true, label: "Claude Code")
        claude.enabled = (claudeSwitch.state == .on)
        settings.sources["claude_code"] = claude

        var docs = settings.sources["documents"] ?? SourceToggleSpec(enabled: false, supported: true, label: "普通文档（只读）")
        docs.enabled = (documentsSwitch.state == .on)
        settings.sources["documents"] = docs

        persistSettings(notice: "已保存来源开关设置（关闭仅暂停增量导入，不删除已有索引）。")
    }

    @objc private func handleOtherAISelectionChanged() {
        syncOtherAIControls()
    }

    @objc private func handleOtherAIToggleChanged() {
        let idx = max(0, min(otherAIPopup.indexOfSelectedItem, otherAIAdapters.count - 1))
        let adapter = otherAIAdapters[idx]
        var spec = settings.sources[adapter.key] ?? SourceToggleSpec(enabled: false, supported: true, label: adapter.label)
        spec.enabled = (otherAISwitch.state == .on)
        settings.sources[adapter.key] = spec
        syncOtherAIControls()
        let stateText = spec.enabled ? "已开启" : "已暂停"
        persistSettings(notice: "\(stateText)「\(CandidateMeta.prettySourceName(adapter.key))」只读适配（将从授权目录解析对应导出文件）。")
    }

    @objc private func handleTimezoneChanged() {
        let idx = timezonePopup.indexOfSelectedItem
        guard idx >= 0 && idx < timezoneValues.count else { return }
        settings.timezoneName = timezoneValues[idx]
        persistSettings(notice: "已将无时区记录的默认时区更新为 \(settings.timezoneName)。")
    }

    @objc private func handleAddAuthorizedDir() {
        let panel = NSOpenPanel()
        panel.title = "选择授权导入目录"
        panel.prompt = "授权此目录"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        panel.canCreateDirectories = false

        guard panel.runModal() == .OK else { return }
        var added = 0
        for url in panel.urls {
            let path = url.path
            if !settings.authorizedDirs.contains(path) {
                settings.authorizedDirs.append(path)
                added += 1
            }
        }
        if added > 0 {
            persistSettings(notice: "已添加 \(added) 个授权导入目录。")
        }
    }

    /// 仅检测标准位置是否存在目录（绝不读取任何文件内容，也绝不自动导入或自动写入授权列表）
    public static func detectStandardToolDirectories(homeDirectory: String = NSHomeDirectory()) -> [(label: String, path: String)] {
        let base = URL(fileURLWithPath: homeDirectory, isDirectory: true)
        let candidates: [(label: String, relativePath: String)] = [
            ("Codex 会话目录 (~/.codex/sessions)", ".codex/sessions"),
            ("Codex 根目录 (~/.codex)", ".codex"),
            ("Antigravity 反重力目录 (~/.gemini/antigravity)", ".gemini/antigravity"),
            ("Antigravity 应用支持目录 (~/Library/Application Support/Antigravity)", "Library/Application Support/Antigravity"),
            ("DSH 会话目录 (~/.dsh/sessions · 只读不碰锁)", ".dsh/sessions"),
            ("Claude Code 会话目录 (~/.claude/projects)", ".claude/projects")
        ]

        let fm = FileManager.default
        var found: [(label: String, path: String)] = []
        var seenPaths = Set<String>()
        for item in candidates {
            let fullPath = base.appendingPathComponent(item.relativePath, isDirectory: true).path
            var isDir: ObjCBool = false
            if fm.fileExists(atPath: fullPath, isDirectory: &isDir), isDir.boolValue, !seenPaths.contains(fullPath) {
                seenPaths.insert(fullPath)
                found.append((label: item.label, path: fullPath))
            }
        }
        return found
    }

    @objc private func handleDetectStandardToolDirs() {
        let detected = Self.detectStandardToolDirectories()
        let alert = NSAlert()

        if detected.isEmpty {
            alert.messageText = "未检测到标准 Codex / 反重力目录"
            alert.informativeText = "已仅检查标准目录路径（~/.codex/sessions、~/.codex、~/.gemini/antigravity 等），未发现已存在的目录。\n\n您可以点击「+ 添加授权目录...」手动选择您导出的文件夹。"
            alert.alertStyle = .informational
            alert.addButton(withTitle: "知道了")
            alert.runModal()
            return
        }

        alert.messageText = "检测到本机标准工具目录（需您确认授权）"
        alert.informativeText = "系统仅检查了以下标准路径是否存在，尚未读取任何文件也不会自动导入。请勾选要加入「授权导入目录」的路径："
        alert.alertStyle = .informational
        alert.addButton(withTitle: "添加到授权列表")
        alert.addButton(withTitle: "取消")

        let accessoryStack = NSStackView()
        accessoryStack.orientation = .vertical
        accessoryStack.alignment = .leading
        accessoryStack.spacing = 6
        accessoryStack.frame = NSRect(x: 0, y: 0, width: 440, height: max(30, detected.count * 24 + 8))

        var checkboxes: [(path: String, button: NSButton)] = []
        for item in detected {
            let alreadyAdded = settings.authorizedDirs.contains(item.path)
            let title = alreadyAdded ? "\(item.label)（已在授权列表）" : item.label
            let cb = NSButton(checkboxWithTitle: title, target: nil, action: nil)
            cb.state = alreadyAdded ? .off : .on
            cb.isEnabled = !alreadyAdded
            accessoryStack.addArrangedSubview(cb)
            checkboxes.append((path: item.path, button: cb))
        }
        alert.accessoryView = accessoryStack

        guard alert.runModal() == .alertFirstButtonReturn else { return }

        var added = 0
        for entry in checkboxes where entry.button.isEnabled && entry.button.state == .on {
            if !settings.authorizedDirs.contains(entry.path) {
                settings.authorizedDirs.append(entry.path)
                added += 1
            }
        }
        if added > 0 {
            persistSettings(notice: "已由您确认添加 \(added) 个标准工具目录到授权列表（请按需开启对应来源开关并点击「立即增量导入」）。")
        } else {
            statsSummaryLabel.textColor = .secondaryLabelColor
            statsSummaryLabel.stringValue = "未新增授权目录（所选目录已在授权列表中或未勾选）。"
        }
    }

    @objc private func handleRemoveAuthorizedDir(_ sender: NSButton) {
        guard let target = sender.identifier?.rawValue else { return }
        let alert = NSAlert()
        alert.messageText = "撤销此目录的读取授权？"
        alert.informativeText = """
        目录：\(target)

        撤权后将立即停止原文读取与检索/MCP 共享，并保留隐藏的脱敏索引（重新授权该目录即可恢复；独立文件历史不受影响）。如需彻底删除索引，请使用下方「清除已导入记录」。
        """
        alert.alertStyle = .informational
        alert.addButton(withTitle: "取消")
        alert.addButton(withTitle: "确认撤权")
        guard let window else { return }
        alert.beginSheetModal(for: window) { [weak self] response in
            guard let self, response == .alertSecondButtonReturn,
                  self.settings.authorizedDirs.contains(target) else { return }
            self.settings.authorizedDirs.removeAll { $0 == target }
            self.persistSettings(notice: "已撤销目录授权并隐藏相关检索结果（保留脱敏索引）：\(target)", notifyMutation: true)
        }
    }

    @objc private func handleAddExcludedDir() {
        let panel = NSOpenPanel()
        panel.title = "选择排除目录"
        panel.prompt = "添加到排除列表"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        panel.canCreateDirectories = false

        guard panel.runModal() == .OK else { return }
        var added = 0
        for url in panel.urls {
            let path = url.path
            if !settings.excludedDirs.contains(path) {
                settings.excludedDirs.append(path)
                added += 1
            }
        }
        if added > 0 {
            persistSettings(notice: "已添加 \(added) 个排除目录。")
        }
    }

    @objc private func handleRemoveExcludedDir(_ sender: NSButton) {
        guard let target = sender.identifier?.rawValue else { return }
        settings.excludedDirs.removeAll { $0 == target }
        persistSettings(notice: "已移除排除目录：\(target)")
    }

    @objc private func handlePreviewImportClicked() {
        importButton.isEnabled = false
        previewImportButton.isEnabled = false
        applySecondaryButtonStyle(previewImportButton)
        statsSummaryLabel.textColor = .secondaryLabelColor
        statsSummaryLabel.stringValue = "正在预扫描授权目录并预览待导入来源与文件分类..."

        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let preview = backend.previewImport()
            DispatchQueue.main.async {
                guard let self else { return }
                self.importButton.isEnabled = true
                self.previewImportButton.isEnabled = true
                self.applySecondaryButtonStyle(self.previewImportButton)
                if preview.ok {
                    self.statsSummaryLabel.textColor = .systemBlue
                    self.statsSummaryLabel.stringValue = "预览完成，请核对文件和来源后再导入。"
                    let alert = NSAlert()
                    alert.messageText = "导入前预览结果"
                    let scroll = NSScrollView(frame: NSRect(x: 0, y: 0, width: 480, height: 260))
                    scroll.hasVerticalScroller = true
                    scroll.borderType = .bezelBorder
                    let list = NSTextView(frame: scroll.contentView.bounds)
                    list.isEditable = false
                    list.isSelectable = true
                    list.isVerticallyResizable = true
                    list.maxSize = NSSize(width: 480, height: CGFloat.greatestFiniteMagnitude)
                    list.autoresizingMask = [.width]
                    list.textContainer?.widthTracksTextView = true
                    list.string = preview.message
                    scroll.documentView = list
                    alert.accessoryView = scroll
                    alert.alertStyle = .informational
                    alert.addButton(withTitle: "知道了")
                    alert.addButton(withTitle: "立即增量导入")
                    guard let window = self.window else { return }
                    alert.beginSheetModal(for: window) { [weak self] response in
                        if response == .alertSecondButtonReturn { self?.handleImportNow() }
                    }
                } else {
                    self.statsSummaryLabel.textColor = .systemRed
                    self.statsSummaryLabel.stringValue = "导入预览失败：\(preview.message)"
                }
            }
        }
    }

    @objc private func handleImportNow() {
        importButton.isEnabled = false
        statsSummaryLabel.textColor = .secondaryLabelColor
        statsSummaryLabel.stringValue = "正在只读扫描授权目录并执行增量导入..."

        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let result = backend.importSources()
            let updatedConfig = backend.listConfig()
            DispatchQueue.main.async {
                guard let self else { return }
                self.importButton.isEnabled = true
                if updatedConfig.ok {
                    self.settings = updatedConfig.config
                    self.recordCounts = updatedConfig.recordCounts
                    self.renderState()
                }

                if result.ok {
                    if result.scannedFiles == 0 {
                        self.statsSummaryLabel.textColor = .systemOrange
                        if !result.message.isEmpty {
                            self.statsSummaryLabel.stringValue = result.message
                        } else {
                            self.statsSummaryLabel.stringValue = "扫描 0 个文件：所选授权目录中未发现匹配已开启来源（Codex / Antigravity / 微信导出 / 普通文档）的文件，请检查目录或来源开关。"
                        }
                    } else {
                        self.statsSummaryLabel.textColor = .systemGreen
                        self.statsSummaryLabel.stringValue = "\(result.message)（扫描文件 \(result.scannedFiles) · 新增记录 \(result.inserted) · 跳过/重复 \(result.skipped) · 排除 \(result.excluded)）"
                    }
                    self.onDataMutated?()
                } else {
                    self.statsSummaryLabel.textColor = .systemRed
                    self.statsSummaryLabel.stringValue = "增量导入存在失败（可修正或重试）：\(result.error ?? result.message)"
                }
            }
        }
    }

    @objc private func handleClearRecordsClicked() {
        let selectedIndex = clearScopePopup.indexOfSelectedItem
        let scopeEntry: (title: String, value: String) = (selectedIndex >= 0 && selectedIndex < clearScopeItems.count)
            ? clearScopeItems[selectedIndex]
            : (title: "全部来源", value: "all")
        let scopeValue = scopeEntry.value
        let scopeTitle = scopeEntry.title

        clearButton.isEnabled = false
        applySecondaryButtonStyle(clearButton)
        statsSummaryLabel.textColor = .secondaryLabelColor
        statsSummaryLabel.stringValue = "正在统计「\(scopeTitle)」待清除记录数量..."

        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let affectedCount = backend.countRecords(source: scopeValue)
            DispatchQueue.main.async {
                guard let self else { return }
                self.clearButton.isEnabled = true
                self.applySecondaryButtonStyle(self.clearButton)

                let alert = NSAlert()
                alert.messageText = "确认彻底清除「\(scopeTitle)」的已导入索引？"
                alert.informativeText = """
                预计影响：将从本地 SQLite 索引库中删除 \(affectedCount) 条「\(scopeTitle)」记录及对应导入游标。
                • 不会影响其他来源索引；
                • 不会删除独立「文件历史」版本；
                • 绝不会修改或删除您硬盘上的任何原始文件。
                """
                alert.alertStyle = .warning
                // 破坏性操作默认取消（第一按钮为取消）
                alert.addButton(withTitle: "取消")
                alert.addButton(withTitle: "确认清除 (\(affectedCount) 条)")

                guard alert.runModal() == .alertSecondButtonReturn else {
                    self.statsSummaryLabel.textColor = .secondaryLabelColor
                    self.statsSummaryLabel.stringValue = "已取消清除操作（零变更）。"
                    return
                }

                self.clearButton.isEnabled = false
                self.applySecondaryButtonStyle(self.clearButton)
                self.statsSummaryLabel.textColor = .secondaryLabelColor
                self.statsSummaryLabel.stringValue = "正在清除「\(scopeTitle)」索引记录..."

                DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                    let res = backend.clearRecords(source: scopeValue)
                    let updatedConfig = backend.listConfig()
                    DispatchQueue.main.async {
                        guard let self else { return }
                        self.clearButton.isEnabled = true
                        self.applySecondaryButtonStyle(self.clearButton)
                        if updatedConfig.ok {
                            self.settings = updatedConfig.config
                            self.recordCounts = updatedConfig.recordCounts
                            self.renderState()
                        }
                        if res.ok {
                            self.statsSummaryLabel.textColor = .systemOrange
                            self.statsSummaryLabel.stringValue = res.message
                            self.onDataMutated?()
                        } else {
                            self.statsSummaryLabel.textColor = .systemRed
                            self.statsSummaryLabel.stringValue = "清除失败：\(res.error ?? res.message)"
                        }
                    }
                }
            }
        }
    }
}


extension ImportSettingsView {
    func applyStudioStyle(_ style: StudioStyle) {
        let accent = PDMDesign.accentTint
        for button in [previewImportButton, clearButton] {
            button.bezelColor = PDMDesign.mutedFill
            button.contentTintColor = .labelColor
            applySecondaryButtonStyle(button)
        }
        importButton.bezelColor = accent
        importButton.contentTintColor = NSColor.labelColor
    }
}
