import AppKit
import Foundation

/// M7-1 现代可搜索/可实时拉取模型选择器（对标 Multica 交互 + 右侧二级思考/推理档位侧拉栏）：
/// - 点击按钮弹出主浮窗（NSPopover）
/// - 顶部实时搜索框（按模型 ID / 名称 / 标签过滤）+ 一键「刷新列表」实时拉取 /v1/models 或 /api/tags
/// - 支持直接手动输入任意自定义 Model ID 并一键确认
/// - 支持推理档位的模型右侧显示「档位 ▸」，点击后在右侧弹出一级贴靠的侧拉栏（None / Minimal / Low / Medium / High / XHigh / Max），并明确标注官方默认档位
public final class SearchableModelPicker: NSView {
    private let triggerButton = NSButton(title: "", target: nil, action: nil)
    private let popover = NSPopover()
    private var popoverController: ModelPickerPopoverViewController?

    public private(set) var selectedModelId: String = ""
    public private(set) var options: [ModelOptionItem] = []
    public private(set) var statusText: String = "点击右侧「刷新」可实时拉取最新模型列表"
    public private(set) var isRefreshing: Bool = false
    private var themeObserver: NSObjectProtocol?

    public var isEnabled: Bool = true {
        didSet {
            triggerButton.isEnabled = isEnabled
            alphaValue = isEnabled ? 1.0 : 0.6
        }
    }

    public var onModelSelected: ((String) -> Void)?
    public var onRefreshRequested: ((@escaping ([ModelOptionItem], String) -> Void) -> Void)?

    public init(initialModel: String = "", options: [ModelOptionItem] = []) {
        self.selectedModelId = initialModel
        self.options = options
        super.init(frame: .zero)
        themeObserver = NotificationCenter.default.addObserver(
            forName: Notification.Name("PDMThemeDidChange"),
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.applyStudioTheme()
        }
        setupTrigger()
        updateTriggerTitle()
        applyStudioTheme()
    }

    deinit {
        if let themeObserver { NotificationCenter.default.removeObserver(themeObserver) }
    }

    override public func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        applyStudioTheme()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    private func setupTrigger() {
        triggerButton.bezelStyle = .rounded
        triggerButton.alignment = .left
        triggerButton.font = NSFont.monospacedSystemFont(ofSize: 12, weight: .regular)
        triggerButton.lineBreakMode = .byTruncatingTail
        triggerButton.target = self
        triggerButton.action = #selector(handleOpenPopover)
        triggerButton.translatesAutoresizingMaskIntoConstraints = false
        addSubview(triggerButton)

        NSLayoutConstraint.activate([
            triggerButton.topAnchor.constraint(equalTo: topAnchor),
            triggerButton.leadingAnchor.constraint(equalTo: leadingAnchor),
            triggerButton.trailingAnchor.constraint(equalTo: trailingAnchor),
            triggerButton.bottomAnchor.constraint(equalTo: bottomAnchor),
            triggerButton.heightAnchor.constraint(greaterThanOrEqualToConstant: 26)
        ])

        popover.behavior = .transient
        popover.animates = true
    }

    private func applyStudioTheme() {
        triggerButton.appearance = StudioStyle.shared.appearance
        triggerButton.contentTintColor = PDMDesign.accentTint
        popover.appearance = StudioStyle.shared.appearance
        popoverController?.applyStudioTheme()
    }

    public func setSelectedModel(_ modelId: String) {
        let trimmed = modelId.trimmingCharacters(in: .whitespacesAndNewlines)
        selectedModelId = trimmed
        updateTriggerTitle()
        popoverController?.updateState(
            selectedId: selectedModelId,
            options: options,
            status: statusText,
            refreshing: isRefreshing
        )
    }

    public func setOptions(_ newOptions: [ModelOptionItem], status: String? = nil) {
        options = newOptions
        if let status {
            statusText = status
        }
        updateTriggerTitle()
        popoverController?.updateState(
            selectedId: selectedModelId,
            options: options,
            status: statusText,
            refreshing: isRefreshing
        )
    }

    public func setStatus(_ status: String, refreshing: Bool = false) {
        statusText = status
        isRefreshing = refreshing
        popoverController?.updateState(
            selectedId: selectedModelId,
            options: options,
            status: statusText,
            refreshing: isRefreshing
        )
    }

    private func updateTriggerTitle() {
        let (baseId, effort) = ModelEffortHelper.split(selectedModelId)
        let displayBase = baseId.isEmpty ? "选择或输入模型 ID" : baseId
        let matched = options.first(where: { $0.id == baseId })
        let effectiveEffort = effort ?? (matched?.defaultEffort.isEmpty == false ? matched?.defaultEffort : nil)
        if let eff = effectiveEffort, !eff.isEmpty {
            triggerButton.title = "\(displayBase) · \(ModelEffortHelper.shortTitle(eff))  ▾"
        } else if let m = matched, !m.tag.isEmpty {
            triggerButton.title = "\(displayBase)  [\(m.tag)]  ▾"
        } else {
            triggerButton.title = "\(displayBase)  ▾"
        }
    }

    @objc private func handleOpenPopover() {
        guard isEnabled else { return }
        if popover.isShown {
            popoverController?.closeEffortPopover()
            popover.performClose(nil)
            return
        }

        let vc = ModelPickerPopoverViewController(
            selectedId: selectedModelId,
            options: options,
            status: statusText,
            refreshing: isRefreshing
        )
        vc.onSelect = { [weak self] chosen in
            guard let self else { return }
            self.selectedModelId = chosen
            self.updateTriggerTitle()
            self.popoverController?.closeEffortPopover()
            self.popover.performClose(nil)
            self.onModelSelected?(chosen)
        }
        vc.onRefresh = { [weak self] in
            guard let self else { return }
            self.triggerRefresh()
        }

        popoverController = vc
        popover.appearance = StudioStyle.shared.appearance
        popover.contentViewController = vc
        popover.contentSize = NSSize(width: 400, height: 396)
        vc.onPreferredWidthChanged = { [weak self] newWidth in
            guard let self else { return }
            self.popover.contentSize = NSSize(width: newWidth, height: 396)
        }
        popover.show(relativeTo: triggerButton.bounds, of: triggerButton, preferredEdge: .maxY)
        vc.focusSearchField()
    }

    public func triggerRefresh() {
        guard let handler = onRefreshRequested else { return }
        isRefreshing = true
        statusText = "正在拉取最新模型列表..."
        popoverController?.updateState(
            selectedId: selectedModelId,
            options: options,
            status: statusText,
            refreshing: true
        )
        handler { [weak self] fetchedOptions, msg in
            DispatchQueue.main.async {
                guard let self else { return }
                self.isRefreshing = false
                if !fetchedOptions.isEmpty {
                    self.options = fetchedOptions
                }
                self.statusText = msg
                self.updateTriggerTitle()
                self.popoverController?.updateState(
                    selectedId: self.selectedModelId,
                    options: self.options,
                    status: self.statusText,
                    refreshing: false
                )
            }
        }
    }
}

// MARK: - 思考/推理强度档位文案辅助

private enum ModelEffortHelper {
    static func split(_ spec: String) -> (base: String, effort: String?) {
        let trimmed = spec.trimmingCharacters(in: .whitespacesAndNewlines)
        if let atIdx = trimmed.lastIndex(of: "@") {
            let base = String(trimmed[..<atIdx]).trimmingCharacters(in: .whitespacesAndNewlines)
            let eff = String(trimmed[trimmed.index(after: atIdx)...]).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            if !base.isEmpty && ["none", "minimal", "low", "medium", "high", "xhigh", "max"].contains(eff) {
                return (base, eff)
            }
        }
        return (trimmed, nil)
    }

    static func shortTitle(_ effort: String) -> String {
        switch effort.lowercased() {
        case "none": return "None"
        case "minimal": return "Minimal"
        case "low": return "Low"
        case "medium": return "Medium"
        case "high": return "High"
        case "xhigh": return "XHigh"
        case "max": return "Max"
        default: return effort
        }
    }

    static func detailDesc(_ effort: String) -> String {
        switch effort.lowercased() {
        case "none": return "关闭思考 · 最低延迟"
        case "minimal": return "极简思考 · 超低延迟"
        case "low": return "轻度推理 · 快速省钱"
        case "medium": return "中度推理 · 速度与质量均衡"
        case "high": return "深度推理 · 复杂分析与复盘"
        case "xhigh": return "超高推理 · 难题与长程任务"
        case "max": return "极限满血 · 最高推理算力"
        default: return "推理档位"
        }
    }
}

// MARK: - 一级主弹出面板 + 右侧二级思考/推理档位侧拉栏（同窗无缝展开，零焦点冲突）

private final class ModelPickerPopoverViewController: NSViewController, NSSearchFieldDelegate {
    private let searchField = NSSearchField()
    private let refreshButton = NSButton(title: "刷新列表", target: nil, action: nil)
    private let scrollView = NSScrollView()
    private let listStack = NSStackView()
    private weak var listDocumentView: NSView?
    private let statusLabel = NSTextField(wrappingLabelWithString: "")

    // 右侧二级推理档位侧拉栏
    private let sideDivider = NSBox()
    private let sidePanel = NSView()
    private let sideTitleLabel = NSTextField(labelWithString: "")
    private let sideStack = NSStackView()
    private var sideWidthConstraint: NSLayoutConstraint?
    private var expandedEffortItem: ModelOptionItem?
    private var themeObserver: NSObjectProtocol?

    private var selectedId: String
    private var allOptions: [ModelOptionItem]
    private var statusText: String
    private var isRefreshing: Bool

    var onSelect: ((String) -> Void)?
    var onRefresh: (() -> Void)?
    var onPreferredWidthChanged: ((CGFloat) -> Void)?

    init(selectedId: String, options: [ModelOptionItem], status: String, refreshing: Bool) {
        self.selectedId = selectedId
        self.allOptions = options
        self.statusText = status
        self.isRefreshing = refreshing
        super.init(nibName: nil, bundle: nil)
        themeObserver = NotificationCenter.default.addObserver(
            forName: Notification.Name("PDMThemeDidChange"),
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.applyStudioTheme()
        }
    }

    deinit {
        if let themeObserver { NotificationCenter.default.removeObserver(themeObserver) }
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    func closeEffortPopover() {
        hideSideEffortPanel()
    }

    override func loadView() {
        let root = PDMThemePickerRootView(frame: NSRect(x: 0, y: 0, width: 400, height: 396))
        root.onEffectiveAppearanceChanged = { [weak self] in
            self?.applyStudioTheme()
        }
        self.view = root

        let hContainer = NSStackView()
        hContainer.orientation = .horizontal
        hContainer.alignment = .top
        hContainer.spacing = 0
        hContainer.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(hContainer)

        NSLayoutConstraint.activate([
            hContainer.topAnchor.constraint(equalTo: root.topAnchor),
            hContainer.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            hContainer.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            hContainer.bottomAnchor.constraint(equalTo: root.bottomAnchor)
        ])

        // 左侧主面板
        let leftHost = NSView()
        leftHost.translatesAutoresizingMaskIntoConstraints = false

        let outer = NSStackView()
        outer.orientation = .vertical
        outer.alignment = .leading
        outer.spacing = 8
        outer.translatesAutoresizingMaskIntoConstraints = false
        leftHost.addSubview(outer)

        NSLayoutConstraint.activate([
            leftHost.widthAnchor.constraint(equalToConstant: 400),
            leftHost.heightAnchor.constraint(equalToConstant: 396),
            outer.topAnchor.constraint(equalTo: leftHost.topAnchor, constant: 10),
            outer.leadingAnchor.constraint(equalTo: leftHost.leadingAnchor, constant: 10),
            outer.trailingAnchor.constraint(equalTo: leftHost.trailingAnchor, constant: -10),
            outer.bottomAnchor.constraint(equalTo: leftHost.bottomAnchor, constant: -10)
        ])

        // 顶部搜索 + 刷新
        let topBar = NSStackView()
        topBar.orientation = .horizontal
        topBar.alignment = .centerY
        topBar.spacing = 6

        searchField.placeholderString = "搜索模型或直接输入自定义 Model ID..."
        searchField.delegate = self
        searchField.sendsSearchStringImmediately = true
        searchField.font = NSFont.systemFont(ofSize: 12)
        searchField.bezelStyle = .squareBezel
        searchField.isBordered = false
        searchField.drawsBackground = true
        searchField.setContentHuggingPriority(.defaultLow, for: .horizontal)

        refreshButton.bezelStyle = .rounded
        refreshButton.controlSize = .small
        refreshButton.target = self
        refreshButton.action = #selector(handleRefresh)
        refreshButton.setContentHuggingPriority(.required, for: .horizontal)

        topBar.addArrangedSubview(searchField)
        topBar.addArrangedSubview(refreshButton)
        outer.addArrangedSubview(topBar)
        topBar.widthAnchor.constraint(equalTo: outer.widthAnchor).isActive = true

        // 列表滚动区
        scrollView.hasVerticalScroller = true
        scrollView.borderType = .bezelBorder
        scrollView.drawsBackground = true
        scrollView.backgroundColor = PDMDesign.mutedFill
        scrollView.translatesAutoresizingMaskIntoConstraints = false

        let docView = FlippedPickerContainerView()
        docView.translatesAutoresizingMaskIntoConstraints = false
        docView.wantsLayer = true
        setLayerBackground(docView, color: PDMDesign.mutedFill)
        listDocumentView = docView
        scrollView.documentView = docView

        listStack.orientation = .vertical
        listStack.alignment = .leading
        listStack.spacing = 3
        listStack.translatesAutoresizingMaskIntoConstraints = false
        docView.addSubview(listStack)

        NSLayoutConstraint.activate([
            docView.widthAnchor.constraint(equalTo: scrollView.contentView.widthAnchor),
            listStack.topAnchor.constraint(equalTo: docView.topAnchor, constant: 6),
            listStack.leadingAnchor.constraint(equalTo: docView.leadingAnchor, constant: 6),
            listStack.trailingAnchor.constraint(equalTo: docView.trailingAnchor, constant: -6),
            listStack.bottomAnchor.constraint(equalTo: docView.bottomAnchor, constant: -6)
        ])

        outer.addArrangedSubview(scrollView)
        scrollView.widthAnchor.constraint(equalTo: outer.widthAnchor).isActive = true
        scrollView.heightAnchor.constraint(greaterThanOrEqualToConstant: 266).isActive = true

        // 底部状态行
        statusLabel.font = NSFont.systemFont(ofSize: 11)
        statusLabel.textColor = .secondaryLabelColor
        outer.addArrangedSubview(statusLabel)
        statusLabel.widthAnchor.constraint(equalTo: outer.widthAnchor).isActive = true

        // 分割线
        sideDivider.boxType = .separator
        sideDivider.translatesAutoresizingMaskIntoConstraints = false
        sideDivider.isHidden = true

        // 右侧二级推理档位侧拉栏
        sidePanel.translatesAutoresizingMaskIntoConstraints = false
        sidePanel.wantsLayer = true
        setLayerBackground(sidePanel, color: PDMDesign.surface.withAlphaComponent(0.96))
        sidePanel.isHidden = true

        let sideOuter = NSStackView()
        sideOuter.orientation = .vertical
        sideOuter.alignment = .leading
        sideOuter.spacing = 8
        sideOuter.translatesAutoresizingMaskIntoConstraints = false
        sidePanel.addSubview(sideOuter)

        sideTitleLabel.font = NSFont.systemFont(ofSize: 11.5, weight: .semibold)
        sideTitleLabel.textColor = .labelColor
        sideTitleLabel.lineBreakMode = .byTruncatingMiddle

        let sideSub = NSTextField(labelWithString: "选择官方思考/推理强度档位：")
        sideSub.font = NSFont.systemFont(ofSize: 10.5)
        sideSub.textColor = .secondaryLabelColor

        sideStack.orientation = .vertical
        sideStack.alignment = .leading
        sideStack.spacing = 4

        sideOuter.addArrangedSubview(sideTitleLabel)
        sideOuter.addArrangedSubview(sideSub)
        sideOuter.addArrangedSubview(sideStack)
        sideTitleLabel.widthAnchor.constraint(equalTo: sideOuter.widthAnchor).isActive = true
        sideStack.widthAnchor.constraint(equalTo: sideOuter.widthAnchor).isActive = true

        let wCons = sidePanel.widthAnchor.constraint(equalToConstant: 235)
        sideWidthConstraint = wCons
        NSLayoutConstraint.activate([
            wCons,
            sidePanel.heightAnchor.constraint(equalToConstant: 396),
            sideDivider.heightAnchor.constraint(equalToConstant: 396),
            sideOuter.topAnchor.constraint(equalTo: sidePanel.topAnchor, constant: 12),
            sideOuter.leadingAnchor.constraint(equalTo: sidePanel.leadingAnchor, constant: 10),
            sideOuter.trailingAnchor.constraint(equalTo: sidePanel.trailingAnchor, constant: -10)
        ])

        hContainer.addArrangedSubview(leftHost)
        hContainer.addArrangedSubview(sideDivider)
        hContainer.addArrangedSubview(sidePanel)

        rebuildList()
        renderStatus()
        applyStudioTheme()
    }

    func applyStudioTheme() {
        guard isViewLoaded else { return }
        view.appearance = StudioStyle.shared.appearance
        setLayerBackground(view, color: PDMDesign.surface)
        scrollView.backgroundColor = PDMDesign.mutedFill
        if let listDocumentView {
            setLayerBackground(listDocumentView, color: PDMDesign.mutedFill)
        }
        setLayerBackground(sidePanel, color: PDMDesign.surface.withAlphaComponent(0.96))
        searchField.backgroundColor = PDMDesign.mutedFill
        searchField.textColor = .labelColor
        refreshButton.contentTintColor = PDMDesign.accentTint
        sideTitleLabel.textColor = .labelColor
        rebuildList()
        if let expandedEffortItem { showSideEffortPanel(for: expandedEffortItem) }
    }

    private func performCurrentAppearance(_ body: () -> Void) {
        view.effectiveAppearance.performAsCurrentDrawingAppearance(body)
    }

    private func setLayerBackground(_ target: NSView, color: NSColor) {
        target.wantsLayer = true
        performCurrentAppearance {
            target.layer?.backgroundColor = color.cgColor
        }
    }

    private func setAttributedTitle(_ button: NSButton, _ title: NSAttributedString) {
        performCurrentAppearance {
            button.attributedTitle = title
        }
    }

    private func showSideEffortPanel(for item: ModelOptionItem) {
        expandedEffortItem = item
        sideTitleLabel.stringValue = "\(item.id) · 推理档位"
        for sub in sideStack.arrangedSubviews {
            sideStack.removeArrangedSubview(sub)
            sub.removeFromSuperview()
        }

        let (selBase, selEff) = ModelEffortHelper.split(selectedId)
        let activeEff = (selBase == item.id) ? (selEff ?? item.defaultEffort) : ""

        for eff in item.efforts {
            let isCurrent = (eff.lowercased() == activeEff.lowercased())
            let isDefault = (eff.lowercased() == item.defaultEffort.lowercased())
            let btn = EffortOptionButton(effort: eff)
            btn.isBordered = false
            btn.alignment = .left
            btn.wantsLayer = true
            btn.layer?.cornerRadius = 6
            setLayerBackground(
                btn,
                color: isCurrent
                    ? PDMDesign.accentTint.withAlphaComponent(0.16)
                    : PDMDesign.mutedFill
            )
            btn.target = self
            btn.action = #selector(handleSideEffortClicked(_:))

            let mark = isCurrent ? "✓ " : "   "
            let defBadge = isDefault ? "  [默认]" : ""
            let firstLine = "\(mark)\(ModelEffortHelper.shortTitle(eff))\(defBadge)"
            let secondLine = "\n   \(ModelEffortHelper.detailDesc(eff))"
            let full = firstLine + secondLine

            let attr = NSMutableAttributedString(string: full)
            attr.addAttributes([
                .font: NSFont.systemFont(ofSize: 12, weight: isCurrent ? .semibold : .medium),
                .foregroundColor: isCurrent ? PDMDesign.accentTint : NSColor.labelColor
            ], range: NSRange(location: 0, length: firstLine.utf16.count))
            attr.addAttributes([
                .font: NSFont.systemFont(ofSize: 10),
                .foregroundColor: NSColor.secondaryLabelColor
            ], range: NSRange(location: firstLine.utf16.count, length: secondLine.utf16.count))
            setAttributedTitle(btn, attr)
            btn.heightAnchor.constraint(greaterThanOrEqualToConstant: 36).isActive = true
            sideStack.addArrangedSubview(btn)
            btn.widthAnchor.constraint(equalTo: sideStack.widthAnchor).isActive = true
        }

        sideDivider.isHidden = false
        sidePanel.isHidden = false
        onPreferredWidthChanged?(636)
    }

    private func hideSideEffortPanel() {
        expandedEffortItem = nil
        sideDivider.isHidden = true
        sidePanel.isHidden = true
        onPreferredWidthChanged?(400)
    }

    @objc private func handleSideEffortClicked(_ sender: NSButton) {
        guard let btn = sender as? EffortOptionButton, let item = expandedEffortItem else { return }
        onSelect?("\(item.id)@\(btn.effort)")
    }

    func focusSearchField() {
        view.window?.makeFirstResponder(searchField)
    }

    func updateState(selectedId: String, options: [ModelOptionItem], status: String, refreshing: Bool) {
        self.selectedId = selectedId
        self.allOptions = options
        self.statusText = status
        self.isRefreshing = refreshing
        if isViewLoaded {
            rebuildList()
            renderStatus()
        }
    }

    private func renderStatus() {
        refreshButton.isEnabled = !isRefreshing
        refreshButton.title = isRefreshing ? "拉取中..." : "刷新列表"
        statusLabel.stringValue = statusText
    }

    func controlTextDidChange(_ obj: Notification) {
        closeEffortPopover()
        rebuildList()
    }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy commandSelector: Selector) -> Bool {
        if commandSelector == #selector(NSResponder.insertNewline(_:)) {
            let query = searchField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if query.isEmpty { return false }
            let filtered = filteredOptions(for: query)
            if let exact = filtered.first(where: { $0.id.lowercased() == query.lowercased() }) {
                let finalId = exact.defaultEffort.isEmpty ? exact.id : "\(exact.id)@\(exact.defaultEffort)"
                onSelect?(finalId)
            } else if filtered.count == 1 {
                let item = filtered[0]
                let finalId = item.defaultEffort.isEmpty ? item.id : "\(item.id)@\(item.defaultEffort)"
                onSelect?(finalId)
            } else {
                onSelect?(query)
            }
            return true
        }
        return false
    }

    @objc private func handleRefresh() {
        closeEffortPopover()
        onRefresh?()
    }

    private func filteredOptions(for query: String) -> [ModelOptionItem] {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if q.isEmpty { return allOptions }
        return allOptions.filter { item in
            item.id.lowercased().contains(q)
                || item.label.lowercased().contains(q)
                || item.tag.lowercased().contains(q)
        }
    }

    private func rebuildList() {
        for sub in listStack.arrangedSubviews {
            listStack.removeArrangedSubview(sub)
            sub.removeFromSuperview()
        }

        let query = searchField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let matched = filteredOptions(for: query)

        // 若用户输入了不在列表中的自定义模型 ID，顶部显示快捷选用行
        if !query.isEmpty && !allOptions.contains(where: { $0.id.lowercased() == query.lowercased() }) {
            let customItem = ModelOptionItem(id: query, label: "回车或点击直接应用（无需预设）", tag: "自定义")
            let customBtn = makeModelRowButton(item: customItem, customTitle: "使用自定义模型 ID：\(query)", isSelected: false, currentEffort: nil)
            listStack.addArrangedSubview(customBtn)
            customBtn.widthAnchor.constraint(equalTo: listStack.widthAnchor).isActive = true
        }

        let liveItems = matched.filter { $0.source == "live" }
        let presetItems = matched.filter { $0.source != "live" }

        if !liveItems.isEmpty {
            addSectionHeader("实时拉取列表（\(liveItems.count)）")
            for item in liveItems.prefix(120) {
                addItemRow(item)
            }
            if liveItems.count > 120 {
                addSectionHeader("还有 \(liveItems.count - 120) 个模型，请输入关键词进一步筛选")
            }
        }

        if !presetItems.isEmpty {
            addSectionHeader("推荐预设（\(presetItems.count)） · 点击带 ▸ 项可在右侧选择推理档位")
            for item in presetItems {
                addItemRow(item)
            }
        }

        if matched.isEmpty && query.isEmpty {
            addSectionHeader("暂无预设，请直接输入模型 ID 或点击「刷新列表」")
        }
    }

    private func addSectionHeader(_ text: String) {
        let lbl = NSTextField(labelWithString: text)
        lbl.font = NSFont.systemFont(ofSize: 10.5, weight: .semibold)
        lbl.textColor = .secondaryLabelColor
        listStack.addArrangedSubview(lbl)
    }

    private func addItemRow(_ item: ModelOptionItem) {
        let (selBase, selEff) = ModelEffortHelper.split(selectedId)
        let isSelected = (item.id == selBase)
        let currentEffort = isSelected ? (selEff ?? (item.defaultEffort.isEmpty ? nil : item.defaultEffort)) : nil
        let btn = makeModelRowButton(item: item, customTitle: nil, isSelected: isSelected, currentEffort: currentEffort)
        listStack.addArrangedSubview(btn)
        btn.widthAnchor.constraint(equalTo: listStack.widthAnchor).isActive = true
    }

    private func makeModelRowButton(
        item: ModelOptionItem,
        customTitle: String?,
        isSelected: Bool,
        currentEffort: String?
    ) -> NSView {
        let row = NSView()
        row.wantsLayer = true
        row.layer?.cornerRadius = 6
        setLayerBackground(
            row,
            color: isSelected
                ? PDMDesign.accentTint.withAlphaComponent(0.14)
                : .clear
        )

        let btn = ModelPickerRowButton(item: item)
        btn.isBordered = false
        btn.alignment = .left
        btn.target = self
        btn.action = #selector(handleRowClicked(_:))
        btn.translatesAutoresizingMaskIntoConstraints = false

        let mainTitle = customTitle ?? ((isSelected ? "✓ " : "   ") + item.id)
        let tagPart = item.tag.isEmpty ? "" : "  [\(item.tag)]"
        let subtitle = item.label == item.id ? "" : item.label
        let fullText = subtitle.isEmpty ? "\(mainTitle)\(tagPart)" : "\(mainTitle)\(tagPart)\n   \(subtitle)"
        let attr = NSMutableAttributedString(string: fullText)
        let firstLineLen = (mainTitle + tagPart).utf16.count
        attr.addAttributes([
            .font: NSFont.monospacedSystemFont(ofSize: 11.5, weight: isSelected ? .semibold : .regular),
            .foregroundColor: isSelected ? PDMDesign.accentTint : NSColor.labelColor
        ], range: NSRange(location: 0, length: firstLineLen))

        if !subtitle.isEmpty {
            attr.addAttributes([
                .font: NSFont.systemFont(ofSize: 10.5),
                .foregroundColor: NSColor.secondaryLabelColor
            ], range: NSRange(location: firstLineLen, length: fullText.utf16.count - firstLineLen))
        }
        setAttributedTitle(btn, attr)
        row.addSubview(btn)

        if !item.efforts.isEmpty {
            let effText = currentEffort.map { ModelEffortHelper.shortTitle($0) }
                ?? (item.defaultEffort.isEmpty ? "档位" : "\(ModelEffortHelper.shortTitle(item.defaultEffort))")
            let arrowLbl = NSTextField(labelWithString: "\(effText) ▸")
            arrowLbl.font = NSFont.systemFont(ofSize: 11, weight: isSelected ? .semibold : .regular)
            arrowLbl.textColor = isSelected ? PDMDesign.accentTint : .secondaryLabelColor
            arrowLbl.alignment = .right
            arrowLbl.translatesAutoresizingMaskIntoConstraints = false
            row.addSubview(arrowLbl)

            NSLayoutConstraint.activate([
                btn.topAnchor.constraint(equalTo: row.topAnchor, constant: 2),
                btn.leadingAnchor.constraint(equalTo: row.leadingAnchor, constant: 2),
                btn.trailingAnchor.constraint(equalTo: arrowLbl.leadingAnchor, constant: -6),
                btn.bottomAnchor.constraint(equalTo: row.bottomAnchor, constant: -2),
                arrowLbl.centerYAnchor.constraint(equalTo: row.centerYAnchor),
                arrowLbl.trailingAnchor.constraint(equalTo: row.trailingAnchor, constant: -8),
                arrowLbl.widthAnchor.constraint(greaterThanOrEqualToConstant: 56),
                row.heightAnchor.constraint(greaterThanOrEqualToConstant: subtitle.isEmpty ? 28 : 38)
            ])
        } else {
            NSLayoutConstraint.activate([
                btn.topAnchor.constraint(equalTo: row.topAnchor, constant: 2),
                btn.leadingAnchor.constraint(equalTo: row.leadingAnchor, constant: 2),
                btn.trailingAnchor.constraint(equalTo: row.trailingAnchor, constant: -4),
                btn.bottomAnchor.constraint(equalTo: row.bottomAnchor, constant: -2),
                row.heightAnchor.constraint(greaterThanOrEqualToConstant: subtitle.isEmpty ? 26 : 38)
            ])
        }
        return row
    }

    @objc private func handleRowClicked(_ sender: NSButton) {
        guard let rowBtn = sender as? ModelPickerRowButton else { return }
        let item = rowBtn.item
        if item.efforts.isEmpty {
            hideSideEffortPanel()
            onSelect?(item.id)
            return
        }
        showSideEffortPanel(for: item)
    }
}

private final class ModelPickerRowButton: NSButton {
    let item: ModelOptionItem
    init(item: ModelOptionItem) {
        self.item = item
        super.init(frame: .zero)
    }
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }
}

private final class EffortOptionButton: NSButton {
    let effort: String
    init(effort: String) {
        self.effort = effort
        super.init(frame: .zero)
    }
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }
}

private final class PDMThemePickerRootView: NSView {
    var onEffectiveAppearanceChanged: (() -> Void)?

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        onEffectiveAppearanceChanged?()
    }
}

private final class FlippedPickerContainerView: NSView {
    override var isFlipped: Bool { true }
}
