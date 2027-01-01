import AppKit

/// M9.1 跨平台前端共用的视觉令牌。
/// Windows 前端使用同名 CSS 变量，避免两端继续各自调整尺寸。
enum PDMDesign {
    static let railWidth: CGFloat = 190
    static let railCompactWidth: CGFloat = 64
    static let contentInset: CGFloat = 20
    static let contentVerticalInset: CGFloat = 16
    static let contentSpacing: CGFloat = 10
    static let navigationRowHeight: CGFloat = 40
    static let navigationRadius: CGFloat = 11
    static let cardRadius: CGFloat = 14
    static let smallRadius: CGFloat = 9
    static let accentTint = NSColor(calibratedRed: 0.36, green: 0.25, blue: 0.82, alpha: 1)
    static let railTint = NSColor(calibratedRed: 0.95, green: 0.94, blue: 0.99, alpha: 1)
    static let surface = NSColor(calibratedWhite: 1.0, alpha: 1)
    static let line = NSColor(calibratedRed: 0.90, green: 0.89, blue: 0.93, alpha: 1)
}
