import AppKit
import Foundation
import WebKit

/// GitHub 风格「预览 / 源码」双模式 Markdown 渲染视图（纯系统 WebKit + AppKit，零外部依赖、100% 离线）：
/// - 默认处于「预览」模式：将标题、段落、GFM 表格、列表、引用块、代码块与 [E1] 证据编号渲染成简洁优雅的文档排版
/// - 支持一键切换到「源码」模式查看/复制原始纯文本，对标 GitHub README 预览体验
/// - 严格拦截任何外网导航，仅渲染本地 HTML 字符串，自适应 macOS 浅色/深色外观
public final class MarkdownPreviewView: NSView, WKNavigationDelegate {
    private let webView: WKWebView
    private let rawScrollView = NSScrollView()
    private let rawTextView = NSTextView()
    private var currentMarkdown: String = ""
    private var currentThinking: String?
    private var currentThinkingTitle: String?
    private var currentThinkingExpanded = false
    private var themeObserver: NSObjectProtocol?

    public private(set) var isPreviewMode: Bool = true

    public override init(frame frameRect: NSRect) {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        cfg.preferences.javaScriptCanOpenWindowsAutomatically = false
        self.webView = WKWebView(frame: .zero, configuration: cfg)
        super.init(frame: frameRect)
        setupViews()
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

    private func setupViews() {
        wantsLayer = true
        layer?.cornerRadius = PDMDesign.cardRadius
        layer?.borderWidth = 0.8
        layer?.shadowOpacity = 1
        layer?.shadowRadius = 12
        layer?.shadowOffset = CGSize(width: 0, height: 3)
        layer?.masksToBounds = false

        webView.navigationDelegate = self
        webView.setValue(false, forKey: "drawsBackground")
        webView.wantsLayer = true
        webView.layer?.cornerRadius = PDMDesign.cardRadius
        webView.layer?.masksToBounds = true
        webView.translatesAutoresizingMaskIntoConstraints = false
        addSubview(webView)

        rawScrollView.hasVerticalScroller = true
        rawScrollView.borderType = .noBorder
        rawScrollView.drawsBackground = true
        rawScrollView.translatesAutoresizingMaskIntoConstraints = false
        rawScrollView.isHidden = true

        rawTextView.isEditable = false
        rawTextView.isSelectable = true
        rawTextView.isRichText = false
        rawTextView.font = NSFont.monospacedSystemFont(ofSize: 12.5, weight: .regular)
        rawTextView.textContainerInset = NSSize(width: 22, height: 18)
        rawTextView.isVerticallyResizable = true
        rawTextView.isHorizontallyResizable = false
        rawTextView.autoresizingMask = [.width]
        rawTextView.textContainer?.widthTracksTextView = true
        rawScrollView.documentView = rawTextView
        rawScrollView.wantsLayer = true
        rawScrollView.layer?.cornerRadius = PDMDesign.cardRadius
        rawScrollView.layer?.masksToBounds = true
        addSubview(rawScrollView)

        NSLayoutConstraint.activate([
            webView.topAnchor.constraint(equalTo: topAnchor),
            webView.leadingAnchor.constraint(equalTo: leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: trailingAnchor),
            webView.bottomAnchor.constraint(equalTo: bottomAnchor),

            rawScrollView.topAnchor.constraint(equalTo: topAnchor),
            rawScrollView.leadingAnchor.constraint(equalTo: leadingAnchor),
            rawScrollView.trailingAnchor.constraint(equalTo: trailingAnchor),
            rawScrollView.bottomAnchor.constraint(equalTo: bottomAnchor)
        ])
    }

    /// 在当前外观中重新解析 AppKit 动态色，并用相同令牌重载 WebKit HTML。
    /// 这样系统深浅色、应用主题色和源码视图可以同步切换。
    func applyThemeAndAppearance() {
        effectiveAppearance.performAsCurrentDrawingAppearance {
            wantsLayer = true
            layer?.backgroundColor = PDMDesign.surface.cgColor
            layer?.borderColor = PDMDesign.line.cgColor
            layer?.shadowColor = PDMDesign.cardShadow.cgColor

            webView.wantsLayer = true
            webView.layer?.backgroundColor = PDMDesign.surface.cgColor
            webView.layer?.borderColor = PDMDesign.line.cgColor
            rawScrollView.backgroundColor = PDMDesign.surface
            rawScrollView.layer?.backgroundColor = PDMDesign.surface.cgColor
            rawScrollView.contentView.backgroundColor = PDMDesign.surface
            rawScrollView.contentView.layer?.backgroundColor = PDMDesign.surface.cgColor
            rawTextView.backgroundColor = PDMDesign.surface
            rawTextView.textColor = .labelColor

            if !currentMarkdown.isEmpty {
                webView.loadHTMLString(renderCurrentHTML(), baseURL: nil)
            }
        }
    }

    public func setMarkdown(
        _ markdown: String,
        thinking: String? = nil,
        thinkingTitle: String? = nil,
        thinkingExpanded: Bool = false
    ) {
        currentMarkdown = markdown
        currentThinking = thinking
        currentThinkingTitle = thinkingTitle
        currentThinkingExpanded = thinkingExpanded
        rawTextView.string = markdown
        webView.loadHTMLString(renderCurrentHTML(), baseURL: nil)
    }

    public var markdownString: String {
        currentMarkdown
    }

    private func renderCurrentHTML() -> String {
        var html = ""
        effectiveAppearance.performAsCurrentDrawingAppearance {
            html = Self.renderGitHubHTML(
                markdown: currentMarkdown,
                thinking: currentThinking,
                thinkingTitle: currentThinkingTitle,
                thinkingExpanded: currentThinkingExpanded,
                foregroundCSS: Self.cssColor(.labelColor),
                mutedForegroundCSS: Self.cssColor(.secondaryLabelColor),
                accentCSS: Self.cssColor(PDMDesign.accentTint),
                backgroundCSS: Self.cssColor(PDMDesign.surface),
                subtleBackgroundCSS: Self.cssColor(PDMDesign.mutedFill),
                borderCSS: Self.cssColor(PDMDesign.line),
                accentBackgroundCSS: Self.cssColor(PDMDesign.accentTint, alpha: 0.16),
                quoteBorderCSS: Self.cssColor(PDMDesign.accentTint, alpha: 0.48)
            )
        }
        return html
    }

    public func setPreviewMode(_ preview: Bool) {
        isPreviewMode = preview
        webView.isHidden = !preview
        rawScrollView.isHidden = preview
    }

    // 严禁任何外部网页跳转，点击链接一律交由系统默认浏览器或忽略，绝不静默联网加载远程资源
    public func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        if navigationAction.navigationType == .other {
            decisionHandler(.allow)
            return
        }
        decisionHandler(.cancel)
    }

    // MARK: - 纯 Swift 轻量 GFM（GitHub Flavored Markdown）转 HTML 渲染器

    public static func renderGitHubHTML(
        markdown: String,
        thinking: String? = nil,
        thinkingTitle: String? = nil,
        thinkingExpanded: Bool = false,
        foregroundCSS: String = "#1d1d1f",
        mutedForegroundCSS: String = "#6e6e73",
        accentCSS: String = "#0071e3",
        backgroundCSS: String = "#ffffff",
        subtleBackgroundCSS: String = "#f4f5f8",
        borderCSS: String = "rgba(15, 23, 42, 0.10)",
        accentBackgroundCSS: String = "rgba(0, 113, 227, 0.10)",
        quoteBorderCSS: String = "rgba(0, 113, 227, 0.36)"
    ) -> String {
        var thinkingBlock = ""
        if let thinkRaw = thinking?.trimmingCharacters(in: .whitespacesAndNewlines), !thinkRaw.isEmpty {
            let openAttr = thinkingExpanded ? " open" : ""
            let summaryText = escapeHTML(thinkingTitle ?? "查看模型思考过程（\(thinkRaw.count) 字）")
            let bodyEscaped = escapeHTML(thinkRaw).replacingOccurrences(of: "\n", with: "<br>")
            thinkingBlock = """
            <details class="thinking-box"\(openAttr)>
              <summary>\(summaryText)</summary>
              <div class="thinking-body">\(bodyEscaped)</div>
            </details>
            """
        }
        let bodyHTML = thinkingBlock + convertMarkdownToHTML(markdown)
        return """
        <!doctype html>
        <html lang="zh-CN">
        <head>
        <meta charset="utf-8">
        <style>
          :root {
            color-scheme: light dark;
            --fg: \(foregroundCSS);
            --fg-muted: \(mutedForegroundCSS);
            --bg: \(backgroundCSS);
            --bg-subtle: \(subtleBackgroundCSS);
            --border: \(borderCSS);
            --accent: \(accentCSS);
            --accent-bg: \(accentBackgroundCSS);
            --quote-border: \(quoteBorderCSS);
          }
          * { box-sizing: border-box; }
          body {
            margin: 0;
            padding: 30px 42px 42px 42px;
            font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Helvetica Neue", sans-serif;
            font-size: 14px;
            line-height: 1.78;
            color: var(--fg);
            background: var(--bg);
            word-wrap: break-word;
            -webkit-font-smoothing: antialiased;
          }
          h1, h2, h3, h4 {
            margin: 24px 0 12px 0;
            font-weight: 600;
            line-height: 1.35;
          }
          h1:first-child, h2:first-child, h3:first-child, h4:first-child, p:first-child { margin-top: 0; }
          h1 { font-size: 24px; letter-spacing: -0.02em; padding-bottom: 10px; border-bottom: 1px solid var(--border); }
          h2 { font-size: 19px; letter-spacing: -0.01em; padding-bottom: 7px; border-bottom: 1px solid var(--border); }
          h3 { font-size: 14.5px; }
          h4 { font-size: 13.5px; color: var(--fg-muted); }
          p { margin: 8px 0 10px 0; }
          ul, ol { margin: 6px 0 12px 0; padding-left: 22px; }
          li { margin: 4px 0; }
          li > p { margin: 2px 0; }
          hr { border: none; border-top: 1px solid var(--border); margin: 16px 0; }
          blockquote {
            margin: 10px 0;
            padding: 12px 16px;
            color: var(--fg-muted);
            background: var(--bg-subtle);
            border-left: 3px solid var(--quote-border);
            border-radius: 10px;
          }
          blockquote p { margin: 2px 0; }
          code {
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, monospace;
            font-size: 12px;
            padding: 2px 5px;
            border-radius: 6px;
            background: var(--bg-subtle);
            border: 1px solid var(--border);
          }
          pre {
            margin: 10px 0 12px 0;
            padding: 14px 16px;
            overflow-x: auto;
            border-radius: 10px;
            background: var(--bg-subtle);
            border: 1px solid var(--border);
          }
          pre code {
            padding: 0;
            border: none;
            background: transparent;
            font-size: 12px;
            line-height: 1.55;
          }
          table {
            width: 100%;
            border-collapse: collapse;
            margin: 12px 0 14px 0;
            font-size: 12.5px;
            display: table;
          }
          th, td {
            padding: 9px 11px;
            border: 1px solid var(--border);
            text-align: left;
            vertical-align: top;
          }
          th {
            font-weight: 600;
            background: var(--bg-subtle);
          }
          tr:nth-child(even) td {
            background: rgba(127, 127, 127, 0.04);
          }
          .ev-badge {
            display: inline-block;
            font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
            font-size: 11px;
            font-weight: 600;
            color: var(--accent);
            background: var(--accent-bg);
            padding: 0 5px;
            margin: 0 2px;
            border-radius: 4px;
            vertical-align: baseline;
          }
          details.thinking-box {
            margin: 0 0 14px 0;
            padding: 10px 14px;
            border-radius: 10px;
            background: var(--bg-subtle);
            border: 1px solid var(--border);
          }
          details.thinking-box > summary {
            cursor: pointer;
            font-size: 12px;
            font-weight: 600;
            color: var(--accent);
            user-select: none;
            list-style: none;
          }
          details.thinking-box > summary::-webkit-details-marker { display: none; }
          details.thinking-box > summary::before {
            content: "▸ ";
            display: inline-block;
            margin-right: 4px;
          }
          details.thinking-box[open] > summary::before {
            content: "▾ ";
          }
          .thinking-body {
            margin-top: 8px;
            padding-top: 8px;
            border-top: 1px dashed var(--border);
            font-size: 12px;
            line-height: 1.6;
            color: var(--fg-muted);
            max-height: 240px;
            overflow-y: auto;
          }
          a { color: var(--accent); text-decoration: none; }
          strong { font-weight: 600; }
        </style>
        </head>
        <body>\(bodyHTML)</body>
        </html>
        """
    }

    private static func escapeHTML(_ raw: String) -> String {
        raw
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }

    private static func cssColor(_ color: NSColor, alpha: CGFloat? = nil) -> String {
        let resolved = color.usingColorSpace(.sRGB) ?? color
        let effectiveAlpha = alpha ?? resolved.alphaComponent
        return String(
            format: "rgba(%.0f, %.0f, %.0f, %.3f)",
            resolved.redComponent * 255,
            resolved.greenComponent * 255,
            resolved.blueComponent * 255,
            effectiveAlpha
        )
    }

    private static func formatInline(_ raw: String) -> String {
        var s = escapeHTML(raw)

        // 行内代码 `code`（先替换为占位符避免内部被加粗/斜体规则误伤）
        var codeSpans: [String] = []
        if let regex = try? NSRegularExpression(pattern: "`([^`]+)`") {
            let ns = s as NSString
            let matches = regex.matches(in: s, range: NSRange(location: 0, length: ns.length))
            for m in matches.reversed() {
                let inner = ns.substring(with: m.range(at: 1))
                let idx = codeSpans.count
                codeSpans.append("<code>\(inner)</code>")
                s = (s as NSString).replacingCharacters(in: m.range, with: "\u{0001}CODE\(idx)\u{0001}")
            }
        }

        // Markdown 链接 [text](url)
        if let linkRegex = try? NSRegularExpression(pattern: "\\[([^\\]]+)\\]\\(([^\\)]+)\\)") {
            let ns = s as NSString
            let matches = linkRegex.matches(in: s, range: NSRange(location: 0, length: ns.length))
            for m in matches.reversed() {
                let label = ns.substring(with: m.range(at: 1))
                s = (s as NSString).replacingCharacters(in: m.range, with: "<strong>\(label)</strong>")
            }
        }

        // 粗体 **text**
        if let boldRegex = try? NSRegularExpression(pattern: "\\*\\*(.+?)\\*\\*") {
            s = boldRegex.stringByReplacingMatches(
                in: s,
                range: NSRange(location: 0, length: (s as NSString).length),
                withTemplate: "<strong>$1</strong>"
            )
        }

        // 斜体 *text*
        if let italicRegex = try? NSRegularExpression(pattern: "(?<!\\*)\\*([^*\\n]+)\\*(?!\\*)") {
            s = italicRegex.stringByReplacingMatches(
                in: s,
                range: NSRange(location: 0, length: (s as NSString).length),
                withTemplate: "<em>$1</em>"
            )
        }

        // 证据引用胶囊 [E1]、[E12]
        if let evRegex = try? NSRegularExpression(pattern: "\\[(E\\d+)\\]") {
            s = evRegex.stringByReplacingMatches(
                in: s,
                range: NSRange(location: 0, length: (s as NSString).length),
                withTemplate: "<span class=\"ev-badge\">[$1]</span>"
            )
        }

        // 还原行内代码占位符
        for (idx, html) in codeSpans.enumerated() {
            s = s.replacingOccurrences(of: "\u{0001}CODE\(idx)\u{0001}", with: html)
        }
        return s
    }

    private static func isTableSeparator(_ line: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard trimmed.contains("|"), trimmed.contains("-") else { return false }
        let stripped = trimmed.replacingOccurrences(of: "|", with: "")
            .replacingOccurrences(of: "-", with: "")
            .replacingOccurrences(of: ":", with: "")
            .replacingOccurrences(of: " ", with: "")
        return stripped.isEmpty
    }

    private static func splitTableCells(_ line: String) -> [String] {
        var trimmed = line.trimmingCharacters(in: .whitespaces)
        if trimmed.hasPrefix("|") { trimmed.removeFirst() }
        if trimmed.hasSuffix("|") { trimmed.removeLast() }
        return trimmed.components(separatedBy: "|").map { $0.trimmingCharacters(in: .whitespaces) }
    }

    private static func convertMarkdownToHTML(_ markdown: String) -> String {
        let lines = markdown.replacingOccurrences(of: "\r\n", with: "\n").components(separatedBy: "\n")
        var htmlParts: [String] = []
        var i = 0

        while i < lines.count {
            let line = lines[i]
            let trimmed = line.trimmingCharacters(in: .whitespaces)

            if trimmed.isEmpty {
                i += 1
                continue
            }

            // 1. 围栏代码块 ```
            if trimmed.hasPrefix("```") {
                i += 1
                var codeLines: [String] = []
                while i < lines.count && !lines[i].trimmingCharacters(in: .whitespaces).hasPrefix("```") {
                    codeLines.append(escapeHTML(lines[i]))
                    i += 1
                }
                if i < lines.count { i += 1 }
                htmlParts.append("<pre><code>\(codeLines.joined(separator: "\n"))</code></pre>")
                continue
            }

            // 2. 分割线 --- / ***
            if trimmed == "---" || trimmed == "***" || trimmed == "___" {
                htmlParts.append("<hr>")
                i += 1
                continue
            }

            // 3. 标题 #..####
            if trimmed.hasPrefix("#") {
                var level = 0
                for ch in trimmed {
                    if ch == "#" { level += 1 } else { break }
                }
                if level >= 1 && level <= 4 {
                    let rest = trimmed.dropFirst(level).trimmingCharacters(in: .whitespaces)
                    if !rest.isEmpty {
                        htmlParts.append("<h\(level)>\(formatInline(rest))</h\(level)>")
                        i += 1
                        continue
                    }
                }
            }

            // 4. GFM 表格
            if trimmed.contains("|") && i + 1 < lines.count && isTableSeparator(lines[i + 1]) {
                let headers = splitTableCells(trimmed)
                i += 2
                var rows: [[String]] = []
                while i < lines.count {
                    let rTrim = lines[i].trimmingCharacters(in: .whitespaces)
                    if rTrim.isEmpty || !rTrim.contains("|") { break }
                    rows.append(splitTableCells(rTrim))
                    i += 1
                }
                var tbl = "<table><thead><tr>"
                for h in headers { tbl += "<th>\(formatInline(h))</th>" }
                tbl += "</tr></thead><tbody>"
                for r in rows {
                    tbl += "<tr>"
                    for colIdx in 0..<max(headers.count, r.count) {
                        let cell = colIdx < r.count ? r[colIdx] : ""
                        tbl += "<td>\(formatInline(cell))</td>"
                    }
                    tbl += "</tr>"
                }
                tbl += "</tbody></table>"
                htmlParts.append(tbl)
                continue
            }

            // 5. 引用块 >
            if trimmed.hasPrefix(">") {
                var quoteLines: [String] = []
                while i < lines.count {
                    let qt = lines[i].trimmingCharacters(in: .whitespaces)
                    if !qt.hasPrefix(">") { break }
                    let body = qt.dropFirst().trimmingCharacters(in: .whitespaces)
                    if !body.isEmpty { quoteLines.append("<p>\(formatInline(body))</p>") }
                    i += 1
                }
                htmlParts.append("<blockquote>\(quoteLines.joined())</blockquote>")
                continue
            }

            // 6. 无序列表 - / * / •
            if trimmed.hasPrefix("- ") || trimmed.hasPrefix("* ") || trimmed.hasPrefix("• ") {
                var items: [String] = []
                while i < lines.count {
                    let lt = lines[i].trimmingCharacters(in: .whitespaces)
                    if lt.hasPrefix("- ") || lt.hasPrefix("* ") || lt.hasPrefix("• ") {
                        items.append("<li>\(formatInline(String(lt.dropFirst(2))))</li>")
                        i += 1
                    } else {
                        break
                    }
                }
                htmlParts.append("<ul>\(items.joined())</ul>")
                continue
            }

            // 7. 有序列表 1. / 2.
            if let olRegex = try? NSRegularExpression(pattern: "^\\d+\\.\\s+"),
               olRegex.firstMatch(in: trimmed, range: NSRange(location: 0, length: (trimmed as NSString).length)) != nil {
                var items: [String] = []
                while i < lines.count {
                    let lt = lines[i].trimmingCharacters(in: .whitespaces)
                    if let m = olRegex.firstMatch(in: lt, range: NSRange(location: 0, length: (lt as NSString).length)) {
                        let content = (lt as NSString).substring(from: m.range.length)
                        items.append("<li>\(formatInline(content))</li>")
                        i += 1
                    } else {
                        break
                    }
                }
                htmlParts.append("<ol>\(items.joined())</ol>")
                continue
            }

            // 8. 普通段落（合并连续普通行）
            var paraLines: [String] = []
            while i < lines.count {
                let pt = lines[i].trimmingCharacters(in: .whitespaces)
                if pt.isEmpty
                    || pt.hasPrefix("#")
                    || pt.hasPrefix("```")
                    || pt.hasPrefix(">")
                    || pt.hasPrefix("- ")
                    || pt.hasPrefix("* ")
                    || pt == "---"
                    || (pt.contains("|") && i + 1 < lines.count && isTableSeparator(lines[i + 1])) {
                    break
                }
                paraLines.append(formatInline(pt))
                i += 1
            }
            if !paraLines.isEmpty {
                htmlParts.append("<p>\(paraLines.joined(separator: "<br>"))</p>")
            }
        }

        return htmlParts.joined(separator: "\n")
    }
}
