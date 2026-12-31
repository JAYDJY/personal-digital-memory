import AppKit
import Foundation

/// M7-3 极简浮动 `NSPanel` 快速手记窗：
/// - 支持可选项目名、可选标题与多行正文输入；
/// - 支持 `⌘↩` 快捷键秒存、`Esc` 关闭；
/// - 提交通过 `onSubmit: ((String, String, String) -> Void)?`（`(project, title, content)`）回调给调用方落库。
public final class QuickNotePanelController: NSWindowController, NSTextFieldDelegate, NSTextViewDelegate {
    /// 回调参数：`(project, title, content)`
    public var onSubmit: ((String, String, String) -> Void)?

    private let projectField = NSTextField()
    private let titleField = NSTextField()
    private let contentScrollView = NSScrollView()
    private let contentTextView = QuickNoteInputTextView()
    private let hintLabel = NSTextField(labelWithString: "⌘↩ 快速保存 · Esc 取消")
    private let errorLabel = NSTextField(labelWithString: "")
    private let cancelButton = NSButton(title: "取消", target: nil, action: nil)
    private let saveButton = NSButton(title: "保存手记 (⌘↩)", target: nil, action: nil)

    public init() {
        let panel = QuickNotePanel(
            contentRect: NSRect(x: 0, y: 0, width: 480, height: 340),
            styleMask: [.titled, .closable, .resizable],
            backing: .buffered,
            defer: false
        )
        panel.title = "一键快速手记"
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.minSize = NSSize(width: 400, height: 280)
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.center()

        super.init(window: panel)
        panel.onCancelShortcut = { [weak self] in
            self?.closePanel()
        }
        panel.onSubmitShortcut = { [weak self] in
            self?.submitNote()
        }
        setupUI(in: panel)
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    /// 弹出并聚焦快速手记窗
    public func showPanel(defaultProject: String? = nil, defaultTitle: String? = nil, initialContent: String? = nil) {
        window?.appearance = StudioStyle.shared.appearance
        saveButton.bezelColor = StudioStyle.shared.accent
        if let project = defaultProject, !project.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            projectField.stringValue = project.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        if let title = defaultTitle {
            titleField.stringValue = title
        }
        if let initial = initialContent {
            contentTextView.string = initial
        }
        errorLabel.stringValue = ""
        updateCharCountHint()

        guard let panel = window else { return }
        if !panel.isVisible {
            panel.center()
        }
        NSApp.activate(ignoringOtherApps: true)
        panel.makeKeyAndOrderFront(nil)
        panel.makeFirstResponder(contentTextView)
    }

    public func closePanel() {
        window?.orderOut(nil)
    }

    public func resetFields() {
        projectField.stringValue = ""
        titleField.stringValue = ""
        contentTextView.string = ""
        errorLabel.stringValue = ""
        updateCharCountHint()
    }

    // MARK: - UI 构建

    private func setupUI(in panel: NSPanel) {
        let container = NSView()
        container.translatesAutoresizingMaskIntoConstraints = false
        panel.contentView = container

        let headerLabel = NSTextField(labelWithString: "记一条过程手记 / 灵感 / 决策备忘")
        headerLabel.font = NSFont.systemFont(ofSize: 13.5, weight: .semibold)
        headerLabel.translatesAutoresizingMaskIntoConstraints = false

        let metaRow = NSStackView()
        metaRow.orientation = .horizontal
        metaRow.alignment = .centerY
        metaRow.spacing = 8
        metaRow.distribution = .fillEqually
        metaRow.translatesAutoresizingMaskIntoConstraints = false

        projectField.placeholderString = "项目名（可选，默认未分类）"
        projectField.font = NSFont.systemFont(ofSize: 12)
        projectField.bezelStyle = .roundedBezel
        projectField.delegate = self

        titleField.placeholderString = "标题（可选，留空取正文首行）"
        titleField.font = NSFont.systemFont(ofSize: 12)
        titleField.bezelStyle = .roundedBezel
        titleField.delegate = self

        metaRow.addArrangedSubview(projectField)
        metaRow.addArrangedSubview(titleField)

        contentScrollView.hasVerticalScroller = true
        contentScrollView.hasHorizontalScroller = false
        contentScrollView.borderType = .bezelBorder
        contentScrollView.autohidesScrollers = true
        contentScrollView.translatesAutoresizingMaskIntoConstraints = false

        contentTextView.isRichText = false
        contentTextView.isAutomaticQuoteSubstitutionEnabled = false
        contentTextView.isAutomaticDashSubstitutionEnabled = false
        contentTextView.font = NSFont.systemFont(ofSize: 13)
        contentTextView.textContainerInset = NSSize(width: 8, height: 8)
        contentTextView.isVerticallyResizable = true
        contentTextView.isHorizontallyResizable = false
        contentTextView.autoresizingMask = [.width]
        contentTextView.textContainer?.widthTracksTextView = true
        contentTextView.delegate = self
        contentTextView.onSubmitShortcut = { [weak self] in
            self?.submitNote()
        }
        contentTextView.onCancelShortcut = { [weak self] in
            self?.closePanel()
        }
        contentScrollView.documentView = contentTextView

        hintLabel.font = NSFont.systemFont(ofSize: 11)
        hintLabel.textColor = .secondaryLabelColor
        hintLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)

        errorLabel.font = NSFont.systemFont(ofSize: 11, weight: .medium)
        errorLabel.textColor = .systemRed
        errorLabel.setContentHuggingPriority(.defaultHigh, for: .horizontal)

        cancelButton.bezelStyle = .rounded
        cancelButton.keyEquivalent = "\u{1b}"
        cancelButton.target = self
        cancelButton.action = #selector(handleCancelClicked)

        saveButton.bezelStyle = .rounded
        saveButton.keyEquivalent = "\r"
        saveButton.keyEquivalentModifierMask = [.command]
        saveButton.target = self
        saveButton.action = #selector(handleSaveClicked)

        let footerRow = NSStackView(views: [hintLabel, errorLabel, cancelButton, saveButton])
        footerRow.orientation = .horizontal
        footerRow.alignment = .centerY
        footerRow.spacing = 8
        footerRow.translatesAutoresizingMaskIntoConstraints = false

        container.addSubview(headerLabel)
        container.addSubview(metaRow)
        container.addSubview(contentScrollView)
        container.addSubview(footerRow)

        NSLayoutConstraint.activate([
            headerLabel.topAnchor.constraint(equalTo: container.topAnchor, constant: 14),
            headerLabel.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 16),
            headerLabel.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -16),

            metaRow.topAnchor.constraint(equalTo: headerLabel.bottomAnchor, constant: 10),
            metaRow.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 16),
            metaRow.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -16),

            contentScrollView.topAnchor.constraint(equalTo: metaRow.bottomAnchor, constant: 10),
            contentScrollView.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 16),
            contentScrollView.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -16),
            contentScrollView.bottomAnchor.constraint(equalTo: footerRow.topAnchor, constant: -12),
            contentScrollView.heightAnchor.constraint(greaterThanOrEqualToConstant: 140),

            footerRow.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 16),
            footerRow.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -16),
            footerRow.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -14)
        ])
    }

    // MARK: - 交互与校验

    public func textDidChange(_ notification: Notification) {
        if !errorLabel.stringValue.isEmpty {
            errorLabel.stringValue = ""
        }
        updateCharCountHint()
    }

    public func control(_ control: NSControl, textView: NSTextView, doCommandBy commandSelector: Selector) -> Bool {
        if commandSelector == #selector(NSResponder.cancelOperation(_:)) {
            closePanel()
            return true
        }
        return false
    }

    @objc private func handleCancelClicked() {
        closePanel()
    }

    @objc private func handleSaveClicked() {
        submitNote()
    }

    private func updateCharCountHint() {
        let count = contentTextView.string.trimmingCharacters(in: .whitespacesAndNewlines).count
        hintLabel.stringValue = count > 0
            ? "已输入 \(count) 字 · ⌘↩ 保存 · Esc 取消"
            : "⌘↩ 快速保存 · Esc 取消"
    }

    private func submitNote() {
        let content = contentTextView.string.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !content.isEmpty else {
            errorLabel.stringValue = "请先输入正文内容"
            window?.makeFirstResponder(contentTextView)
            return
        }

        let project = projectField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let rawTitle = titleField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedTitle: String
        if !rawTitle.isEmpty {
            resolvedTitle = rawTitle
        } else {
            let firstLine = content.components(separatedBy: .newlines).first ?? content
            resolvedTitle = String(firstLine.trimmingCharacters(in: .whitespaces).prefix(48))
        }

        onSubmit?(project, resolvedTitle, content)
        titleField.stringValue = ""
        contentTextView.string = ""
        errorLabel.stringValue = ""
        updateCharCountHint()
        closePanel()
    }
}

// MARK: - 支持 ⌘↩ 与 Esc 快捷键的面板与文本视图

private final class QuickNotePanel: NSPanel {
    var onSubmitShortcut: (() -> Void)?
    var onCancelShortcut: (() -> Void)?

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if flags.contains(.command), (event.keyCode == 36 || event.keyCode == 76) {
            onSubmitShortcut?()
            return true
        }
        if event.keyCode == 53 {
            onCancelShortcut?()
            return true
        }
        return super.performKeyEquivalent(with: event)
    }

    override func cancelOperation(_ sender: Any?) {
        onCancelShortcut?()
    }
}

private final class QuickNoteInputTextView: NSTextView {
    var onSubmitShortcut: (() -> Void)?
    var onCancelShortcut: (() -> Void)?

    override func keyDown(with event: NSEvent) {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if flags.contains(.command), (event.keyCode == 36 || event.keyCode == 76) {
            onSubmitShortcut?()
            return
        }
        if event.keyCode == 53 {
            onCancelShortcut?()
            return
        }
        super.keyDown(with: event)
    }
}
