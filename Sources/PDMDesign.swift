import AppKit

/// M9.1 跨平台前端共用的视觉令牌。
/// Windows 前端使用同名 CSS 变量，避免两端继续各自调整尺寸。
///
/// 颜色使用 AppKit 动态色。浅色外观会根据 StudioStyle 当前主题注入极轻
/// 的主题氛围，深色外观固定使用高对比深石墨阶梯。
enum PDMDesign {
    static let railWidth: CGFloat = 190
    static let railCompactWidth: CGFloat = 64
    static let contentInset: CGFloat = 24
    static let contentVerticalInset: CGFloat = 20
    static let contentSpacing: CGFloat = 12
    static let navigationRowHeight: CGFloat = 40
    static let navigationRadius: CGFloat = 11
    static let cardRadius: CGFloat = 16
    static let smallRadius: CGFloat = 9

    /// 当前 Studio 主题的强调色，会随着主题选择实时变化。
    static var accentTint: NSColor { StudioStyle.shared.accent }

    /// 侧栏基底。极简白保持冷灰，其余浅色主题注入约 6% 主题淡彩。
    static var railTint: NSColor {
        dynamicStyleColor(
            lightBase: NSColor(srgbRed: 0.957, green: 0.961, blue: 0.973, alpha: 1),
            tintAmount: 0.06,
            dark: NSColor(srgbRed: 0x1c / 255, green: 0x1f / 255, blue: 0x26 / 255, alpha: 1)
        )
    }

    /// 工作区画布。浅色主题只保留约 2.5% 的主题氛围，深色采用 #16181e。
    static var canvas: NSColor {
        dynamicStyleColor(
            lightBase: NSColor(srgbRed: 0.957, green: 0.961, blue: 0.973, alpha: 1),
            tintAmount: 0.025,
            dark: NSColor(srgbRed: 0x16 / 255, green: 0x18 / 255, blue: 0x1e / 255, alpha: 1)
        )
    }

    /// 浮雕卡片纸面。
    static var surface: NSColor {
        dynamicColor(
            light: NSColor(calibratedWhite: 1.0, alpha: 1),
            dark: NSColor(srgbRed: 0x22 / 255, green: 0x26 / 255, blue: 0x30 / 255, alpha: 1)
        )
    }

    /// 低透明、极细分割线，避免原生 NSBox 的生硬套娃感。
    static var line: NSColor {
        dynamicColor(
            light: NSColor(srgbRed: 0.059, green: 0.09, blue: 0.16, alpha: 0.07),
            dark: NSColor(calibratedWhite: 1.0, alpha: 0.12)
        )
    }

    /// 次级胶囊、下拉框与输入框底色。
    static var mutedFill: NSColor {
        dynamicColor(
            light: NSColor(srgbRed: 0.945, green: 0.949, blue: 0.957, alpha: 1),
            dark: NSColor(srgbRed: 0x2d / 255, green: 0x32 / 255, blue: 0x40 / 255, alpha: 1)
        )
    }

    /// 卡片阴影，深色外观使用 rgba(0, 0, 0, 0.45)。
    static var cardShadow: NSColor {
        dynamicColor(
            light: NSColor(calibratedWhite: 0.05, alpha: 0.12),
            dark: NSColor(calibratedWhite: 0.0, alpha: 0.45)
        )
    }

    private static func dynamicColor(light: NSColor, dark: NSColor) -> NSColor {
        NSColor(name: nil) { appearance in
            let match = appearance.bestMatch(from: [.aqua, .darkAqua])
            return match == .darkAqua ? dark : light
        }
    }

    private static func dynamicStyleColor(
        lightBase: NSColor,
        tintAmount: CGFloat,
        dark: NSColor
    ) -> NSColor {
        NSColor(name: nil) { appearance in
            let match = appearance.bestMatch(from: [.aqua, .darkAqua])
            guard match != .darkAqua else { return dark }

            let style = StudioStyle.shared
            // 极简白的侧栏与画布保持纯净冷灰。
            guard style.theme != 5 else { return lightBase }
            return blend(lightBase, with: style.color(style.theme), amount: tintAmount)
        }
    }

    private static func blend(_ base: NSColor, with tint: NSColor, amount: CGFloat) -> NSColor {
        let b = base.usingColorSpace(.sRGB) ?? base
        let t = tint.usingColorSpace(.sRGB) ?? tint
        let a = min(1, max(0, amount))
        return NSColor(
            srgbRed: b.redComponent * (1 - a) + t.redComponent * a,
            green: b.greenComponent * (1 - a) + t.greenComponent * a,
            blue: b.blueComponent * (1 - a) + t.blueComponent * a,
            alpha: 1
        )
    }
}
