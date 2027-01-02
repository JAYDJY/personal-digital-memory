import SwiftUI
import AppKit
import Foundation

/// M8.3 独立原生 macOS 设置中心窗口：
/// 将所有低频/全局配置统一收拢到左侧分栏，让主窗口顶部只保留 5 个高频核心工作台。
public final class SettingsWindowController: NSWindowController {
    public enum Section: Int, CaseIterable {
        case general = 0
        case sources = 1
        case models = 2
        case cloudPolicy = 3
        case mcp = 4
        case permissions = 5
        case appearance = 6

        var title: String {
            switch self {
            case .general: return "通用与路径"
            case .sources: return "数据来源与授权"
            case .models: return "模型与预算"
            case .cloudPolicy: return "云归档策略"
            case .mcp: return "MCP 跨工具共享"
            case .appearance: return "外观与个性化"
            case .permissions: return "权限与关于"
            }
        }
    }

    private var bridgeConfig: BridgeConfig
    private let policyQueue = DispatchQueue(label: "pdm.cloud.policy", qos: .userInitiated)
    private var policyRevision = 0
    private let importSettingsView: ImportSettingsView
    private let modelBudgetSettingsView: ModelBudgetSettingsView
    private let mcpSettingsView: MCPSettingsView

    private let sidebarStack = NSStackView()
    private var sidebarButtons: [Section: SettingsSidebarButton] = [:]
    private let contentHost = NSView()
    private var sectionViews: [Section: NSView] = [:]
    private var currentSection: Section?
    private var secondaryButtons: [NSButton] = []
    private var themeObserver: NSObjectProtocol?

    // 通用与路径控件
    private let showResourcePillSwitch = NSSwitch()
    private let showBottomTimelineSwitch = NSSwitch()
    private let dbPathLabel = NSTextField(labelWithString: "")

    // 云归档策略控件
    private let autoVerifySwitch = NSSwitch()
    private let allowUnverifiedReleaseSwitch = NSSwitch()
    private let cloudPolicyStatusLabel = NSTextField(wrappingLabelWithString: "")
    private var currentCloudConfig = CloudArchiveConfig()

    // 权限状态标签
    private let fullDiskStatusLabel = NSTextField(labelWithString: "")
    private let accessibilityStatusLabel = NSTextField(labelWithString: "")

    // 回调
    public var onShowResourcePillChanged: ((Bool) -> Void)?
    public var onShowBottomTimelineChanged: ((Bool) -> Void)?
    public var onOpenEvidenceDir: (() -> Void)?
    public var onOpenPathConfig: (() -> Void)?
    public var onCloudPolicyChanged: ((Bool, Bool) -> Void)?

    public init(
        bridgeConfig: BridgeConfig,
        importSettingsView: ImportSettingsView,
        modelBudgetSettingsView: ModelBudgetSettingsView,
        mcpSettingsView: MCPSettingsView
    ) {
        self.bridgeConfig = bridgeConfig
        self.importSettingsView = importSettingsView
        self.modelBudgetSettingsView = modelBudgetSettingsView
        self.mcpSettingsView = mcpSettingsView

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 880, height: 640),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "个人数字记忆 · 设置"
        window.minSize = NSSize(width: 760, height: 520)
        window.isReleasedWhenClosed = false
        window.center()

        super.init(window: window)
        setupUI()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    deinit {
        if let themeObserver { NotificationCenter.default.removeObserver(themeObserver) }
    }

    public func updateBridgeConfig(_ newConfig: BridgeConfig) {
        policyRevision += 1
        self.bridgeConfig = newConfig
        dbPathLabel.stringValue = newConfig.databasePath
    }

    public func showSection(_ section: Section) {
        guard let window else { return }
        if !window.isVisible {
            window.center()
        }
        selectSection(section)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    // MARK: - UI 构建

    private func setupUI() {
        guard let contentView = window?.contentView else { return }

        // 左侧导航栏（直接挂在 contentView 上，避免 NSStackView 垂直 hugging 锁死窗口拉伸高度）
        let sidebarBox = NSBox()
        sidebarBox.boxType = .custom
        sidebarBox.borderWidth = 0
        sidebarBox.fillColor = NSColor.clear
        sidebarBox.contentViewMargins = NSSize(width: 0, height: 0)
        sidebarBox.translatesAutoresizingMaskIntoConstraints = false
        sidebarBox.setContentHuggingPriority(.defaultLow, for: .vertical)
        sidebarBox.setContentCompressionResistancePriority(.defaultLow, for: .vertical)

        sidebarStack.orientation = .vertical
        sidebarStack.alignment = .leading
        sidebarStack.spacing = 6
        sidebarStack.translatesAutoresizingMaskIntoConstraints = false

        let sidebarTitle = NSTextField(labelWithString: "设置中心")
        sidebarTitle.font = NSFont.systemFont(ofSize: 13, weight: .bold)
        sidebarTitle.textColor = .secondaryLabelColor
        sidebarStack.addArrangedSubview(sidebarTitle)

        for sec in Section.allCases {
            let btn = SettingsSidebarButton(title: sec.title, target: self, action: #selector(handleSidebarButtonClicked(_:)))
            let symbols = ["slider.horizontal.3","folder.badge.plus","cpu","externaldrive.badge.icloud","link","lock.shield","paintpalette"]
            btn.image = NSImage(systemSymbolName:symbols[sec.rawValue],accessibilityDescription:nil)
            btn.imagePosition = .imageLeading
            btn.tag = sec.rawValue
            btn.isBordered = false
            btn.alignment = .left
            btn.font = NSFont.systemFont(ofSize: 13, weight: .medium)
            btn.heightAnchor.constraint(equalToConstant: 36).isActive = true
            sidebarStack.addArrangedSubview(btn)
            btn.widthAnchor.constraint(equalTo: sidebarStack.widthAnchor).isActive = true
            sidebarButtons[sec] = btn
        }

        if let boxContent = sidebarBox.contentView {
            let sidebarEffect = NSVisualEffectView()
            sidebarEffect.material = .sidebar
            sidebarEffect.blendingMode = .behindWindow
            sidebarEffect.state = .active
            sidebarEffect.translatesAutoresizingMaskIntoConstraints = false
            boxContent.addSubview(sidebarEffect)
            boxContent.addSubview(sidebarStack)
            NSLayoutConstraint.activate([
                sidebarEffect.topAnchor.constraint(equalTo: boxContent.topAnchor),
                sidebarEffect.leadingAnchor.constraint(equalTo: boxContent.leadingAnchor),
                sidebarEffect.trailingAnchor.constraint(equalTo: boxContent.trailingAnchor),
                sidebarEffect.bottomAnchor.constraint(equalTo: boxContent.bottomAnchor),
                sidebarStack.topAnchor.constraint(equalTo: boxContent.topAnchor, constant: 14),
                sidebarStack.leadingAnchor.constraint(equalTo: boxContent.leadingAnchor, constant: 12),
                sidebarStack.trailingAnchor.constraint(equalTo: boxContent.trailingAnchor, constant: -12),
                sidebarStack.bottomAnchor.constraint(lessThanOrEqualTo: boxContent.bottomAnchor, constant: -14)
            ])
        }

        let divider = NSBox()
        divider.boxType = .separator
        divider.translatesAutoresizingMaskIntoConstraints = false

        contentHost.translatesAutoresizingMaskIntoConstraints = false
        contentHost.setContentHuggingPriority(.defaultLow, for: .vertical)
        contentHost.setContentHuggingPriority(.defaultLow, for: .horizontal)

        contentView.addSubview(sidebarBox)
        contentView.addSubview(divider)
        contentView.addSubview(contentHost)

        NSLayoutConstraint.activate([
            sidebarBox.topAnchor.constraint(equalTo: contentView.topAnchor),
            sidebarBox.leadingAnchor.constraint(equalTo: contentView.leadingAnchor),
            sidebarBox.bottomAnchor.constraint(equalTo: contentView.bottomAnchor),
            sidebarBox.widthAnchor.constraint(equalToConstant: 176),

            divider.topAnchor.constraint(equalTo: contentView.topAnchor),
            divider.leadingAnchor.constraint(equalTo: sidebarBox.trailingAnchor),
            divider.bottomAnchor.constraint(equalTo: contentView.bottomAnchor),
            divider.widthAnchor.constraint(equalToConstant: 1),

            contentHost.topAnchor.constraint(equalTo: contentView.topAnchor),
            contentHost.leadingAnchor.constraint(equalTo: divider.trailingAnchor),
            contentHost.trailingAnchor.constraint(equalTo: contentView.trailingAnchor),
            contentHost.bottomAnchor.constraint(equalTo: contentView.bottomAnchor)
        ])

        themeObserver = NotificationCenter.default.addObserver(
            forName: Notification.Name("PDMThemeDidChange"), object: nil, queue: .main
        ) { [weak self] _ in self?.applyThemeAndAppearance() }

        StudioStyle.shared.settingsRefresh = { [weak self, weak sidebarBox] in
            sidebarBox?.fillColor = NSColor.clear
            self?.applyThemeAndAppearance()
            NotificationCenter.default.post(name: Notification.Name("PDMThemeDidChange"), object: nil)
        }
        applyThemeAndAppearance()
    }

    private func setLayerBackgroundColor(_ view: NSView, color: NSColor) {
        view.wantsLayer = true
        view.effectiveAppearance.performAsCurrentDrawingAppearance {
            view.layer?.backgroundColor = color.cgColor
        }
    }

    private func applySecondaryButtonStyle(_ button: NSButton?, alignment: NSTextAlignment = .center) {
        guard let button else { return }
        let title = button.title
        let font = button.font ?? NSFont.systemFont(ofSize: NSFont.systemFontSize)
        let paragraph = NSMutableParagraphStyle()
        paragraph.alignment = alignment
        let effectiveAppearance = window?.effectiveAppearance ?? button.effectiveAppearance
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
            if let button = subview as? NSButton, button.bezelStyle == .rounded, !(button is SettingsSidebarButton) {
                applySecondaryButtonStyle(button)
            }
            refreshSecondaryButtons(in: subview)
        }
    }

    private func applyThemeAndAppearance() {
        let style = StudioStyle.shared
        window?.appearance = style.appearance
        window?.backgroundColor = PDMDesign.canvas
        if let contentView = window?.contentView {
            setLayerBackgroundColor(contentView, color: PDMDesign.canvas)
        }
        for (section, button) in sidebarButtons {
            button.updateAppearance(active: section == currentSection, accent: PDMDesign.accentTint)
        }
        for button in secondaryButtons {
            applySecondaryButtonStyle(button)
        }
        for view in sectionViews.values {
            refreshSecondaryButtons(in: view)
        }
        if let currentSection, let view = sectionViews[currentSection] {
            view.appearance = style.appearance
            view.needsDisplay = true
            view.needsLayout = true
        }
    }

    private func getOrBuildSectionView(for section: Section) -> NSView {
        if let existing = sectionViews[section] {
            return existing
        }
        let view: NSView
        switch section {
        case .general:
            view = buildGeneralSection()
        case .sources:
            view = importSettingsView
        case .models:
            view = modelBudgetSettingsView
        case .cloudPolicy:
            view = buildCloudPolicySection()
        case .mcp:
            view = mcpSettingsView
        case .permissions:
            view = buildPermissionsAboutSection()
        case .appearance:
            let host = NSHostingView(rootView: StudioPreferences())
            host.sizingOptions = []
            view = host
        }
        view.translatesAutoresizingMaskIntoConstraints = false
        contentHost.addSubview(view)
        NSLayoutConstraint.activate([
            view.topAnchor.constraint(equalTo: contentHost.topAnchor, constant: 20),
            view.leadingAnchor.constraint(equalTo: contentHost.leadingAnchor, constant: 22),
            view.trailingAnchor.constraint(equalTo: contentHost.trailingAnchor, constant: -22),
            view.bottomAnchor.constraint(equalTo: contentHost.bottomAnchor, constant: -20)
        ])
        sectionViews[section] = view
        return view
    }

    private func buildGeneralSection() -> NSView {
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 14

        let header = NSTextField(labelWithString: "通用与界面显示")
        header.font = NSFont.systemFont(ofSize: 16, weight: .semibold)
        stack.addArrangedSubview(header)

        let uiCard = makeCard()
        let uiStack = NSStackView()
        uiStack.orientation = .vertical
        uiStack.alignment = .leading
        uiStack.spacing = 10

        let defaults = UserDefaults.standard
        let showPill = defaults.object(forKey: "PDMShowResourcePill") as? Bool ?? true
        let showTimeline = defaults.object(forKey: "PDMShowBottomTimeline") as? Bool ?? true

        showResourcePillSwitch.state = showPill ? .on : .off
        showResourcePillSwitch.target = self
        showResourcePillSwitch.action = #selector(handleGeneralSwitchChanged)

        showBottomTimelineSwitch.state = showTimeline ? .on : .off
        showBottomTimelineSwitch.target = self
        showBottomTimelineSwitch.action = #selector(handleGeneralSwitchChanged)

        uiStack.addArrangedSubview(makeToggleRow(
            title: "标题栏显示轻量资源监控胶囊",
            subtitle: "实时展示 CPU、内存、磁盘占用与本月云端模型费用",
            toggle: showResourcePillSwitch
        ))
        uiStack.addArrangedSubview(makeToggleRow(
            title: "检索页底部展示「全部记忆时间线」",
            subtitle: "关闭后检索结果预览区将获得更大纵向空间，随时可在此重新开启",
            toggle: showBottomTimelineSwitch
        ))
        embed(uiStack, in: uiCard)
        stack.addArrangedSubview(uiCard)
        uiCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 路径与存储卡片
        let pathCard = makeCard()
        let pathStack = NSStackView()
        pathStack.orientation = .vertical
        pathStack.alignment = .leading
        pathStack.spacing = 8

        let pathTitle = NSTextField(labelWithString: "本地数据与证据目录")
        pathTitle.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
        dbPathLabel.stringValue = bridgeConfig.databasePath
        dbPathLabel.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        dbPathLabel.textColor = .secondaryLabelColor
        dbPathLabel.lineBreakMode = .byTruncatingMiddle

        let btnRow = NSStackView()
        btnRow.orientation = .horizontal
        btnRow.spacing = 8
        let openDirBtn = NSButton(title: "在访达中打开证据目录", target: self, action: #selector(handleOpenEvidenceDirClicked))
        stylePillButton(openDirBtn)
        let editPathBtn = NSButton(title: "调整数据库/引擎路径…", target: self, action: #selector(handleOpenPathConfigClicked))
        stylePillButton(editPathBtn)
        btnRow.addArrangedSubview(openDirBtn)
        btnRow.addArrangedSubview(editPathBtn)

        pathStack.addArrangedSubview(pathTitle)
        pathStack.addArrangedSubview(dbPathLabel)
        pathStack.addArrangedSubview(btnRow)
        embed(pathStack, in: pathCard)
        stack.addArrangedSubview(pathCard)
        pathCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .vertical)
        stack.addArrangedSubview(spacer)
        return stack
    }

    private func buildCloudPolicySection() -> NSView {
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 14

        let header = NSTextField(labelWithString: "云归档校验与释放策略")
        header.font = NSFont.systemFont(ofSize: 16, weight: .semibold)
        stack.addArrangedSubview(header)

        let card = makeCard()
        let cStack = NSStackView()
        cStack.orientation = .vertical
        cStack.alignment = .leading
        cStack.spacing = 12

        autoVerifySwitch.state = .on
        autoVerifySwitch.target = self
        autoVerifySwitch.action = #selector(handleCloudPolicyChanged)

        allowUnverifiedReleaseSwitch.state = .off
        allowUnverifiedReleaseSwitch.target = self
        allowUnverifiedReleaseSwitch.action = #selector(handleCloudPolicyChanged)

        cStack.addArrangedSubview(makeToggleRow(
            title: "上传完成后自动执行云端回读校验（推荐开启）",
            subtitle: "每次云归档上传完毕后自动在后台逐云回读验证完整性并打 ✓，省去手动点校验",
            toggle: autoVerifySwitch
        ))
        cStack.addArrangedSubview(makeToggleRow(
            title: "允许跳过回读校验直接释放本地热副本（极速模式）",
            subtitle: "默认关闭以防云端副本损坏导致数据丢失；若急需快速腾空间可开启，点击释放时仍会有二次确认",
            toggle: allowUnverifiedReleaseSwitch
        ))

        cloudPolicyStatusLabel.font = NSFont.systemFont(ofSize: 12)
        cloudPolicyStatusLabel.textColor = .secondaryLabelColor
        cloudPolicyStatusLabel.stringValue = "正在加载云归档策略…"
        cStack.addArrangedSubview(cloudPolicyStatusLabel)

        embed(cStack, in: card)
        stack.addArrangedSubview(card)
        card.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .vertical)
        stack.addArrangedSubview(spacer)
        return stack
    }

    private func buildPermissionsAboutSection() -> NSView {
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 14

        let header = NSTextField(labelWithString: "系统权限与版本信息")
        header.font = NSFont.systemFont(ofSize: 16, weight: .semibold)
        stack.addArrangedSubview(header)

        let permCard = makeCard()
        let pStack = NSStackView()
        pStack.orientation = .vertical
        pStack.alignment = .leading
        pStack.spacing = 10

        fullDiskStatusLabel.font = NSFont.systemFont(ofSize: 12.5, weight: .medium)
        accessibilityStatusLabel.font = NSFont.systemFont(ofSize: 12.5, weight: .medium)
        let tip = NSTextField(wrappingLabelWithString: "说明：「完全磁盘访问权限」与「辅助功能权限」是 macOS 两个独立的开关——前者用于免弹窗读取桌面/文稿与浏览器历史，后者用于记录窗口具体文档与网页标题。若刚升级过签名证书，在「辅助功能」中先点「-」移除旧项再点「+」重加即可永久生效。")
        tip.font = NSFont.systemFont(ofSize: 12)
        tip.textColor = .secondaryLabelColor

        let btnRow = NSStackView()
        btnRow.orientation = .horizontal
        btnRow.spacing = 8
        let fdaBtn = NSButton(title: "打开完全磁盘访问设置", target: self, action: #selector(handleOpenFullDiskAccess))
        stylePillButton(fdaBtn)
        let accBtn = NSButton(title: "打开辅助功能设置", target: self, action: #selector(handleOpenAccessibility))
        stylePillButton(accBtn)
        let refreshBtn = NSButton(title: "刷新状态", target: self, action: #selector(handleRefreshPermStatus))
        stylePillButton(refreshBtn)
        for button in [fdaBtn, accBtn, refreshBtn] where !secondaryButtons.contains(where: { $0 === button }) {
            secondaryButtons.append(button)
        }
        btnRow.addArrangedSubview(fdaBtn)
        btnRow.addArrangedSubview(accBtn)
        btnRow.addArrangedSubview(refreshBtn)

        pStack.addArrangedSubview(fullDiskStatusLabel)
        pStack.addArrangedSubview(accessibilityStatusLabel)
        pStack.addArrangedSubview(tip)
        pStack.addArrangedSubview(btnRow)
        embed(pStack, in: permCard)
        stack.addArrangedSubview(permCard)
        permCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        let aboutCard = makeCard()
        let aStack = NSStackView()
        aStack.orientation = .vertical
        aStack.alignment = .leading
        aStack.spacing = 6
        let appTitle = NSTextField(labelWithString: "个人数字记忆 · v\(SearchWindowController.appVersionString)")
        appTitle.font = NSFont.systemFont(ofSize: 14, weight: .semibold)
        let aboutDesc = NSTextField(wrappingLabelWithString: "本地优先、隐私可控、极低占用的 macOS 个人数字记忆系统（Swift 原生 AppKit + 自包含 Python 3.12 引擎）。\nAPI Key 与网盘凭据均采用 0600 本机独立受保护文件存储，绝不入库、绝不上传。")
        aboutDesc.font = NSFont.systemFont(ofSize: 12)
        aboutDesc.textColor = .secondaryLabelColor
        aStack.addArrangedSubview(appTitle)
        aStack.addArrangedSubview(aboutDesc)
        embed(aStack, in: aboutCard)
        stack.addArrangedSubview(aboutCard)
        aboutCard.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .vertical)
        stack.addArrangedSubview(spacer)
        return stack
    }

    // MARK: - 切换与数据加载

    private func selectSection(_ section: Section) {
        currentSection = section
        let targetView = getOrBuildSectionView(for: section)
        let accent = StudioStyle.shared.accent
        for (sec, btn) in sidebarButtons {
            let active = (sec == section)
            btn.state = active ? .on : .off
            btn.updateAppearance(active: active, accent: accent)
        }
        for (_, view) in sectionViews {
            view.isHidden = (view !== targetView)
        }
        for button in secondaryButtons {
            applySecondaryButtonStyle(button)
        }
        refreshSecondaryButtons(in: targetView)
        switch section {
        case .sources:
            importSettingsView.reloadFromBackend()
        case .models:
            modelBudgetSettingsView.reloadFromBackend()
        case .cloudPolicy:
            reloadCloudPolicy()
        case .mcp:
            mcpSettingsView.reloadFromBackend()
        case .permissions:
            refreshPermissionStatus()
        case .appearance:
            break
        case .general:
            dbPathLabel.stringValue = bridgeConfig.databasePath
        }
    }

    private func reloadCloudPolicy() {
        let backend = PythonBridgeBackend(config: bridgeConfig)
        policyRevision += 1
        let revision = policyRevision
        policyQueue.async { [weak self] in
            let resp = backend.getCloudArchiveConfig()
            DispatchQueue.main.async {
                guard let self, self.policyRevision == revision else { return }
                if resp.ok {
                    self.currentCloudConfig = resp.config
                    self.autoVerifySwitch.state = resp.config.autoVerifyAfterUpload ? .on : .off
                    self.allowUnverifiedReleaseSwitch.state = resp.config.allowUnverifiedRelease ? .on : .off
                    self.cloudPolicyStatusLabel.textColor = .secondaryLabelColor
                    self.cloudPolicyStatusLabel.stringValue = resp.config.allowUnverifiedRelease
                        ? "当前模式：极速模式（已允许跳过回读校验直接释放热副本）"
                        : "当前模式：安全模式（释放热副本前必须至少有 1 家云盘校验通过）"
                } else {
                    self.cloudPolicyStatusLabel.textColor = .systemRed
                    self.cloudPolicyStatusLabel.stringValue = "加载云归档策略失败：\(resp.error ?? "未知错误")"
                }
            }
        }
    }

    private static func checkFullDiskAccessGranted() -> Bool {
        let probePaths = [
            NSHomeDirectory() + "/Library/Safari/History.db",
            NSHomeDirectory() + "/Library/Safari/CloudTabs.db",
            NSHomeDirectory() + "/Library/Application Support/com.apple.TCC/TCC.db",
            "/Library/Application Support/com.apple.TCC/TCC.db"
        ]
        for path in probePaths {
            if FileManager.default.isReadableFile(atPath: path) {
                return true
            }
        }
        return false
    }

    private func refreshPermissionStatus() {
        fullDiskStatusLabel.stringValue = "正在检测完全磁盘访问权限…"
        fullDiskStatusLabel.textColor = .secondaryLabelColor
        accessibilityStatusLabel.stringValue = "正在检测辅助功能权限…"
        accessibilityStatusLabel.textColor = .secondaryLabelColor

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let fda = Self.checkFullDiskAccessGranted()
            let trusted = WindowActivityMonitor.isAccessibilityTrusted
            DispatchQueue.main.async {
                guard let self else { return }
                self.fullDiskStatusLabel.stringValue = fda
                    ? "✅ 完全磁盘访问权限：已授权（免弹窗读取桌面/文稿与浏览器历史）"
                    : "⚠️ 完全磁盘访问权限：未授权（建议点击下方按钮开启，避免反复弹窗）"
                self.fullDiskStatusLabel.textColor = fda ? .systemGreen : .systemOrange

                self.accessibilityStatusLabel.stringValue = trusted
                    ? "✅ 辅助功能权限：已授权（可记录窗口具体文档与网页标题）"
                    : "⚠️ 辅助功能权限：未授权（与完全磁盘访问是两个独立开关，需在「辅助功能」中单独开启）"
                self.accessibilityStatusLabel.textColor = trusted ? .systemGreen : .systemOrange
            }
        }
    }

    // MARK: - 交互事件

    @objc private func handleSidebarButtonClicked(_ sender: NSButton) {
        if let sec = Section(rawValue: sender.tag) {
            selectSection(sec)
        }
    }

    @objc private func handleGeneralSwitchChanged() {
        let showPill = (showResourcePillSwitch.state == .on)
        let showTimeline = (showBottomTimelineSwitch.state == .on)
        UserDefaults.standard.set(showPill, forKey: "PDMShowResourcePill")
        UserDefaults.standard.set(showTimeline, forKey: "PDMShowBottomTimeline")
        onShowResourcePillChanged?(showPill)
        onShowBottomTimelineChanged?(showTimeline)
    }

    @objc private func handleCloudPolicyChanged() {
        currentCloudConfig.autoVerifyAfterUpload = (autoVerifySwitch.state == .on)
        currentCloudConfig.allowUnverifiedRelease = (allowUnverifiedReleaseSwitch.state == .on)
        let snapshot = currentCloudConfig
        let backend = PythonBridgeBackend(config: bridgeConfig)
        cloudPolicyStatusLabel.textColor = .systemBlue
        cloudPolicyStatusLabel.stringValue = "正在保存云归档策略…"
        policyRevision += 1
        let revision = policyRevision
        policyQueue.async { [weak self] in
            let resp = backend.saveCloudArchiveConfig(snapshot, policyOnly: true)
            DispatchQueue.main.async {
                guard let self, self.policyRevision == revision else { return }
                if resp.ok {
                    self.currentCloudConfig = resp.config
                    self.autoVerifySwitch.state = resp.config.autoVerifyAfterUpload ? .on : .off
                    self.allowUnverifiedReleaseSwitch.state = resp.config.allowUnverifiedRelease ? .on : .off
                    self.cloudPolicyStatusLabel.textColor = .systemGreen
                    self.cloudPolicyStatusLabel.stringValue = resp.config.allowUnverifiedRelease
                        ? "✓ 已保存：极速模式已开启（允许跳过校验直接释放热副本）"
                        : "✓ 已保存：安全模式已生效（必须校验通过才允许释放热副本）"
                    self.onCloudPolicyChanged?(resp.config.autoVerifyAfterUpload, resp.config.allowUnverifiedRelease)
                } else {
                    self.cloudPolicyStatusLabel.textColor = .systemRed
                    self.cloudPolicyStatusLabel.stringValue = "保存失败：\(resp.error ?? "未知错误")"
                }
            }
        }
    }

    @objc private func handleOpenEvidenceDirClicked() {
        onOpenEvidenceDir?()
    }

    @objc private func handleOpenPathConfigClicked() {
        onOpenPathConfig?()
    }

    @objc private func handleOpenFullDiskAccess() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles") {
            NSWorkspace.shared.open(url)
        }
    }

    @objc private func handleOpenAccessibility() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") {
            NSWorkspace.shared.open(url)
        }
    }

    @objc private func handleRefreshPermStatus() {
        refreshPermissionStatus()
    }

    // MARK: - 辅助布局

    private func makeCard() -> NSBox {
        let box = NSBox()
        box.boxType = .custom
        box.cornerRadius = PDMDesign.cardRadius
        box.borderWidth = 0.5
        box.borderColor = PDMDesign.line.withAlphaComponent(0.55)
        box.fillColor = PDMDesign.surface
        box.contentViewMargins = NSSize(width: 18, height: 14)
        box.translatesAutoresizingMaskIntoConstraints = false
        return box
    }

    private func embed(_ view: NSView, in box: NSBox) {
        view.translatesAutoresizingMaskIntoConstraints = false
        guard let content = box.contentView else { return }
        content.addSubview(view)
        NSLayoutConstraint.activate([
            view.topAnchor.constraint(equalTo: content.topAnchor),
            view.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            view.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            view.bottomAnchor.constraint(equalTo: content.bottomAnchor)
        ])
    }

    private func stylePillButton(_ button: NSButton, emphasis: Bool = false) {
        button.bezelStyle = .rounded
        button.controlSize = .small
        button.font = NSFont.systemFont(ofSize: 11.5, weight: .medium)
        button.heightAnchor.constraint(greaterThanOrEqualToConstant: 28).isActive = true
        button.bezelColor = emphasis ? PDMDesign.accentTint : PDMDesign.mutedFill
        button.contentTintColor = emphasis ? NSColor.labelColor : NSColor.labelColor
        if !emphasis {
            if !secondaryButtons.contains(where: { $0 === button }) { secondaryButtons.append(button) }
            applySecondaryButtonStyle(button)
        }
    }

    private func makeToggleRow(title: String, subtitle: String, toggle: NSSwitch) -> NSView {
        let row = NSStackView()
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 12

        let textCol = NSStackView()
        textCol.orientation = .vertical
        textCol.alignment = .leading
        textCol.spacing = 2
        let tLbl = NSTextField(labelWithString: title)
        tLbl.font = NSFont.systemFont(ofSize: 13, weight: .medium)
        let sLbl = NSTextField(wrappingLabelWithString: subtitle)
        sLbl.font = NSFont.systemFont(ofSize: 11.5)
        sLbl.textColor = .secondaryLabelColor
        textCol.addArrangedSubview(tLbl)
        textCol.addArrangedSubview(sLbl)
        textCol.setContentHuggingPriority(.defaultLow, for: .horizontal)

        row.addArrangedSubview(textCol)
        row.addArrangedSubview(toggle)
        return row
    }
}

private final class SettingsSidebarButton: NSButton {
    private var isHovered = false
    private var isActive = false
    private var accentColor: NSColor = StudioStyle.shared.accent
    private var hoverArea: NSTrackingArea?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.cornerRadius = PDMDesign.navigationRadius
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    func updateAppearance(active: Bool, accent: NSColor) {
        self.isActive = active
        self.accentColor = accent
        applyVisuals()
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        applyVisuals()
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let hoverArea { removeTrackingArea(hoverArea) }
        let area = NSTrackingArea(
            rect: bounds,
            options: [.mouseEnteredAndExited, .activeInKeyWindow, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(area)
        hoverArea = area
    }

    override func mouseEntered(with event: NSEvent) {
        super.mouseEntered(with: event)
        isHovered = true
        applyVisuals()
    }

    override func mouseExited(with event: NSEvent) {
        super.mouseExited(with: event)
        isHovered = false
        applyVisuals()
    }

    private func applyVisuals() {
        let title = self.title
        let match = effectiveAppearance.bestMatch(from: [.aqua, .darkAqua])
        let activeAlpha: CGFloat = match == .darkAqua ? 0.24 : 0.14
        let hoverAlpha: CGFloat = match == .darkAqua ? 0.12 : 0.07
        let fill: NSColor
        if isActive {
            fill = accentColor.withAlphaComponent(activeAlpha)
        } else if isHovered {
            fill = accentColor.withAlphaComponent(hoverAlpha)
        } else {
            fill = .clear
        }
        let titleColor: NSColor = isActive ? accentColor : (isEnabled ? .labelColor : .tertiaryLabelColor)
        let paragraph = NSMutableParagraphStyle()
        paragraph.alignment = .left
        let titleFont = font ?? NSFont.systemFont(ofSize: NSFont.systemFontSize)
        effectiveAppearance.performAsCurrentDrawingAppearance {
            layer?.backgroundColor = fill.cgColor
            layer?.borderWidth = 0
            layer?.borderColor = nil
            attributedTitle = NSAttributedString(
                string: title,
                attributes: [.foregroundColor: titleColor, .font: titleFont, .paragraphStyle: paragraph]
            )
        }
        contentTintColor = isActive ? accentColor : .labelColor
    }
}
