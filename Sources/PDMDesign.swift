import AppKit

/// M9.1 跨平台前端共用的视觉令牌。
/// Windows 前端使用同名 CSS 变量，避免两端继续各自调整尺寸。
///
/// 颜色使用 AppKit 动态色，在浅色与深色外观间切换时无需重新创建视图。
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

    /// Apple 蓝，跟随系统「强调色」设置，并以 #0071e3 作为默认基准。
    static let accentTint: NSColor = NSColor.controlAccentColor

    /// 侧栏采用极浅冷灰毛玻璃基底，暗色外观切换为深石墨。
    static let railTint: NSColor = dynamicColor(
        light: NSColor(calibratedRed: 0.957, green: 0.961, blue: 0.973, alpha: 1),
        dark: NSColor(calibratedRed: 0.115, green: 0.13, blue: 0.16, alpha: 1)
    )

    /// 右侧工作区背景，卡片本身使用纯白浮雕纸面。
    static let canvas: NSColor = dynamicColor(
        light: NSColor(calibratedRed: 0.957, green: 0.961, blue: 0.973, alpha: 1),
        dark: NSColor(calibratedRed: 0.10, green: 0.115, blue: 0.14, alpha: 1)
    )

    static let surface: NSColor = dynamicColor(
        light: NSColor(calibratedWhite: 1.0, alpha: 1),
        dark: NSColor(calibratedRed: 0.145, green: 0.16, blue: 0.19, alpha: 1)
    )

    /// 低透明、极细分割线，避免原生 NSBox 的生硬套娃感。
    static let line: NSColor = dynamicColor(
        light: NSColor(calibratedRed: 0.059, green: 0.09, blue: 0.16, alpha: 0.07),
        dark: NSColor(calibratedWhite: 1.0, alpha: 0.10)
    )

    static let mutedFill: NSColor = dynamicColor(
        light: NSColor(calibratedRed: 0.945, green: 0.949, blue: 0.957, alpha: 1),
        dark: NSColor(calibratedRed: 0.19, green: 0.205, blue: 0.235, alpha: 1)
    )

    static let cardShadow = NSColor(calibratedWhite: 0.05, alpha: 0.12)

    private static func dynamicColor(light: NSColor, dark: NSColor) -> NSColor {
        NSColor(name: nil) { appearance in
            let match = appearance.bestMatch(from: [.aqua, .darkAqua])
            return match == .darkAqua ? dark : light
        }
    }
}
