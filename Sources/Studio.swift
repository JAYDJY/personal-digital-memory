import SwiftUI
import AppKit
import UniformTypeIdentifiers
import ImageIO

// MARK: - 动态记忆伴侣状态机（联动检索、复盘、同步）

enum CompanionActivity: String, CaseIterable {
    case idle = "空闲"
    case waving = "打招呼"
    case working = "干活中"
    case reviewing = "复盘中"
    case success = "完成"
    case empty = "疑惑"

    /// Codex V2 11 行精灵表对应的行号与每帧时长（秒）
    var codexRowSpec: (row: Int, cols: Int, durations: [TimeInterval]) {
        switch self {
        case .idle:
            return (0, 6, [0.28, 0.11, 0.11, 0.14, 0.14, 0.32])
        case .waving:
            return (3, 4, [0.14, 0.14, 0.14, 0.28])
        case .working:
            return (7, 6, [0.12, 0.12, 0.12, 0.12, 0.12, 0.22])
        case .reviewing:
            return (8, 6, [0.15, 0.15, 0.15, 0.15, 0.15, 0.28])
        case .success:
            return (4, 5, [0.14, 0.14, 0.14, 0.14, 0.28])
        case .empty:
            return (5, 8, [0.14, 0.14, 0.14, 0.14, 0.14, 0.14, 0.14, 0.24])
        }
    }

    var badgeColor: Color {
        switch self {
        case .idle: return Color(nsColor: .secondaryLabelColor)
        case .waving: return Color(nsColor: PDMDesign.accentTint)
        case .working: return Color(nsColor: .systemOrange)
        case .reviewing: return Color(nsColor: PDMDesign.accentTint)
        case .success: return Color(nsColor: PDMDesign.accentTint)
        case .empty: return .secondary
        }
    }

    var defaultCaption: String {
        switch self {
        case .idle: return "待命中"
        case .waving: return "你好呀"
        case .working: return "翻记忆中…"
        case .reviewing: return "核验复盘中…"
        case .success: return "已完成"
        case .empty: return "没找到相关记录"
        }
    }
}

final class StudioCompanion: ObservableObject {
    static let shared = StudioCompanion()

    @Published private(set) var activity: CompanionActivity = .idle
    @Published private(set) var caption: String = ""
    @Published var windowVisible: Bool = true

    private var resetWorkItem: DispatchWorkItem?
    private var activeTaskCount: Int = 0

    func setActivity(_ next: CompanionActivity, label: String = "") {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.resetWorkItem?.cancel()
            self.resetWorkItem = nil
            if next == .working || next == .reviewing {
                self.activeTaskCount += 1
            } else if next == .idle {
                self.activeTaskCount = 0
            }
            self.activity = next
            self.caption = label
        }
    }

    func finishActivity(success: Bool = true, label: String = "") {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.activeTaskCount = max(0, self.activeTaskCount - 1)
            guard self.activeTaskCount == 0 else { return }
            self.flash(success ? .success : .empty, label: label, duration: 2.2)
        }
    }

    func flash(_ transient: CompanionActivity, label: String = "", duration: TimeInterval = 1.8) {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if (transient == .waving) && (self.activity == .working || self.activity == .reviewing) {
                return
            }
            self.resetWorkItem?.cancel()
            self.activity = transient
            self.caption = label
            let item = DispatchWorkItem { [weak self] in
                guard let self else { return }
                if self.activeTaskCount == 0 {
                    self.activity = .idle
                    self.caption = ""
                }
            }
            self.resetWorkItem = item
            DispatchQueue.main.asyncAfter(deadline: .now() + duration, execute: item)
        }
    }
}

// MARK: - Codex / Muse 宠物探测

struct CodexPetPack: Identifiable, Hashable {
    let id: String
    let displayName: String
    let description: String
    let spritesheetURL: URL
    let spriteVersion: Int

    static func discoverInstalled() -> [CodexPetPack] {
        let fm = FileManager.default
        let home = fm.homeDirectoryForCurrentUser
        let candidateRoots = [
            home.appendingPathComponent(".codex/pets", isDirectory: true),
            home.appendingPathComponent("Library/Application Support/Codex/pets", isDirectory: true)
        ]
        var seen = Set<String>()
        var results: [CodexPetPack] = []

        for root in candidateRoots where fm.fileExists(atPath: root.path) {
            guard let entries = try? fm.contentsOfDirectory(
                at: root,
                includingPropertiesForKeys: [.isDirectoryKey],
                options: [.skipsHiddenFiles]
            ) else { continue }

            for dir in entries {
                let jsonURL = dir.appendingPathComponent("pet.json")
                guard fm.fileExists(atPath: jsonURL.path),
                      let data = try? Data(contentsOf: jsonURL),
                      let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
                else { continue }

                let id = (obj["id"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? dir.lastPathComponent
                guard !seen.contains(id) else { continue }
                let sheetRel = (obj["spritesheetPath"] as? String) ?? "spritesheet.webp"
                let sheetURL = dir.appendingPathComponent(sheetRel)
                guard fm.fileExists(atPath: sheetURL.path) else { continue }

                let displayName = (obj["displayName"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? id
                let desc = (obj["description"] as? String) ?? ""
                let ver = (obj["spriteVersionNumber"] as? Int) ?? 2
                seen.insert(id)
                results.append(CodexPetPack(
                    id: id,
                    displayName: displayName,
                    description: desc,
                    spritesheetURL: sheetURL,
                    spriteVersion: ver
                ))
            }
        }
        return results.sorted { $0.displayName < $1.displayName }
    }
}

// MARK: - 主题与形象偏好存储

final class StudioStyle: ObservableObject {
    static let shared = StudioStyle()
    static let palettes = ["薰衣草紫","冰川蓝","薄荷绿","奶油杏","樱花粉","极简白","深空黑","自定义"]
    static let colors = [0x7741dd, 0x0071e3, 0x0d9473, 0xc26d27, 0xd44b84, 0x3a4656, 0x6ea8fe]
    static let symbols = ["circle.hexagongrid.fill","globe.asia.australia.fill","sparkles","cpu.fill","leaf.fill","moon.stars.fill"]
    static let names = ["琉璃结","星球","星光","机器人","新芽","月夜"]

    private let defaults: UserDefaults
    @Published var theme: Int { didSet { save() } }
    @Published var custom: Int { didSet { save() } }
    /// 0..5 内置图案, 6 自定义照片/动图, 7 隐藏, 8 Codex 精灵宠物
    @Published var avatar: Int { didSet { save(apply: false) } }
    @Published var round: Bool { didSet { save(apply: false) } }
    @Published var zoom: Double { didSet { save(apply: false) } }
    @Published var panX: Double { didSet { save(apply: false) } }
    @Published var panY: Double { didSet { save(apply: false) } }
    @Published var petName: String { didSet { save(apply: false) } }

    @Published private(set) var photo: NSImage?
    @Published private(set) var animatedFrames: [(image: CGImage, duration: TimeInterval)] = []
    @Published private(set) var spriteSheet: CGImage?
    @Published private(set) var spriteRows: Int = 11
    @Published private(set) var spriteCols: Int = 8

    var refresh: (() -> Void)?
    var settingsRefresh: (() -> Void)?

    private static var avatarsDir: URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support", isDirectory: true)
        return base.appendingPathComponent("个人数字记忆/avatars", isDirectory: true)
    }

    init(_ defaults: UserDefaults = .standard) {
        self.defaults = defaults
        let p = defaults.dictionary(forKey: "PDMStudio") ?? [:]
        // M9.1 跨平台基线使用薰衣草紫。旧版本可能保存了冰川蓝等主题，
        // 首次迁移只归一化一次，之后仍保留用户在外观页主动选择的主题。
        let m91MigrationRevision = defaults.integer(forKey: "PDMStudioM91PurpleRevision")
        if m91MigrationRevision >= 2 {
            theme = min(7, max(0, p["theme"] as? Int ?? 0))
        } else {
            theme = 0
            var normalized = p
            normalized["theme"] = 0
            defaults.set(normalized, forKey: "PDMStudio")
            defaults.set(true, forKey: "PDMStudioM91PurpleMigrated")
            defaults.set(2, forKey: "PDMStudioM91PurpleRevision")
        }
        custom = p["color"] as? Int ?? 0x7741dd
        avatar = min(8, max(0, p["avatar"] as? Int ?? 0))
        round = p["round"] as? Bool ?? true
        zoom = p["zoom"] as? Double ?? 1
        panX = p["x"] as? Double ?? 0
        panY = p["y"] as? Double ?? 0
        petName = p["petName"] as? String ?? ""
        spriteRows = max(1, p["spriteRows"] as? Int ?? 11)
        spriteCols = max(1, p["spriteCols"] as? Int ?? 8)

        photo = defaults.data(forKey: "PDMStudioPhoto").flatMap { NSImage(data: $0) }
        loadPersistedMedia()
    }

    private func save(apply: Bool = true) {
        defaults.set([
            "theme": theme,
            "color": custom,
            "avatar": avatar,
            "round": round,
            "zoom": zoom,
            "x": panX,
            "y": panY,
            "petName": petName,
            "spriteRows": spriteRows,
            "spriteCols": spriteCols
        ] as [String: Any], forKey: "PDMStudio")
        if apply {
            refresh?()
            settingsRefresh?()
            NotificationCenter.default.post(name: Notification.Name("PDMThemeDidChange"), object: nil)
        }
    }

    var appearance: NSAppearance? {
        theme == 6 ? NSAppearance(named: .darkAqua) : NSAppearance(named: .aqua)
    }

    func color(_ index: Int) -> NSColor {
        let normalized = min(7, max(0, index))
        let n = normalized == 7 ? custom : Self.colors[normalized]
        return NSColor(
            srgbRed: CGFloat((n >> 16) & 255) / 255,
            green: CGFloat((n >> 8) & 255) / 255,
            blue: CGFloat(n & 255) / 255,
            alpha: 1
        )
    }

    /// 工作区统一跟随当前主题色。
    var accent: NSColor { color(theme) }

    var hasCustomMedia: Bool {
        photo != nil || !animatedFrames.isEmpty
    }

    var hasCodexPet: Bool {
        spriteSheet != nil
    }

    private func loadPersistedMedia() {
        let fm = FileManager.default
        if let rel = defaults.string(forKey: "PDMStudioSpriteFile"), !rel.isEmpty {
            let url = Self.avatarsDir.appendingPathComponent(rel)
            if fm.fileExists(atPath: url.path),
               let src = CGImageSourceCreateWithURL(url as CFURL, nil),
               let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) {
                spriteSheet = cg
            }
        }
        if let rel = defaults.string(forKey: "PDMStudioAnimatedFile"), !rel.isEmpty {
            let url = Self.avatarsDir.appendingPathComponent(rel)
            if fm.fileExists(atPath: url.path) {
                animatedFrames = Self.decodeAnimatedFrames(from: url)
                if let first = animatedFrames.first, photo == nil {
                    photo = NSImage(cgImage: first.image, size: NSSize(width: first.image.width, height: first.image.height))
                }
            }
        }
    }

    private static func decodeAnimatedFrames(from url: URL) -> [(image: CGImage, duration: TimeInterval)] {
        guard let src = CGImageSourceCreateWithURL(url as CFURL, nil) else { return [] }
        let count = CGImageSourceGetCount(src)
        guard count > 1 else { return [] }
        let maxFrames = min(count, 48)
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 320
        ]
        var frames: [(CGImage, TimeInterval)] = []
        for i in 0..<maxFrames {
            guard let cg = CGImageSourceCreateThumbnailAtIndex(src, i, options as CFDictionary) else { continue }
            var delay: TimeInterval = 0.1
            if let props = CGImageSourceCopyPropertiesAtIndex(src, i, nil) as? [CFString: Any] {
                if let gif = props[kCGImagePropertyGIFDictionary] as? [CFString: Any] {
                    delay = (gif[kCGImagePropertyGIFUnclampedDelayTime] as? TimeInterval)
                        ?? (gif[kCGImagePropertyGIFDelayTime] as? TimeInterval)
                        ?? 0.1
                } else if let png = props[kCGImagePropertyPNGDictionary] as? [CFString: Any] {
                    delay = (png[kCGImagePropertyAPNGUnclampedDelayTime] as? TimeInterval)
                        ?? (png[kCGImagePropertyAPNGDelayTime] as? TimeInterval)
                        ?? 0.1
                }
            }
            frames.append((cg, max(0.04, delay)))
        }
        return frames
    }

    /// 导入 Codex 宠物目录（含 pet.json）或单张精灵图
    func importCodexPet(_ pack: CodexPetPack) throws {
        try importSpriteSheet(from: pack.spritesheetURL, name: pack.displayName, rows: pack.spriteVersion >= 2 ? 11 : 9, cols: 8)
    }

    func importSpriteSheet(from url: URL, name: String? = nil, rows: Int = 11, cols: Int = 8) throws {
        guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
              let cg = CGImageSourceCreateImageAtIndex(src, 0, nil)
        else { throw CocoaError(.fileReadCorruptFile) }

        let fm = FileManager.default
        try fm.createDirectory(at: Self.avatarsDir, withIntermediateDirectories: true)
        let ext = url.pathExtension.isEmpty ? "webp" : url.pathExtension.lowercased()
        let fileName = "codex_pet.\(ext)"
        let dest = Self.avatarsDir.appendingPathComponent(fileName)
        if fm.fileExists(atPath: dest.path) {
            try? fm.removeItem(at: dest)
        }
        try fm.copyItem(at: url, to: dest)

        defaults.set(fileName, forKey: "PDMStudioSpriteFile")
        spriteSheet = cg
        spriteRows = rows
        spriteCols = cols
        if let name, !name.isEmpty {
            petName = name
        }
        avatar = 8
        save(apply: false)
    }

    /// 通用导入：自动识别 Codex 精灵图（如 1536x2288 / 8x11）、多帧动图（GIF/APNG/WebP）或静态头像（Muse/自定义）
    func loadPhoto(_ url: URL) throws {
        guard let src = CGImageSourceCreateWithURL(url as CFURL, nil) else {
            throw CocoaError(.fileReadCorruptFile)
        }
        let frameCount = CGImageSourceGetCount(src)

        // 1) 多帧动图（GIF / APNG / 动图 WebP）
        if frameCount > 1 {
            let frames = Self.decodeAnimatedFrames(from: url)
            guard !frames.isEmpty else { throw CocoaError(.fileReadCorruptFile) }
            let fm = FileManager.default
            try fm.createDirectory(at: Self.avatarsDir, withIntermediateDirectories: true)
            let ext = url.pathExtension.isEmpty ? "gif" : url.pathExtension.lowercased()
            let fileName = "custom_animated.\(ext)"
            let dest = Self.avatarsDir.appendingPathComponent(fileName)
            if fm.fileExists(atPath: dest.path) { try? fm.removeItem(at: dest) }
            try fm.copyItem(at: url, to: dest)
            defaults.set(fileName, forKey: "PDMStudioAnimatedFile")
            animatedFrames = frames
            photo = NSImage(cgImage: frames[0].image, size: NSSize(width: frames[0].image.width, height: frames[0].image.height))
            zoom = 1; panX = 0; panY = 0; avatar = 6
            return
        }

        // 2) 检查是否为 Codex 精灵表（宽:高 ≈ 1536:2288，即 8x11，或 8x9）
        if let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any],
           let pw = props[kCGImagePropertyPixelWidth] as? Int,
           let ph = props[kCGImagePropertyPixelHeight] as? Int,
           pw >= 1024, ph >= 1400 {
            let ratio = Double(ph) / Double(pw)
            if abs(ratio - (2288.0 / 1536.0)) < 0.08 {
                let suggestedName = url.deletingLastPathComponent().lastPathComponent
                try importSpriteSheet(from: url, name: petName.isEmpty ? suggestedName : petName, rows: 11, cols: 8)
                return
            }
        }

        // 3) 静态图（Muse 头像 / 照片）
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 384
        ]
        guard let cg = CGImageSourceCreateThumbnailAtIndex(src, 0, options as CFDictionary),
              let data = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])
        else { throw CocoaError(.fileReadCorruptFile) }
        defaults.removeObject(forKey: "PDMStudioAnimatedFile")
        animatedFrames = []
        defaults.set(data, forKey: "PDMStudioPhoto")
        photo = NSImage(data: data)
        zoom = 1; panX = 0; panY = 0; avatar = 6
    }

    func clearPhoto() {
        defaults.removeObject(forKey: "PDMStudioPhoto")
        defaults.removeObject(forKey: "PDMStudioAnimatedFile")
        photo = nil
        animatedFrames = []
        if avatar == 6 { avatar = 0 }
    }

    func clearCodexPet() {
        defaults.removeObject(forKey: "PDMStudioSpriteFile")
        spriteSheet = nil
        if avatar == 8 { avatar = 0 }
    }
}

// MARK: - 动态虚拟伴侣渲染（支持 Codex 精灵表、GIF 动图、Muse 头像、内置图案）

struct Emblem: View {
    @ObservedObject var style = StudioStyle.shared
    @ObservedObject var companion = StudioCompanion.shared
    var size: CGFloat
    var overrideActivity: CompanionActivity? = nil
    var showEditBadgeOnHover: Bool = false

    @State private var frameIndex: Int = 0
    @State private var hovered: Bool = false
    @State private var pulse: Bool = false

    private var activeState: CompanionActivity {
        overrideActivity ?? companion.activity
    }

    private var reduceMotion: Bool {
        NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
    }

    private var isWorkingLike: Bool {
        activeState == .working || activeState == .reviewing
    }

    var body: some View {
        let tint = Color(nsColor: style.accent)
        ZStack(alignment: .bottomTrailing) {
            ZStack {
                // 干活时的柔和动态光环
                if isWorkingLike && !reduceMotion {
                    Circle()
                        .stroke(
                            AngularGradient(
                                colors: [tint.opacity(0.1), tint.opacity(0.85), .cyan.opacity(0.6), tint.opacity(0.1)],
                                center: .center
                            ),
                            lineWidth: max(2, size * 0.045)
                        )
                        .frame(width: size + max(8, size * 0.14), height: size + max(8, size * 0.14))
                        .rotationEffect(.degrees(pulse ? 360 : 0))
                        .animation(.linear(duration: 2.2).repeatForever(autoreverses: false), value: pulse)
                } else if activeState == .success && !reduceMotion {
                    Circle()
                        .stroke(Color.green.opacity(0.6), lineWidth: max(2, size * 0.04))
                        .frame(width: size + max(6, size * 0.1), height: size + max(6, size * 0.1))
                }

                avatarCore(tint: tint)
                    .scaleEffect(motionScale)
                    .offset(y: motionOffsetY)
                    .rotationEffect(.degrees(motionDegrees))
                    .animation(.easeInOut(duration: isWorkingLike ? 0.55 : 1.6), value: pulse)
                    .animation(.spring(response: 0.32, dampingFraction: 0.65), value: hovered)
                    .animation(.spring(response: 0.3, dampingFraction: 0.7), value: activeState)
            }
            .frame(width: size, height: size)
            .shadow(color: tint.opacity(style.avatar == 8 ? 0.10 : 0.18), radius: 6, y: 3)

            // Muse 同款右下角悬浮编辑小铅笔
            if showEditBadgeOnHover && hovered && size >= 64 {
                Circle()
                    .fill(.regularMaterial)
                    .frame(width: 26, height: 26)
                    .overlay(Circle().stroke(Color.primary.opacity(0.12), lineWidth: 0.8))
                    .overlay(
                        Image(systemName: "pencil")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundColor(.primary)
                    )
                    .shadow(color: .black.opacity(0.12), radius: 3, y: 1)
                    .offset(x: 4, y: 4)
                    .transition(.scale.combined(with: .opacity))
            }
        }
        .onHover { over in
            withAnimation(.easeOut(duration: 0.16)) { hovered = over }
            if over && overrideActivity == nil && companion.activity == .idle {
                companion.flash(.waving, label: "", duration: 1.0)
            }
        }
        .onAppear {
            pulse = true
        }
        .onChange(of: activeState) { _ in
            frameIndex = 0
        }
        .task(id: "\(style.avatar)-\(activeState.rawValue)-\(companion.windowVisible)-\(style.animatedFrames.count)-\(style.spriteSheet != nil)") {
            guard companion.windowVisible, !reduceMotion else { return }
            if style.avatar == 8, style.spriteSheet != nil {
                let spec = activeState.codexRowSpec
                var idx = 0
                while !Task.isCancelled {
                    frameIndex = idx
                    let dur = spec.durations[min(idx, spec.durations.count - 1)]
                    try? await Task.sleep(nanoseconds: UInt64(dur * 1_000_000_000))
                    idx = (idx + 1) % max(1, spec.cols)
                }
            } else if style.avatar == 6, !style.animatedFrames.isEmpty {
                var idx = 0
                while !Task.isCancelled {
                    frameIndex = idx
                    let dur = style.animatedFrames[idx % style.animatedFrames.count].duration
                    try? await Task.sleep(nanoseconds: UInt64(dur * 1_000_000_000))
                    idx = (idx + 1) % style.animatedFrames.count
                }
            } else {
                // 静态图 / 内置图案轻柔呼吸节奏
                while !Task.isCancelled {
                    let wait: UInt64 = isWorkingLike ? 550_000_000 : 1_800_000_000
                    try? await Task.sleep(nanoseconds: wait)
                    if !Task.isCancelled {
                        pulse.toggle()
                    }
                }
            }
        }
    }

    private var motionScale: CGFloat {
        if reduceMotion || style.avatar == 8 { return hovered ? 1.04 : 1.0 }
        if hovered { return 1.06 }
        if activeState == .success { return 1.07 }
        return pulse ? 1.028 : 0.985
    }

    private var motionOffsetY: CGFloat {
        if reduceMotion || style.avatar == 8 { return 0 }
        if isWorkingLike { return pulse ? -3.0 : 1.5 }
        if activeState == .success { return -4.0 }
        return 0
    }

    private var motionDegrees: Double {
        if reduceMotion || style.avatar == 8 { return 0 }
        if activeState == .empty { return -6 }
        if activeState == .waving { return hovered ? 5 : -3 }
        return 0
    }

    @ViewBuilder
    private func avatarCore(tint: Color) -> some View {
        if style.avatar == 8, let sheet = style.spriteSheet {
            if let cropped = cropSpriteFrame(sheet: sheet) {
                Image(decorative: cropped, scale: 1.0)
                    .resizable()
                    .interpolation(.high)
                    .aspectRatio(contentMode: .fit)
                    .frame(width: size * 1.12, height: size * 1.12)
            }
        } else if style.avatar == 6, !style.animatedFrames.isEmpty {
            let frame = style.animatedFrames[frameIndex % style.animatedFrames.count].image
            Image(decorative: frame, scale: 1.0)
                .resizable()
                .aspectRatio(contentMode: .fill)
                .frame(width: size, height: size)
                .clipShape(RoundedRectangle(cornerRadius: style.round ? size / 2 : size / 4))
        } else if style.avatar == 6, let photo = style.photo {
            let ratio = photo.size.width / max(1, photo.size.height)
            let w = size * max(1, ratio) * style.zoom
            let h = size * max(1, 1 / ratio) * style.zoom
            Image(nsImage: photo).resizable().frame(width: w, height: h)
                .offset(x: (w - size) * style.panX / 2, y: (h - size) * style.panY / 2)
                .frame(width: size, height: size)
                .clipShape(RoundedRectangle(cornerRadius: style.round ? size / 2 : size / 4))
        } else if style.avatar == 0 {
            ForEach(0..<3) { i in
                Ellipse()
                    .stroke(
                        LinearGradient(
                            colors: [tint.opacity(0.3), tint, .cyan.opacity(0.55), tint.opacity(0.5)],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        ),
                        lineWidth: size * 0.095
                    )
                    .frame(width: size * 0.42, height: size * 0.95)
                    .rotationEffect(.degrees(Double(i * 60 + 25)))
            }
        } else if style.avatar == 3 {
            ZStack {
                RoundedRectangle(cornerRadius: size * 0.22).fill(tint.gradient)
                    .frame(width: size * 0.94, height: size * 0.69)
                Capsule().fill(.white.opacity(0.9)).frame(width: size * 0.73, height: size * 0.34)
                HStack(spacing: size * 0.21) {
                    ForEach(0..<2) { _ in Capsule().fill(tint).frame(width: size * 0.095, height: size * 0.15) }
                }
                Circle().fill(tint).frame(width: size * 0.13).offset(y: -size * 0.44)
            }
        } else if style.avatar < 6 {
            Image(systemName: StudioStyle.symbols[style.avatar])
                .font(.system(size: size * 0.78))
                .foregroundStyle(tint.gradient)
        }
    }

    private func cropSpriteFrame(sheet: CGImage) -> CGImage? {
        let cols = max(1, style.spriteCols)
        let rows = max(1, style.spriteRows)
        let spec = activeState.codexRowSpec
        let safeRow = min(spec.row, rows - 1)
        let safeCol = reduceMotion ? 0 : (frameIndex % max(1, min(spec.cols, cols)))
        let cellW = CGFloat(sheet.width) / CGFloat(cols)
        let cellH = CGFloat(sheet.height) / CGFloat(rows)
        let rect = CGRect(
            x: CGFloat(safeCol) * cellW,
            y: CGFloat(safeRow) * cellH,
            width: cellW,
            height: cellH
        ).integral
        return sheet.cropping(to: rect)
    }
}

// MARK: - 外观与个性化面板（支持主题、Codex/Muse 导入与状态预览）

struct StudioPreferences: View {
    @ObservedObject var style = StudioStyle.shared
    @State private var failed = false
    @State private var failMessage = "无法读取图片，请选择有效的 PNG、JPEG、HEIC、GIF 或 WebP 文件。"
    @State private var codexPets: [CodexPetPack] = []
    @State private var previewActivity: CompanionActivity = .idle
    @State private var importSuccessTip: String = ""

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                Text("外观与个性化").font(.title2.bold())

                // 主题色
                VStack(alignment: .leading, spacing: 10) {
                    Text("主题颜色").font(.headline)
                    LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 4), spacing: 10) {
                        ForEach(0..<8, id: \.self) { i in
                            Button { style.theme = i } label: {
                                HStack(spacing: 6) {
                                    Circle().fill(Color(nsColor: style.color(i))).frame(width: 15, height: 15)
                                    Text(StudioStyle.palettes[i]).font(.system(size: 13))
                                    if style.theme == i {
                                        Image(systemName: "checkmark").font(.system(size: 11, weight: .bold))
                                    }
                                }
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 8)
                                .background(
                                    Color(nsColor: style.color(i)).opacity(style.theme == i ? 0.22 : 0.06),
                                    in: RoundedRectangle(cornerRadius: 9)
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: 9)
                                        .stroke(Color(nsColor: style.color(i)).opacity(style.theme == i ? 0.45 : 0), lineWidth: 1)
                                )
                            }.buttonStyle(.plain)
                        }
                    }
                    if style.theme == 7 {
                        ColorPicker("自定义颜色", selection: Binding(
                            get: { Color(nsColor: style.accent) },
                            set: { value in
                                guard let c = NSColor(value).usingColorSpace(.sRGB) else { return }
                                style.custom = Int(c.redComponent * 255) * 65536 + Int(c.greenComponent * 255) * 256 + Int(c.blueComponent * 255)
                            }
                        ), supportsOpacity: false)
                    }
                }

                Divider()

                // 记忆伴侣 / 虚拟人物
                VStack(alignment: .leading, spacing: 12) {
                    Text("虚拟人物与动态宠物").font(.headline)

                    // 提示建议卡片
                    HStack(alignment: .top, spacing: 10) {
                        Image(systemName: "sparkles")
                            .foregroundColor(Color(nsColor: style.accent))
                            .font(.system(size: 15))
                            .padding(.top, 2)
                        Text("建议：如果想拥有会眨眼、干活会动的可爱智能宠物或虚拟人物，推荐先在 Codex（`/pet`）或 Muse 中生成你喜欢的角色，再点击下方按钮直接导入。本机已生成的 Codex 宠物支持一键导入并自动联动检索、复盘与同步动效。")
                            .font(.system(size: 12.5))
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(12)
                    .background(Color(nsColor: style.accent).opacity(0.07), in: RoundedRectangle(cornerRadius: 10))

                    HStack(alignment: .top, spacing: 22) {
                        VStack(spacing: 8) {
                            Emblem(size: 96, overrideActivity: previewActivity)
                            Text(previewActivity.rawValue)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        .frame(width: 112)

                        VStack(alignment: .leading, spacing: 11) {
                            Picker("当前形象", selection: $style.avatar) {
                                ForEach(0..<6, id: \.self) { i in Text(StudioStyle.names[i]).tag(i) }
                                if style.hasCustomMedia { Text("导入的图片/动图").tag(6) }
                                if style.hasCodexPet { Text("Codex 动态宠物").tag(8) }
                                Text("隐藏形象").tag(7)
                            }.frame(width: 230)

                            HStack(spacing: 8) {
                                Text("伴侣昵称").font(.system(size: 13))
                                TextField("例如：骑士（留空则不显示）", text: $style.petName)
                                    .textFieldStyle(.roundedBorder)
                                    .frame(width: 190)
                            }

                            HStack(spacing: 8) {
                                Button("导入图片 / 动图 / 精灵图…") {
                                    let panel = NSOpenPanel()
                                    var types: [UTType] = [.png, .jpeg, .heic, .gif]
                                    if let webp = UTType("org.webmproject.webp") {
                                        types.append(webp)
                                    }
                                    panel.allowedContentTypes = types
                                    panel.message = "支持 Muse 头像（PNG/JPG/HEIC）、GIF 动图或 Codex 宠物精灵图（spritesheet.webp）"
                                    if panel.runModal() == .OK, let url = panel.url {
                                        do {
                                            try style.loadPhoto(url)
                                            importSuccessTip = "已导入：\(url.lastPathComponent)"
                                        } catch {
                                            failMessage = "无法读取该文件，请选择有效的 PNG、JPEG、HEIC、GIF 或 WebP 文件。"
                                            failed = true
                                        }
                                    }
                                }
                                if style.hasCustomMedia {
                                    Button("移除图片") { style.clearPhoto(); importSuccessTip = "" }
                                }
                                if style.hasCodexPet {
                                    Button("移除宠物") { style.clearCodexPet(); importSuccessTip = "" }
                                }
                            }

                            if !importSuccessTip.isEmpty {
                                Text(importSuccessTip).font(.caption).foregroundColor(.green)
                            }
                        }
                    }

                    // 一键发现并导入本机 Codex 宠物
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("本机 Codex 宠物一键导入").font(.subheadline.weight(.semibold))
                            Spacer()
                            Button("重新扫描") {
                                codexPets = CodexPetPack.discoverInstalled()
                            }.controlSize(.small)
                        }
                        if codexPets.isEmpty {
                            Text("未在 ~/.codex/pets 发现已生成的 Codex 宠物；你也可以直接用上方按钮导入 Muse 头像或精灵图。")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        } else {
                            ForEach(codexPets) { pet in
                                HStack(spacing: 10) {
                                    Image(systemName: "pawprint.fill")
                                        .foregroundColor(Color(nsColor: style.accent))
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text("\(pet.displayName)（\(pet.id)）").font(.system(size: 13, weight: .medium))
                                        if !pet.description.isEmpty {
                                            Text(pet.description).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                                        }
                                    }
                                    Spacer()
                                    Button("一键导入") {
                                        do {
                                            try style.importCodexPet(pet)
                                            importSuccessTip = "已导入 Codex 宠物「\(pet.displayName)」，检索和复盘时会自动互动！"
                                        } catch {
                                            failMessage = "导入 Codex 宠物失败：\(error.localizedDescription)"
                                            failed = true
                                        }
                                    }.buttonStyle(.borderedProminent).controlSize(.small)
                                }
                                .padding(10)
                                .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 9))
                            }
                        }
                    }

                    // 动效状态试看
                    VStack(alignment: .leading, spacing: 6) {
                        Text("试看不同工作状态动效").font(.subheadline.weight(.semibold))
                        HStack(spacing: 6) {
                            ForEach(CompanionActivity.allCases, id: \.self) { act in
                                Button {
                                    previewActivity = act
                                } label: {
                                    Text(act.rawValue)
                                        .font(.system(size: 12, weight: previewActivity == act ? .semibold : .regular))
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 5)
                                        .background(
                                            previewActivity == act
                                                ? Color(nsColor: style.accent).opacity(0.2)
                                                : Color.primary.opacity(0.05),
                                            in: Capsule()
                                        )
                                }.buttonStyle(.plain)
                            }
                        }
                    }

                    if style.avatar == 6 && style.animatedFrames.isEmpty {
                        Toggle("圆形裁剪（关闭后使用圆角方形）", isOn: $style.round)
                        Slider(value: $style.zoom, in: 1...3) { Text("缩放") }
                        Slider(value: $style.panX, in: -1...1) { Text("水平") }
                        Slider(value: $style.panY, in: -1...1) { Text("垂直") }
                    }

                    Text("所有图片与宠物素材均仅保存在本机应用目录，不会上传或修改你的原文件。")
                        .font(.caption)
                        .foregroundStyle(.secondary)

                    Button("恢复默认外观") {
                        style.theme = 0; style.avatar = 0; style.round = true
                        style.panX = 0; style.panY = 0; style.zoom = 1
                        style.custom = 0x7741dd; style.petName = ""
                        importSuccessTip = ""
                    }
                }
            }.padding(22)
        }
        .onAppear {
            DispatchQueue.global(qos: .userInitiated).async {
                let found = CodexPetPack.discoverInstalled()
                DispatchQueue.main.async { codexPets = found }
            }
        }
        .alert(failMessage, isPresented: $failed) { Button("好") {} }
    }
}

// MARK: - 侧栏与首页状态

final class StudioState: ObservableObject {
    static let pages = ["记忆检索","智能复盘","文件历史","过程记忆","云归档","首页"]
    static let icons = ["magnifyingglass","sparkles","clock.arrow.circlepath","square.3.layers.3d","cloud","house"]
    @Published var page = 5
    @Published var recent: [TimelineItem] = []
    @Published var recentProjects: [String] = []
    @Published var status = "正在读取本地时间线…"
    @Published var compact = false
    var select: (Int) -> Void = { _ in }
    var ask: (String, Int) -> Void = { _, _ in }
    var open: (TimelineItem) -> Void = { _ in }
    var settings: (SettingsWindowController.Section) -> Void = { _ in }
}

// MARK: - 苹果风带 Hover 反馈的侧栏项

private struct RailNavButton: View {
    let title: String
    let icon: String
    let active: Bool
    let compact: Bool
    let accent: Color
    let action: () -> Void

    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 11) {
                Image(systemName: icon)
                    .font(.system(size: 14, weight: active ? .semibold : .regular))
                    .frame(width: 20)
                    .foregroundColor(active ? accent : (hovering ? .primary : .secondary))
                if !compact {
                    Text(title)
                        .font(.system(size: 14, weight: active ? .semibold : .medium))
                        .foregroundColor(active ? .primary : (hovering ? .primary : .primary.opacity(0.86)))
                        .lineLimit(1)
                }
            }
            .padding(.horizontal, 10)
            .frame(maxWidth: .infinity, minHeight: PDMDesign.navigationRowHeight, alignment: compact ? .center : .leading)
            .background(
                    RoundedRectangle(cornerRadius: PDMDesign.navigationRadius)
                    .fill(active ? accent.opacity(0.16) : (hovering ? accent.opacity(0.08) : .clear))
            )
            .contentShape(RoundedRectangle(cornerRadius: PDMDesign.navigationRadius))
        }
        .buttonStyle(.plain)
        .onHover { over in
            withAnimation(.easeOut(duration: 0.12)) { hovering = over }
        }
        .help(title)
        .accessibilityLabel(title)
    }
}

struct StudioRail: View {
    @ObservedObject var state: StudioState
    @ObservedObject var style = StudioStyle.shared
    @ObservedObject var companion = StudioCompanion.shared
    @State private var dockHover = false

    var body: some View {
        let color = Color(nsColor: style.accent)
        VStack(alignment: .leading, spacing: 5) {
            if !state.compact {
                Text("个人数字记忆")
                    .font(.system(size: 17, weight: .semibold))
                    .padding(.horizontal, 12)
                    .padding(.top, 8)
                    .padding(.bottom, 10)
            }
            ForEach([5, 0, 1, 3, 2, 4], id: \.self) { i in
                RailNavButton(
                    title: StudioState.pages[i],
                    icon: StudioState.icons[i],
                    active: state.page == i,
                    compact: state.compact,
                    accent: color
                ) {
                    state.select(i)
                }
            }

            Spacer()

            // 在非首页工作台时，在侧栏底部展示迷你虚拟伴侣实时同步状态
            if state.page != 5 && style.avatar != 7 {
                Button { state.settings(.appearance) } label: {
                    HStack(spacing: 10) {
                        Emblem(size: state.compact ? 32 : 36)
                        if !state.compact {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(style.petName.isEmpty ? "记忆伴侣" : style.petName)
                                    .font(.system(size: 12.5, weight: .semibold))
                                    .lineLimit(1)
                                HStack(spacing: 5) {
                                    Circle()
                                        .fill(companion.activity.badgeColor)
                                        .frame(width: 6, height: 6)
                                    Text(companion.caption.isEmpty ? companion.activity.defaultCaption : companion.caption)
                                        .font(.system(size: 11))
                                        .foregroundStyle(.secondary)
                                        .lineLimit(1)
                                }
                            }
                            Spacer(minLength: 0)
                        }
                    }
                    .padding(.horizontal, state.compact ? 4 : 10)
                    .padding(.vertical, 8)
                    .frame(maxWidth: .infinity, alignment: state.compact ? .center : .leading)
                    .background(
                        RoundedRectangle(cornerRadius: 12)
                            .fill(dockHover ? color.opacity(0.12) : color.opacity(0.055))
                    )
                    .contentShape(RoundedRectangle(cornerRadius: 12))
                }
                .buttonStyle(.plain)
                .onHover { over in withAnimation(.easeOut(duration: 0.12)) { dockHover = over } }
                .help("点击自定义虚拟人物与宠物")
                .padding(.bottom, 4)
            }

            Divider().opacity(0.6).padding(.vertical, 4)

            RailNavButton(
                title: "外观与个性化",
                icon: "paintpalette",
                active: false,
                compact: state.compact,
                accent: color
            ) {
                state.settings(.appearance)
            }

            RailNavButton(
                title: "设置",
                icon: "gearshape",
                active: false,
                compact: state.compact,
                accent: color
            ) {
                state.settings(.general)
            }
            .keyboardShortcut(",", modifiers: .command)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 14)
        .background(.regularMaterial)
        .background(Color(nsColor: PDMDesign.railTint).opacity(0.72))
        .overlay(alignment: .trailing) {
            Rectangle()
                .fill(Color(nsColor: PDMDesign.line))
                .frame(width: 1)
        }
    }
}

// MARK: - 首页胶囊按钮与最近记忆行

private struct HomeCapsuleButton: View {
    let title: String
    let icon: String
    let accent: Color
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 6) {
                Image(systemName: icon)
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundColor(accent)
                Text(title)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundColor(.primary)
                    .lineLimit(1)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 8)
            .background(
                Capsule()
                    .fill(hovering ? accent.opacity(0.13) : accent.opacity(0.065))
            )
            .overlay(
                Capsule()
                    .stroke(accent.opacity(hovering ? 0.35 : 0.14), lineWidth: 0.8)
            )
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .onHover { over in withAnimation(.easeOut(duration: 0.12)) { hovering = over } }
    }
}

private struct RecentMemoryRow: View {
    let item: TimelineItem
    let accent: Color
    let action: () -> Void
    @State private var hovering = false

    private static let isoWithFrac: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()
    private static let isoBasic: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()
    private static let timeOnly: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm"
        return f
    }()
    private static let monthDayTime: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "M月d日 HH:mm"
        return f
    }()

    private var friendlyTime: String {
        let raw = item.timestamp.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty, raw != "-" else { return "" }
        let date = Self.isoWithFrac.date(from: raw) ?? Self.isoBasic.date(from: raw)
        guard let date else { return String(raw.prefix(16)).replacingOccurrences(of: "T", with: " ") }
        let cal = Calendar.current
        if cal.isDateInToday(date) {
            return "今天 " + Self.timeOnly.string(from: date)
        } else if cal.isDateInYesterday(date) {
            return "昨天 " + Self.timeOnly.string(from: date)
        }
        return Self.monthDayTime.string(from: date)
    }

    var body: some View {
        Button(action: action) {
            HStack(spacing: 12) {
                Image(systemName: "doc.text")
                    .font(.system(size: 14))
                    .foregroundColor(accent)
                    .frame(width: 28, height: 28)
                    .background(accent.opacity(0.09), in: RoundedRectangle(cornerRadius: 7))
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.title.isEmpty ? item.project : item.title)
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundColor(.primary)
                        .lineLimit(1)
                    Text(CandidateMeta.prettySourceName(item.source))
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                Spacer()
                Text(friendlyTime)
                    .font(.system(size: 12).monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 11)
            .background(hovering ? accent.opacity(0.07) : .clear)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { over in withAnimation(.easeOut(duration: 0.1)) { hovering = over } }
    }
}

struct StudioHome: View {
    @ObservedObject var state: StudioState
    @ObservedObject var style = StudioStyle.shared
    @ObservedObject var companion = StudioCompanion.shared
    @State private var query = ""
    @State private var days = 30
    @State private var search = false
    @FocusState private var inputFocused: Bool

    private func submit() {
        let text = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if !text.isEmpty { state.ask(text, search ? -1 : days) }
    }

    private var daysLabel: String {
        switch days {
        case 1: return "近 24 小时"
        case 7: return "近 7 天"
        case 30: return "近 30 天"
        default: return "全部时间"
        }
    }

    var body: some View {
        let color = Color(nsColor: style.accent)
        ScrollView {
            VStack(spacing: 20) {
                // 首页虚拟伴侣
                if style.avatar != 7 {
                    VStack(spacing: 8) {
                        Button { state.settings(.appearance) } label: {
                            Emblem(size: 86, showEditBadgeOnHover: true)
                        }
                        .buttonStyle(.plain)
                        .help("点击自定义虚拟人物、导入 Codex / Muse 宠物")

                        if !style.petName.isEmpty || companion.activity != .idle {
                            HStack(spacing: 5) {
                                Circle()
                                    .fill(companion.activity.badgeColor)
                                    .frame(width: 6, height: 6)
                                Text(
                                    !companion.caption.isEmpty
                                        ? companion.caption
                                        : (style.petName.isEmpty ? companion.activity.defaultCaption : "\(style.petName) · \(companion.activity.defaultCaption)")
                                )
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(.secondary)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 3)
                            .background(color.opacity(0.07), in: Capsule())
                        }
                    }
                }

                TimelineView(.periodic(from: .now, by: 60)) { context in
                    let hour = Calendar.current.component(.hour, from: context.date)
                    Text((hour < 6 ? "夜深了" : hour < 12 ? "上午好" : hour < 18 ? "下午好" : "晚上好") + "，今天想回忆什么？")
                        .font(.system(size: 27, weight: .semibold))
                }

                // 苹果风中央提问框
                VStack(spacing: 14) {
                    TextField(
                        search ? "输入关键词、文件名或项目名精准查原文…" : "向你的个人记忆提问，例如「这两天我做了什么」…",
                        text: $query
                    )
                    .font(.system(size: 16.5))
                    .textFieldStyle(.plain)
                    .focused($inputFocused)
                    .onSubmit(submit)

                    HStack(spacing: 8) {
                        // 带图标的「智能复盘 / 记忆检索」模式菜单
                        Menu {
                            Button { search = false } label: {
                                Label("智能复盘（按时间汇总与梳理）", systemImage: "sparkles")
                            }
                            Button { search = true } label: {
                                Label("记忆检索（精准查关键词与原文）", systemImage: "magnifyingglass")
                            }
                        } label: {
                            Label(search ? "记忆检索" : "智能复盘", systemImage: search ? "magnifyingglass" : "sparkles")
                                .font(.system(size: 13, weight: .medium))
                        }
                        .menuStyle(.borderlessButton)
                        .foregroundColor(color)
                        .padding(.horizontal, 11)
                        .padding(.vertical, 5)
                        .background(color.opacity(0.11), in: Capsule())
                        .fixedSize()

                        // 智能复盘时间范围菜单
                        if !search {
                            Menu {
                                Button("近 24 小时") { days = 1 }
                                Button("近 7 天") { days = 7 }
                                Button("近 30 天") { days = 30 }
                                Button("全部时间") { days = 0 }
                            } label: {
                                Text(daysLabel)
                                    .font(.system(size: 12.5, weight: .medium))
                            }
                            .menuStyle(.borderlessButton)
                            .foregroundColor(.secondary)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(Color.primary.opacity(0.055), in: Capsule())
                            .fixedSize()
                        }

                        Spacer()

                        Button(action: submit) {
                            Image(systemName: "arrow.up.circle.fill")
                                .font(.system(size: 34))
                                .foregroundColor(query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? color.opacity(0.35) : color)
                        }
                        .buttonStyle(.plain)
                        .help("提交")
                        .disabled(query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                }
                .padding(.horizontal, 18)
                .padding(.vertical, 16)
                .background(Color(nsColor: PDMDesign.surface), in: RoundedRectangle(cornerRadius: 20))
                .overlay(
                    RoundedRectangle(cornerRadius: 20)
                        .stroke(inputFocused ? color.opacity(0.55) : color.opacity(0.24), lineWidth: inputFocused ? 1.5 : 1)
                )
                .shadow(color: Color.black.opacity(inputFocused ? 0.12 : 0.07), radius: inputFocused ? 16 : 12, y: 4)

                // 随模式联动的快捷胶囊
                HStack(spacing: 10) {
                    if !search {
                        HomeCapsuleButton(title: "近 24 小时做了什么", icon: "calendar", accent: color) {
                            state.ask("近 24 小时做了什么？", 1)
                        }
                        HomeCapsuleButton(title: "近 7 天复盘", icon: "chart.bar", accent: color) {
                            state.ask("总结最近一周的进展和待办", 7)
                        }
                        HomeCapsuleButton(title: "本周文档变化", icon: "doc.text.magnifyingglass", accent: color) {
                            state.ask("总结最近一周的文档变化与关键修改", 7)
                        }
                    } else {
                        let projects = Array(state.recentProjects.prefix(2))
                        if !projects.isEmpty {
                            ForEach(projects, id: \.self) { proj in
                                HomeCapsuleButton(title: "搜「\(proj)」", icon: "magnifyingglass", accent: color) {
                                    state.ask(proj, -1)
                                }
                            }
                        } else {
                            HomeCapsuleButton(title: "浏览全部记忆", icon: "magnifyingglass", accent: color) {
                                state.select(0)
                            }
                        }
                        HomeCapsuleButton(title: "查找文件历史", icon: "folder", accent: color) {
                            state.select(2)
                        }
                        HomeCapsuleButton(title: "查看过程记忆", icon: "square.3.layers.3d", accent: color) {
                            state.select(3)
                        }
                    }
                }

                // 最近记忆
                HStack {
                    Text("最近记忆").font(.system(size: 18, weight: .bold))
                    Spacer()
                    Button("查看全部") { state.select(0) }
                        .buttonStyle(.link)
                        .foregroundStyle(color)
                }.padding(.top, 8)

                if state.recent.isEmpty {
                    VStack(spacing: 10) {
                        Text(state.status).foregroundStyle(.secondary)
                        Button("前往数据来源与授权") { state.settings(.sources) }
                    }.padding(.vertical, 12)
                } else {
                    VStack(spacing: 0) {
                        ForEach(Array(state.recent.enumerated()), id: \.element.id) { idx, item in
                            RecentMemoryRow(item: item, accent: color) {
                                state.open(item)
                            }
                            if idx < state.recent.count - 1 {
                                Divider().padding(.leading, 54).opacity(0.6)
                            }
                        }
                    }
                    .background(Color(nsColor: PDMDesign.surface), in: RoundedRectangle(cornerRadius: PDMDesign.cardRadius))
                    .overlay(RoundedRectangle(cornerRadius: PDMDesign.cardRadius).stroke(Color(nsColor: PDMDesign.line), lineWidth: 0.8))
                    .shadow(color: Color.black.opacity(0.06), radius: 12, y: 4)
                    .clipShape(RoundedRectangle(cornerRadius: PDMDesign.cardRadius))
                }
            }
            .frame(maxWidth: 780)
            .padding(.horizontal, 32)
            .padding(.vertical, 26)
            .frame(maxWidth: .infinity)
            .background(Color(nsColor: PDMDesign.canvas))
        }
        .tint(color)
    }
}

// MARK: - 过程记忆活动分布轴

struct SessionAxis: View {
    struct Event {
        let label: String
        let start: Date
        let duration: Int
        let title: String
        let index: Int
    }
    let events: [Event]
    let jump: (Int) -> Void
    @ObservedObject var style = StudioStyle.shared

    var body: some View {
        let sorted = events.sorted { $0.start < $1.start }
        let start = sorted.first?.start ?? Date()
        let end = sorted.map { $0.start.addingTimeInterval(Double(max(1, $0.duration))) }.max() ?? start
        let span = max(1, end.timeIntervalSince(start))
        var seen = Set<String>()
        let names = sorted.map(\.label).filter { seen.insert($0).inserted }
        let lanes = names.count > 3 ? Array(names.prefix(2)) + ["其他"] : names
        VStack(spacing: 5) {
            HStack {
                Text(start, style: .time)
                Spacer()
                Text("活动分布 · 点击跳转")
                Spacer()
                Text(end, style: .time)
            }.font(.caption).foregroundStyle(.secondary)
            ForEach(lanes.indices, id: \.self) { i in
                HStack {
                    Text(lanes[i]).lineLimit(1).frame(width: 86, alignment: .leading)
                    GeometryReader { g in
                        let width = max(0, g.size.width - 8)
                        RoundedRectangle(cornerRadius: 4).fill(Color.secondary.opacity(0.08))
                        ForEach(sorted.filter { event in
                            i == 2 ? !names.prefix(2).contains(event.label) : event.label == lanes[i]
                        }, id: \.index) { event in
                            Button { jump(event.index) } label: {
                                RoundedRectangle(cornerRadius: 4).fill([Color(nsColor: style.accent), .blue, .teal][i].opacity(0.78))
                                    .frame(width: max(8, width * Double(event.duration) / span), height: 14)
                            }.buttonStyle(.plain).help(event.title).accessibilityLabel(event.title)
                            .offset(x: width * event.start.timeIntervalSince(start) / span)
                        }
                    }.frame(height: 14)
                }
            }
        }.padding(10).background(Color(nsColor: style.accent).opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
    }
}

// MARK: - 文件历史并排差异对比

struct PairedChanges: View {
    let rows: [DiffLineItem]
    var body: some View {
        VStack(spacing: 4) {
            HStack {
                Text("旧版本").frame(maxWidth: .infinity)
                Text("新版本").frame(maxWidth: .infinity)
            }.font(.headline)
            ScrollView {
                LazyVStack(spacing: 2) {
                    ForEach(rows.indices, id: \.self) { i in
                        let row = rows[i]
                        let added = ["add", "added", "+"].contains(row.kind.lowercased())
                        let removed = ["del", "delete", "remove", "removed", "-"].contains(row.kind.lowercased())
                        HStack(alignment: .top, spacing: 5) {
                            Text(verbatim: added ? "" : row.text).frame(maxWidth: .infinity, alignment: .leading).padding(4)
                                .background(removed ? Color.red.opacity(0.14) : .clear)
                            Text(verbatim: removed ? "" : row.text).frame(maxWidth: .infinity, alignment: .leading).padding(4)
                                .background(added ? Color.green.opacity(0.14) : .clear)
                        }
                    }
                }.font(.system(.body, design: .monospaced)).textSelection(.enabled)
            }
        }
    }
}

extension FileVersionDiffResponse {
    // 当前版本库直接返回 unified_diff。保留原始文本供用户切换回统一差异。
    var pairedRows: [DiffLineItem] {
        guard ok, cellChanges.isEmpty else { return [] }
        if !lines.isEmpty { return lines }
        var inHunk = false
        var rows = [DiffLineItem]()
        for line in unifiedDiff.split(separator: "\n", omittingEmptySubsequences: false) {
            if line.hasPrefix("@@") {
                inHunk = true
                rows.append(DiffLineItem(kind: "hunk", text: String(line)))
            } else if inHunk {
                let kind = line.first == "+" ? "add" : line.first == "-" ? "del" : "context"
                rows.append(DiffLineItem(kind: kind, text: String(line)))
            }
        }
        return rows
    }
}
