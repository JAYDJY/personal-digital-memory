import AppKit
import Foundation

/// M3「MCP 共享」设置面板（纯原生 AppKit，无第三方依赖）：
/// - 总开关（默认关闭）
/// - 按项目勾选允许只读共享的项目白名单
/// - 展示 MCP 服务启动命令与一键复制 JSON 配置片段（供 Codex / Antigravity / Claude Code 等客户端接入）
public final class MCPSettingsView: NSView {
    private var bridgeConfig: BridgeConfig
    private var mcpConfig = MCPConfig()
    private var availableProjects: [String] = []
    private var snippets = MCPClientSnippets()
    private var themeObserver: NSObjectProtocol?

    private let enableSwitch = NSSwitch()
    private let enableStatusLabel = NSTextField(labelWithString: "")
    private let projectsStack = NSStackView()
    private var projectCheckboxes: [String: NSButton] = [:]

    private let clientSegment = NSSegmentedControl(
        labels: ["Antigravity / 通用", "Claude Code", "Codex"],
        trackingMode: .selectOne,
        target: nil,
        action: nil
    )
    private let startCommandField = NSTextField()
    private let jsonTextView = NSTextView()
    private let copyCommandButton = NSButton(title: "复制启动命令", target: nil, action: nil)
    private let copyJsonButton = NSButton(title: "一键复制 JSON 配置", target: nil, action: nil)
    private let feedbackLabel = NSTextField(wrappingLabelWithString: "")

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
            if let button = subview as? NSButton, button.bezelStyle == .rounded, button !== copyJsonButton {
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
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.getMCPConfig()
            DispatchQueue.main.async {
                guard let self else { return }
                if resp.ok {
                    self.mcpConfig = resp.config
                    self.availableProjects = resp.availableProjects
                    self.snippets = resp.snippets
                    self.renderState()
                } else {
                    self.feedbackLabel.textColor = .systemRed
                    self.feedbackLabel.stringValue = "加载 MCP 配置失败：\(resp.error ?? "未知错误")"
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

        let container = FlippedMCPContainerView()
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

        // 顶部安全提示
        let banner = makeCardBox(fillColor: NSColor.systemPurple.withAlphaComponent(0.08))
        let bannerLbl = NSTextField(
            wrappingLabelWithString: "只读与始终脱敏边界：MCP 共享默认关闭。开启后仅向客户端开放下方勾选白名单内的项目只读检索与证据追溯，返回内容始终脱敏，绝不暴露未脱敏敏感信息或未勾选项目，也绝不允许外部写入或修改本地库。"
        )
        bannerLbl.font = NSFont.systemFont(ofSize: 12)
        embed(bannerLbl, in: banner)
        stack.addArrangedSubview(banner)
        banner.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 1. 总开关卡片
        let toggleCard = makeCardBox()
        let toggleRow = NSStackView()
        toggleRow.orientation = .horizontal
        toggleRow.alignment = .centerY
        toggleRow.spacing = 10

        let titleLbl = NSTextField(labelWithString: "1. 启用只读 MCP 共享（默认关闭）")
        titleLbl.font = NSFont.systemFont(ofSize: 13, weight: .semibold)

        enableStatusLabel.font = NSFont.systemFont(ofSize: 11)
        enableStatusLabel.textColor = .secondaryLabelColor

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        enableSwitch.target = self
        enableSwitch.action = #selector(handleEnableSwitchChanged)

        toggleRow.addArrangedSubview(titleLbl)
        toggleRow.addArrangedSubview(enableStatusLabel)
        toggleRow.addArrangedSubview(spacer)
        toggleRow.addArrangedSubview(enableSwitch)

        embed(toggleRow, in: toggleCard)
        stack.addArrangedSubview(toggleCard)
        toggleCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 2. 项目白名单卡片
        let projCard = makeCardBox()
        let projStack = NSStackView()
        projStack.orientation = .vertical
        projStack.alignment = .leading
        projStack.spacing = 8

        let projHeader = NSStackView()
        projHeader.orientation = .horizontal
        projHeader.alignment = .centerY
        projHeader.spacing = 8

        let projTitle = NSTextField(labelWithString: "2. 允许只读共享的项目白名单")
        projTitle.font = NSFont.systemFont(ofSize: 13, weight: .semibold)

        let selectAllBtn = NSButton(title: "全选", target: self, action: #selector(handleSelectAllProjects))
        stylePillButton(selectAllBtn)
        selectAllBtn.controlSize = .small

        let clearAllBtn = NSButton(title: "清空", target: self, action: #selector(handleClearAllProjects))
        stylePillButton(clearAllBtn)
        clearAllBtn.controlSize = .small

        let refreshBtn = NSButton(title: "刷新项目", target: self, action: #selector(handleRefreshProjects))
        stylePillButton(refreshBtn)
        refreshBtn.controlSize = .small

        let projSpacer = NSView()
        projSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        projHeader.addArrangedSubview(projTitle)
        projHeader.addArrangedSubview(projSpacer)
        projHeader.addArrangedSubview(selectAllBtn)
        projHeader.addArrangedSubview(clearAllBtn)
        projHeader.addArrangedSubview(refreshBtn)

        projectsStack.orientation = .vertical
        projectsStack.alignment = .leading
        projectsStack.spacing = 4

        projStack.addArrangedSubview(projHeader)
        projHeader.widthAnchor.constraint(equalTo: projStack.widthAnchor).isActive = true
        projStack.addArrangedSubview(projectsStack)
        projectsStack.widthAnchor.constraint(equalTo: projStack.widthAnchor).isActive = true

        embed(projStack, in: projCard)
        stack.addArrangedSubview(projCard)
        projCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 3. 启动命令与客户端 JSON 配置片段
        let snippetCard = makeCardBox()
        let snippetStack = NSStackView()
        snippetStack.orientation = .vertical
        snippetStack.alignment = .leading
        snippetStack.spacing = 8

        let snipHeader = NSStackView()
        snipHeader.orientation = .horizontal
        snipHeader.alignment = .centerY
        snipHeader.spacing = 8

        let snipTitle = NSTextField(labelWithString: "3. 客户端接入配置（只读 MCP）")
        snipTitle.font = NSFont.systemFont(ofSize: 13, weight: .semibold)

        clientSegment.selectedSegment = 0
        clientSegment.segmentStyle = .rounded
        clientSegment.target = self
        clientSegment.action = #selector(handleClientSegmentChanged)

        let snipSpacer = NSView()
        snipSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        snipHeader.addArrangedSubview(snipTitle)
        snipHeader.addArrangedSubview(snipSpacer)
        snipHeader.addArrangedSubview(clientSegment)

        let cmdRow = NSStackView()
        cmdRow.orientation = .horizontal
        cmdRow.alignment = .centerY
        cmdRow.spacing = 8

        let cmdLbl = NSTextField(labelWithString: "启动命令：")
        cmdLbl.font = NSFont.systemFont(ofSize: 12)

        startCommandField.isEditable = false
        startCommandField.isSelectable = true
        startCommandField.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        startCommandField.lineBreakMode = .byTruncatingMiddle
        startCommandField.setContentHuggingPriority(.defaultLow, for: .horizontal)
        startCommandField.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        stylePillButton(copyCommandButton)
        copyCommandButton.controlSize = .small
        copyCommandButton.target = self
        copyCommandButton.action = #selector(handleCopyStartCommand)

        cmdRow.addArrangedSubview(cmdLbl)
        cmdRow.addArrangedSubview(startCommandField)
        cmdRow.addArrangedSubview(copyCommandButton)

        let jsonScroll = NSScrollView()
        jsonScroll.hasVerticalScroller = true
        jsonScroll.borderType = .bezelBorder
        jsonScroll.translatesAutoresizingMaskIntoConstraints = false
        jsonScroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 145).isActive = true

        jsonTextView.isEditable = false
        jsonTextView.isSelectable = true
        jsonTextView.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        jsonTextView.textContainerInset = NSSize(width: 8, height: 6)
        jsonTextView.isVerticallyResizable = true
        jsonTextView.isHorizontallyResizable = false
        jsonTextView.autoresizingMask = [.width]
        jsonScroll.documentView = jsonTextView

        let copyRow = NSStackView()
        copyRow.orientation = .horizontal
        copyRow.alignment = .centerY
        copyRow.spacing = 8

        stylePillButton(copyJsonButton, emphasis: true)
        copyJsonButton.contentTintColor = PDMDesign.accentTint
        copyJsonButton.target = self
        copyJsonButton.action = #selector(handleCopyJsonSnippet)

        feedbackLabel.font = NSFont.systemFont(ofSize: 12)
        feedbackLabel.textColor = .secondaryLabelColor
        feedbackLabel.stringValue = "勾选需要只读共享的项目后，可一键复制 JSON 配置片段粘贴到对应客户端。"

        copyRow.addArrangedSubview(copyJsonButton)
        copyRow.addArrangedSubview(feedbackLabel)

        snippetStack.addArrangedSubview(snipHeader)
        snipHeader.widthAnchor.constraint(equalTo: snippetStack.widthAnchor).isActive = true
        snippetStack.addArrangedSubview(cmdRow)
        cmdRow.widthAnchor.constraint(equalTo: snippetStack.widthAnchor).isActive = true
        snippetStack.addArrangedSubview(jsonScroll)
        jsonScroll.widthAnchor.constraint(equalTo: snippetStack.widthAnchor).isActive = true
        snippetStack.addArrangedSubview(copyRow)
        copyRow.widthAnchor.constraint(equalTo: snippetStack.widthAnchor).isActive = true

        embed(snippetStack, in: snippetCard)
        stack.addArrangedSubview(snippetCard)
        snippetCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
    }

    // MARK: - 状态渲染

    private func renderState() {
        enableSwitch.state = mcpConfig.enabled ? .on : .off
        if mcpConfig.enabled {
            enableStatusLabel.textColor = .systemGreen
            enableStatusLabel.stringValue = "已开启（只读 · 白名单 \(mcpConfig.allowedProjects.count) 个项目）"
        } else {
            enableStatusLabel.textColor = .secondaryLabelColor
            enableStatusLabel.stringValue = "当前已关闭（外部工具无法访问）"
        }

        // 重绘项目复选框列表
        for view in projectsStack.arrangedSubviews {
            projectsStack.removeArrangedSubview(view)
            view.removeFromSuperview()
        }
        projectCheckboxes.removeAll()

        let mergedProjects = Array(Set(availableProjects + mcpConfig.allowedProjects)).sorted()
        if mergedProjects.isEmpty {
            let emptyLbl = NSTextField(labelWithString: "本地库暂无可授权项目，请先导入或初始化记录后点击「刷新项目」。")
            emptyLbl.font = NSFont.systemFont(ofSize: 12)
            emptyLbl.textColor = .secondaryLabelColor
            projectsStack.addArrangedSubview(emptyLbl)
        } else {
            for proj in mergedProjects {
                let checkbox = NSButton(checkboxWithTitle: proj, target: self, action: #selector(handleProjectCheckboxChanged))
                checkbox.state = mcpConfig.allowedProjects.contains(proj) ? .on : .off
                checkbox.font = NSFont.systemFont(ofSize: 12)
                projectsStack.addArrangedSubview(checkbox)
                projectCheckboxes[proj] = checkbox
            }
        }

        startCommandField.stringValue = snippets.startCommand
        startCommandField.toolTip = snippets.startCommand
        renderSelectedClientSnippet()
    }

    private func renderSelectedClientSnippet() {
        switch clientSegment.selectedSegment {
        case 1:
            jsonTextView.string = snippets.claudeCodeJson
        case 2:
            jsonTextView.string = snippets.codexJson
        default:
            jsonTextView.string = snippets.antigravityJson
        }
    }

    private func persistMCPConfig(notice: String) {
        let backend = PythonBridgeBackend(config: bridgeConfig)
        let snapshot = mcpConfig
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.saveMCPConfig(snapshot)
            DispatchQueue.main.async {
                guard let self else { return }
                if resp.ok {
                    self.mcpConfig = resp.config
                    self.availableProjects = resp.availableProjects
                    self.snippets = resp.snippets
                    self.renderState()
                    self.feedbackLabel.textColor = .systemGreen
                    self.feedbackLabel.stringValue = notice
                } else {
                    self.feedbackLabel.textColor = .systemRed
                    self.feedbackLabel.stringValue = "保存 MCP 配置失败：\(resp.error ?? "未知错误")"
                }
            }
        }
    }

    // MARK: - 交互事件

    @objc private func handleEnableSwitchChanged() {
        mcpConfig.enabled = (enableSwitch.state == .on)
        let text = mcpConfig.enabled ? "已开启只读 MCP 共享（仅限白名单项目）。" : "已关闭 MCP 共享。"
        persistMCPConfig(notice: text)
    }

    @objc private func handleProjectCheckboxChanged() {
        let selected = projectCheckboxes
            .filter { $0.value.state == .on }
            .map { $0.key }
            .sorted()
        mcpConfig.allowedProjects = selected
        persistMCPConfig(notice: "已更新 MCP 项目只读白名单（共 \(selected.count) 个项目）。")
    }

    @objc private func handleSelectAllProjects() {
        let all = Array(projectCheckboxes.keys).sorted()
        mcpConfig.allowedProjects = all
        persistMCPConfig(notice: "已全选 \(all.count) 个项目加入 MCP 只读白名单。")
    }

    @objc private func handleClearAllProjects() {
        mcpConfig.allowedProjects = []
        persistMCPConfig(notice: "已清空 MCP 项目白名单。")
    }

    @objc private func handleRefreshProjects() {
        reloadFromBackend()
    }

    @objc private func handleClientSegmentChanged() {
        renderSelectedClientSnippet()
    }

    @objc private func handleCopyStartCommand() {
        let text = snippets.startCommand
        guard !text.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        feedbackLabel.textColor = .systemGreen
        feedbackLabel.stringValue = "已复制 MCP 只读启动命令到剪贴板。"
    }

    @objc private func handleCopyJsonSnippet() {
        let text = jsonTextView.string
        guard !text.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        feedbackLabel.textColor = .systemGreen
        feedbackLabel.stringValue = "已复制客户端 MCP JSON 配置片段到剪贴板。"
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

private final class FlippedMCPContainerView: NSView {
    override var isFlipped: Bool { true }
}


extension MCPSettingsView {
    func applyStudioStyle(_ style: StudioStyle) {
        let accent = PDMDesign.accentTint
        for button in [copyCommandButton] {
            button.bezelColor = PDMDesign.mutedFill
            button.contentTintColor = .labelColor
            applySecondaryButtonStyle(button)
        }
        copyJsonButton.bezelColor = accent
        copyJsonButton.contentTintColor = NSColor.labelColor
    }
}
