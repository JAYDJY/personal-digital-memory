import AppKit

let app = NSApplication.shared
// 菜单栏常驻应用，同时首次启动自动拉起搜索窗口
app.setActivationPolicy(.accessory)
let delegate = AppDelegate()
app.delegate = delegate
app.run()
