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

    // 来源开关控件
    private let codexSwitch = NSSwitch()
    private let antigravitySwitch = NSSwitch()
    private let wechatSwitch = NSSwitch()
    private let dshSwitch = NSSwitch()
    private let claudeSwitch = NSSwitch()

    // 目录列表容器
    private let authorizedDirsStack = NSStackView()
    private let excludedDirsStack = NSStackView()

    // 操作与状态反馈控件
    private let importButton = NSButton(title: "立即增量导入", target: nil, action: nil)
    private let clearScopePopup = NSPopUpButton()
    private let clearButton = NSButton(title: "清除已导入记录...", target: nil, action: nil)
    private let statsSummaryLabel = NSTextField(wrappingLabelWithString: "")
    private let recordCountLabel = NSTextField(labelWithString: "")

    public var onDataMutated: (() -> Void)?

    public init(bridgeConfig: BridgeConfig) {
        self.bridgeConfig = bridgeConfig
        super.init(frame: .zero)
        setupUI()
        reloadFromBackend()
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
            let response = backend.listConfig()
            DispatchQueue.main.async {
                guard let self else { return }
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
            wrappingLabelWithString: "隐私边界：默认不授权任何目录，绝不自动扫描全盘或读取未授权路径。仅在您手动选择授权目录、开启对应来源开关并点击「立即增量导入」后，才以只读方式增量索引并排除指定目录。"
        )
        privacyLabel.font = NSFont.systemFont(ofSize: 12)
        privacyLabel.textColor = .labelColor
        embedSingleView(privacyLabel, in: privacyBanner)
        stack.addArrangedSubview(privacyBanner)
        privacyBanner.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true

        // 1. 来源开关卡片
        let sourcesCard = makeCardBox()
        let sourcesStack = makeSectionStack(title: "1. 数据来源开关", subtitle: "选择允许从授权目录中增量导入的来源格式")

        codexSwitch.target = self
        codexSwitch.action = #selector(handleSourceToggleChanged)

        antigravitySwitch.target = self
        antigravitySwitch.action = #selector(handleSourceToggleChanged)

        wechatSwitch.target = self
        wechatSwitch.action = #selector(handleSourceToggleChanged)

        dshSwitch.state = .off
        dshSwitch.isEnabled = false
        claudeSwitch.state = .off
        claudeSwitch.isEnabled = false

        sourcesStack.addArrangedSubview(makeSourceRow(name: "Codex", badge: "已支持 · 只读增量", control: codexSwitch, enabled: true))
        sourcesStack.addArrangedSubview(makeSourceRow(name: "Antigravity（反重力）", badge: "已支持 · 只读增量", control: antigravitySwitch, enabled: true))
        sourcesStack.addArrangedSubview(makeSourceRow(name: "微信导出记录（只读）", badge: "已支持 · pdf/docx/xlsx/pptx/md/txt/json/csv 脱敏导入", control: wechatSwitch, enabled: true))
        sourcesStack.addArrangedSubview(makeSourceRow(name: "DSH", badge: "即将支持", control: dshSwitch, enabled: false))
        sourcesStack.addArrangedSubview(makeSourceRow(name: "Claude Code", badge: "即将支持", control: claudeSwitch, enabled: false))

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
        addAuthButton.bezelStyle = .rounded

        let detectStandardButton = NSButton(
            title: "检测并添加本机 Codex / 反重力目录",
            target: self,
            action: #selector(handleDetectStandardToolDirs)
        )
        detectStandardButton.bezelStyle = .rounded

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
        addExcludeButton.bezelStyle = .rounded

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

        importButton.bezelStyle = .rounded
        importButton.contentTintColor = .controlAccentColor
        importButton.target = self
        importButton.action = #selector(handleImportNow)

        let clearLabel = NSTextField(labelWithString: "清除范围：")
        clearLabel.font = NSFont.systemFont(ofSize: 12)
        clearLabel.textColor = .secondaryLabelColor

        clearScopePopup.addItems(withTitles: ["全部来源", "Codex", "Antigravity（反重力）"])
        clearScopePopup.controlSize = .regular

        clearButton.bezelStyle = .rounded
        clearButton.contentTintColor = .systemRed
        clearButton.target = self
        clearButton.action = #selector(handleClearRecordsClicked)

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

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

    private func makeCardBox(fillColor: NSColor = NSColor.controlBackgroundColor) -> NSBox {
        let box = NSBox()
        box.boxType = .custom
        box.cornerRadius = 10
        box.borderWidth = 1
        box.borderColor = NSColor.separatorColor
        box.fillColor = fillColor
        box.contentViewMargins = NSSize(width: 12, height: 10)
        return box
    }

    private func makeSectionStack(title: String, subtitle: String) -> NSStackView {
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8

        let headerRow = NSStackView()
        headerRow.orientation = .horizontal
        headerRow.alignment = .firstBaseline
        headerRow.spacing = 8

        let titleLbl = NSTextField(labelWithString: title)
        titleLbl.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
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

    // MARK: - 状态渲染

    private func renderState() {
        codexSwitch.state = (settings.sources["codex"]?.enabled ?? false) ? .on : .off
        antigravitySwitch.state = (settings.sources["antigravity"]?.enabled ?? false) ? .on : .off
        wechatSwitch.state = (settings.sources["wechat"]?.enabled ?? false) ? .on : .off
        dshSwitch.state = .off
        dshSwitch.isEnabled = false
        claudeSwitch.state = .off
        claudeSwitch.isEnabled = false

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
        let codexCnt = recordCounts["Codex"] ?? 0
        let agyCnt = recordCounts["Antigravity"] ?? 0
        let wechatCnt = recordCounts["wechat"] ?? recordCounts["WeChat"] ?? 0
        recordCountLabel.stringValue = "当前本地库索引统计：共 \(total) 条（Codex: \(codexCnt) · Antigravity: \(agyCnt) · 微信导出: \(wechatCnt)）"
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
            removeBtn.bezelStyle = .rounded
            removeBtn.controlSize = .small
            removeBtn.identifier = NSUserInterfaceItemIdentifier(dirPath)

            row.addArrangedSubview(pathLbl)
            row.addArrangedSubview(removeBtn)
            stack.addArrangedSubview(row)
            row.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        }
    }

    private func persistSettings(notice: String? = nil) {
        let backend = PythonBridgeBackend(config: bridgeConfig)
        let snapshot = settings
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let response = backend.saveConfig(snapshot)
            DispatchQueue.main.async {
                guard let self else { return }
                if response.ok {
                    self.settings = response.config
                    self.recordCounts = response.recordCounts
                    self.renderState()
                    if let notice {
                        self.statsSummaryLabel.textColor = .labelColor
                        self.statsSummaryLabel.stringValue = notice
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

        persistSettings(notice: "已保存来源开关设置。")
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
            ("Antigravity 应用支持目录 (~/Library/Application Support/Antigravity)", "Library/Application Support/Antigravity")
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
        settings.authorizedDirs.removeAll { $0 == target }
        persistSettings(notice: "已移除授权目录：\(target)")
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
                        if result.message.contains("扫描 0 个文件") || result.message.contains("未开启") || result.message.contains("尚未选择") {
                            self.statsSummaryLabel.stringValue = result.message
                        } else {
                            self.statsSummaryLabel.stringValue = "扫描 0 个文件：当前仅启用 Codex (.jsonl) / Antigravity (.jsonl/.md)，所选目录中未发现匹配格式文件；普通 Word/PDF/Excel 将在后续版本支持。"
                        }
                    } else {
                        self.statsSummaryLabel.textColor = .systemGreen
                        self.statsSummaryLabel.stringValue = "\(result.message)（新增 \(result.inserted) · 跳过/重复 \(result.skipped) · 排除 \(result.excluded)）"
                    }
                    self.onDataMutated?()
                } else {
                    self.statsSummaryLabel.textColor = .systemRed
                    self.statsSummaryLabel.stringValue = "增量导入失败：\(result.error ?? result.message)"
                }
            }
        }
    }

    @objc private func handleClearRecordsClicked() {
        let selectedIndex = clearScopePopup.indexOfSelectedItem
        let scopeValue: String
        let scopeTitle: String
        switch selectedIndex {
        case 1:
            scopeValue = "Codex"
            scopeTitle = "Codex 来源"
        case 2:
            scopeValue = "Antigravity"
            scopeTitle = "Antigravity（反重力）来源"
        default:
            scopeValue = "all"
            scopeTitle = "全部来源"
        }

        let alert = NSAlert()
        alert.messageText = "确认清除「\(scopeTitle)」的已导入记录？"
        alert.informativeText = "此操作将从本地 SQLite 索引库中删除「\(scopeTitle)」的已导入记录及导入游标，绝不会修改或删除您硬盘上的原始导出文件。"
        alert.alertStyle = .warning
        alert.addButton(withTitle: "确认清除")
        alert.addButton(withTitle: "取消")

        guard alert.runModal() == .alertFirstButtonReturn else { return }

        clearButton.isEnabled = false
        statsSummaryLabel.textColor = .secondaryLabelColor
        statsSummaryLabel.stringValue = "正在清除「\(scopeTitle)」索引记录..."

        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let res = backend.clearRecords(source: scopeValue)
            let updatedConfig = backend.listConfig()
            DispatchQueue.main.async {
                guard let self else { return }
                self.clearButton.isEnabled = true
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
