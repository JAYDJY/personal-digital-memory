import SwiftUI
import UniformTypeIdentifiers
import ImageIO

final class StudioStyle: ObservableObject {
    static let shared = StudioStyle()
    static let palettes = ["薰衣草紫","冰川蓝","薄荷绿","奶油杏","樱花粉","极简白","深空黑","自定义"]
    static let colors = [0x7741dd,0x166cd0,0x087c64,0xa1591b,0xc23e76,0x48586d,0x97aaff]
    static let symbols = ["circle.hexagongrid.fill","globe.asia.australia.fill","sparkles","cpu.fill","leaf.fill","moon.stars.fill"]
    static let names = ["琉璃结","星球","星光","机器人","新芽","月夜"]
    private let defaults: UserDefaults
    @Published var theme: Int { didSet { save() } }
    @Published var custom: Int { didSet { save() } }
    @Published var avatar: Int { didSet { save(apply:false) } }
    @Published var round: Bool { didSet { save(apply:false) } }
    @Published var zoom: Double { didSet { save(apply:false) } }
    @Published var panX: Double { didSet { save(apply:false) } }
    @Published var panY: Double { didSet { save(apply:false) } }
    @Published private(set) var photo: NSImage?
    var refresh: (() -> Void)?
    var settingsRefresh: (() -> Void)?
    init(_ defaults: UserDefaults = .standard) {
        self.defaults = defaults
        let p = defaults.dictionary(forKey: "PDMStudio") ?? [:]
        theme = min(7,max(0,p["theme"] as? Int ?? 0))
        custom = p["color"] as? Int ?? 0x7741dd
        avatar = min(7,max(0,p["avatar"] as? Int ?? 0))
        round = p["round"] as? Bool ?? true
        zoom = p["zoom"] as? Double ?? 1
        panX = p["x"] as? Double ?? 0
        panY = p["y"] as? Double ?? 0
        photo = defaults.data(forKey:"PDMStudioPhoto").flatMap { NSImage(data:$0) }
    }
    private func save(apply: Bool = true) {
        defaults.set(["theme":theme,"color":custom,"avatar":avatar,"round":round,"zoom":zoom,"x":panX,"y":panY] as [String:Any],forKey:"PDMStudio")
        if apply { refresh?(); settingsRefresh?() }
    }
    var appearance: NSAppearance? {
        theme == 6 ? NSAppearance(named:.darkAqua) : theme == 5 ? NSAppearance(named:.aqua) : nil
    }
    func color(_ index: Int) -> NSColor {
        let n = index == 7 ? custom : Self.colors[index]
        return NSColor(srgbRed:CGFloat((n >> 16) & 255)/255, green:CGFloat((n >> 8) & 255)/255, blue:CGFloat(n & 255)/255, alpha:1)
    }
    var accent: NSColor { color(theme) }
    func loadPhoto(_ url: URL) throws {
        let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways:true,
            kCGImageSourceCreateThumbnailWithTransform:true,kCGImageSourceThumbnailMaxPixelSize:384]
        guard let src = CGImageSourceCreateWithURL(url as CFURL,nil),
              let cg = CGImageSourceCreateThumbnailAtIndex(src,0,options as CFDictionary),
              let data = NSBitmapImageRep(cgImage:cg).representation(using:.png,properties:[:])
        else { throw CocoaError(.fileReadCorruptFile) }
        defaults.set(data,forKey:"PDMStudioPhoto")
        photo = NSImage(data:data)
        zoom = 1; panX = 0; panY = 0; avatar = 6
    }
    func clearPhoto() {
        defaults.removeObject(forKey:"PDMStudioPhoto")
        photo = nil
        if avatar == 6 { avatar = 0 }
    }
}

struct Emblem: View {
    @ObservedObject var style = StudioStyle.shared
    var size: CGFloat
    var body: some View {
        let tint = Color(nsColor:style.accent)
        ZStack {
            if style.avatar == 6, let photo = style.photo {
                let ratio = photo.size.width / max(1,photo.size.height)
                let w = size * max(1,ratio) * style.zoom
                let h = size * max(1,1/ratio) * style.zoom
                Image(nsImage:photo).resizable().frame(width:w,height:h)
                    .offset(x:(w-size)*style.panX/2,y:(h-size)*style.panY/2)
                    .frame(width:size,height:size)
                    .clipShape(RoundedRectangle(cornerRadius:style.round ? size/2 : size/4))
            } else if style.avatar == 0 {
                ForEach(0..<3) { i in
                    Ellipse().stroke(LinearGradient(colors:[tint.opacity(0.3),tint,.cyan.opacity(0.55),tint.opacity(0.5)],startPoint:.topLeading,endPoint:.bottomTrailing),lineWidth:size*0.095)
                        .frame(width:size*0.42,height:size*0.95).rotationEffect(.degrees(Double(i*60+25)))
                }
            } else if style.avatar == 3 {
                ZStack {
                    RoundedRectangle(cornerRadius:size*0.22).fill(tint.gradient)
                        .frame(width:size*0.94,height:size*0.69)
                    Capsule().fill(.white.opacity(0.9)).frame(width:size*0.73,height:size*0.34)
                    HStack(spacing:size*0.21) {
                        ForEach(0..<2) { _ in Capsule().fill(tint).frame(width:size*0.095,height:size*0.15) }
                    }
                    Circle().fill(tint).frame(width:size*0.13).offset(y:-size*0.44)
                }
            } else if style.avatar < 6 {
                Image(systemName:StudioStyle.symbols[style.avatar]).font(.system(size:size*0.78)).foregroundStyle(tint.gradient)
            }
        }.frame(width:size,height:size).shadow(color:tint.opacity(0.18),radius:6,y:4)
    }
}

struct StudioPreferences: View {
    @ObservedObject var style = StudioStyle.shared
    @State private var failed = false
    var body: some View {
        ScrollView {
            VStack(alignment:.leading,spacing:18) {
                Text("外观与个性化").font(.title.bold())
                Text("主题颜色").font(.headline)
                LazyVGrid(columns:Array(repeating:GridItem(.flexible()),count:4),spacing:12) {
                    ForEach(0..<8) { i in
                        Button { style.theme = i } label: {
                            HStack {
                                Circle().fill(Color(nsColor:style.color(i))).frame(width:17,height:17)
                                Text(StudioStyle.palettes[i])
                                if style.theme == i { Image(systemName:"checkmark") }
                            }.frame(maxWidth:.infinity).padding(.vertical,8)
                            .background(Color(nsColor:style.color(i)).opacity(style.theme == i ? 0.22 : 0.06),in:RoundedRectangle(cornerRadius:9))
                        }.buttonStyle(.plain)
                    }
                }
                if style.theme == 7 {
                    ColorPicker("自定义颜色",selection:Binding(get:{ Color(nsColor:style.accent) },set:{ value in
                        guard let c = NSColor(value).usingColorSpace(.sRGB) else {return}
                        style.custom = Int(c.redComponent*255)*65536 + Int(c.greenComponent*255)*256 + Int(c.blueComponent*255)
                    }),supportsOpacity:false)
                }
                Divider()
                Text("首页头像").font(.headline)
                HStack(spacing:22) {
                    Emblem(size:96)
                    VStack(alignment:.leading,spacing:14) {
                        Picker("图案",selection:$style.avatar) {
                            ForEach(0..<6) { i in Text(StudioStyle.names[i]).tag(i) }
                            if style.photo != nil { Text("我的照片").tag(6) }
                            Text("隐藏头像").tag(7)
                        }.frame(width:200)
                        HStack {
                            Button("导入照片…") {
                                let panel = NSOpenPanel()
                                panel.allowedContentTypes = [.png,.jpeg,.heic]
                                if panel.runModal() == .OK, let url = panel.url {
                                    do { try style.loadPhoto(url) } catch { failed = true }
                                }
                            }
                            if style.photo != nil { Button("移除照片") { style.clearPhoto() } }
                        }
                    }
                }
                if style.avatar == 6 {
                    Toggle("圆形裁剪（关闭后使用圆角方形）",isOn:$style.round)
                    Slider(value:$style.zoom,in:1...3) { Text("缩放") }
                    Slider(value:$style.panX,in:-1...1) { Text("水平") }
                    Slider(value:$style.panY,in:-1...1) { Text("垂直") }
                }
                Text("照片仅保存本地缩略图。移除照片不会影响原文件。").foregroundStyle(.secondary)
                Button("恢复默认外观") {
                    style.theme = 0; style.avatar = 0; style.round = true
                    style.panX = 0; style.panY = 0; style.zoom = 1; style.custom = 0x7741dd
                }
            }.padding(24)
        }.alert("无法读取图片，请选择有效的 PNG、JPEG 或 HEIC 文件。",isPresented:$failed) { Button("好") {} }
    }
}

final class StudioState: ObservableObject {
    static let pages = ["记忆检索","智能复盘","文件历史","过程记忆","云归档","首页"]
    static let icons = ["magnifyingglass","sparkles","clock.arrow.circlepath","square.3.layers.3d","cloud","house"]
    @Published var page = 5
    @Published var recent: [TimelineItem] = []
    @Published var status = "正在读取本地时间线…"
    @Published var compact = false
    var select: (Int) -> Void = { _ in }
    var ask: (String,Int) -> Void = { _,_ in }
    var open: (TimelineItem) -> Void = { _ in }
    var settings: (SettingsWindowController.Section) -> Void = { _ in }
}

struct StudioRail: View {
    @ObservedObject var state: StudioState
    @ObservedObject var style = StudioStyle.shared
    var body: some View {
        let color = Color(nsColor:style.accent)
        VStack(alignment:.leading,spacing:6) {
            if !state.compact { Text("个人数字记忆").font(.title3.bold()).padding(12) }
            ForEach([5,0,1,3,2,4], id: \.self) { i in
                Button { state.select(i) } label: {
                    HStack(spacing:12) {
                        Image(systemName:StudioState.icons[i]).frame(width:20).foregroundColor(state.page == i ? color : .secondary)
                        if !state.compact { Text(StudioState.pages[i]) }
                    }.padding(.horizontal,10).frame(maxWidth:.infinity,minHeight:40,alignment:.leading)
                    .background(state.page == i ? color.opacity(0.17) : .clear,in:RoundedRectangle(cornerRadius:10))
                    .contentShape(Rectangle())
                }.help(StudioState.pages[i]).accessibilityLabel(StudioState.pages[i])
            }
            Spacer()
            Divider()
            Button { state.settings(.appearance) } label: {
                HStack { Image(systemName:"paintpalette"); if !state.compact { Text("外观与个性化") } }.padding(10)
            }.help("外观与个性化")
            Button { state.settings(.general) } label: {
                HStack { Image(systemName:"gearshape"); if !state.compact { Text("设置") } }.padding(10)
            }.help("设置").keyboardShortcut(",",modifiers:.command)
        }.buttonStyle(.plain).font(.system(size:14,weight:.medium)).padding(.horizontal,10).padding(.vertical,16)
        .background(color.opacity(0.09))
    }
}

struct StudioHome: View {
    @ObservedObject var state: StudioState
    @ObservedObject var style = StudioStyle.shared
    @State private var query = ""
    @State private var days = 30
    @State private var search = false
    private func submit() {
        let text = query.trimmingCharacters(in:.whitespacesAndNewlines)
        if !text.isEmpty { state.ask(text,search ? -1 : days) }
    }
    var body: some View {
        let color = Color(nsColor:style.accent)
        ScrollView {
            VStack(spacing:20) {
                if style.avatar != 7 {
                    Button { state.settings(.appearance) } label: { Emblem(size:78) }.buttonStyle(.plain).help("更换头像")
                }
                TimelineView(.periodic(from:.now,by:60)) { context in
                    let hour = Calendar.current.component(.hour,from:context.date)
                    Text((hour < 6 ? "夜深了" : hour < 12 ? "上午好" : hour < 18 ? "下午好" : "晚上好") + "，今天想回忆什么？")
                        .font(.system(size:28,weight:.semibold))
                }
                VStack(spacing:16) {
                    TextField("向你的个人记忆提问…",text:$query).font(.system(size:17)).textFieldStyle(.plain).onSubmit(submit)
                    HStack {
                        Picker("操作",selection:$search) {
                            Text("本地复盘").tag(false)
                            Text("记忆检索").tag(true)
                        }.labelsHidden().frame(width:110)
                        if !search {
                            Picker("时间",selection:$days) {
                                Text("近 24 小时").tag(1)
                                Text("近 7 天").tag(7)
                                Text("近 30 天").tag(30)
                                Text("全部时间").tag(0)
                            }.labelsHidden().frame(width:106)
                        }
                        Spacer()
                        Button(action:submit) {
                            Image(systemName:"arrow.up.circle.fill").font(.system(size:36)).foregroundColor(color)
                        }.buttonStyle(.plain).help("提交").disabled(query.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty)
                    }
                }.padding(19).background(.background,in:RoundedRectangle(cornerRadius:20))
                .overlay(RoundedRectangle(cornerRadius:20).stroke(color.opacity(0.45)))
                .shadow(color:color.opacity(0.13),radius:12,y:5)
                HStack(spacing:12) {
                    Button { state.ask("近 24 小时做了什么？",1) } label: { Label("近 24 小时做了什么",systemImage:"calendar") }
                    Button { state.ask("总结最近一周的进展和待办",7) } label: { Label("近 7 天复盘",systemImage:"chart.bar") }
                    Button { state.select(2) } label: { Label("查找文件",systemImage:"folder") }
                }.controlSize(.large)
                HStack {
                    Text("最近记忆").font(.title2.bold())
                    Spacer()
                    Button("查看全部") { state.select(0) }.buttonStyle(.link)
                }.padding(.top,10)
                if state.recent.isEmpty {
                    Text(state.status).foregroundStyle(.secondary)
                    Button("数据来源与授权") { state.settings(.sources) }
                }
                VStack(spacing:0) {
                    ForEach(state.recent,id:\.id) { item in
                        Button { state.open(item) } label: {
                            HStack(spacing:12) {
                                Image(systemName:"doc.text").foregroundColor(color)
                                VStack(alignment:.leading,spacing:3) {
                                    Text(item.title.isEmpty ? item.project : item.title).font(.headline).lineLimit(1)
                                    Text(CandidateMeta.prettySourceName(item.source)).foregroundStyle(.secondary)
                                }
                                Spacer()
                                Text(item.timestamp == "-" ? "" : item.timestamp).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                            }.padding(12).contentShape(Rectangle())
                        }.buttonStyle(.plain)
                        Divider()
                    }
                }.background(color.opacity(0.035),in:RoundedRectangle(cornerRadius:12))
            }.frame(maxWidth:810).padding(32).frame(maxWidth:.infinity)
        }.tint(color)
    }
}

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
        let end = sorted.map { $0.start.addingTimeInterval(Double(max(1,$0.duration))) }.max() ?? start
        let span = max(1,end.timeIntervalSince(start))
        var seen = Set<String>()
        let names = sorted.map(\.label).filter { seen.insert($0).inserted }
        let lanes = names.count > 3 ? Array(names.prefix(2)) + ["其他"] : names
        VStack(spacing:5) {
            HStack {
                Text(start,style:.time)
                Spacer()
                Text("活动分布 · 点击跳转")
                Spacer()
                Text(end,style:.time)
            }.font(.caption).foregroundStyle(.secondary)
            ForEach(lanes.indices,id:\.self) { i in
                HStack {
                    Text(lanes[i]).lineLimit(1).frame(width:86,alignment:.leading)
                    GeometryReader { g in
                        let width = max(0,g.size.width-8)
                        RoundedRectangle(cornerRadius:4).fill(Color.secondary.opacity(0.08))
                        ForEach(sorted.filter { event in
                            i == 2 ? !names.prefix(2).contains(event.label) : event.label == lanes[i]
                        },id:\.index) { event in
                            Button { jump(event.index) } label: {
                                RoundedRectangle(cornerRadius:4).fill([Color(nsColor:style.accent),.blue,.teal][i].opacity(0.78))
                                    .frame(width:max(8,width * Double(event.duration)/span),height:14)
                            }.buttonStyle(.plain).help(event.title).accessibilityLabel(event.title)
                            .offset(x:width * event.start.timeIntervalSince(start)/span)
                        }
                    }.frame(height:14)
                }
            }
        }.padding(10).background(Color(nsColor:style.accent).opacity(0.06),in:RoundedRectangle(cornerRadius:10))
    }
}

struct PairedChanges: View {
    let rows: [DiffLineItem]
    var body: some View {
        VStack(spacing:4) {
            HStack {
                Text("旧版本").frame(maxWidth:.infinity)
                Text("新版本").frame(maxWidth:.infinity)
            }.font(.headline)
            ScrollView {
                LazyVStack(spacing:2) {
                    ForEach(rows.indices,id:\.self) { i in
                        let row = rows[i]
                        let added = ["add","added","+"].contains(row.kind.lowercased())
                        let removed = ["del","delete","remove","removed","-"].contains(row.kind.lowercased())
                        HStack(alignment:.top,spacing:5) {
                            Text(verbatim:added ? "" : row.text).frame(maxWidth:.infinity,alignment:.leading).padding(4)
                                .background(removed ? Color.red.opacity(0.14) : .clear)
                            Text(verbatim:removed ? "" : row.text).frame(maxWidth:.infinity,alignment:.leading).padding(4)
                                .background(added ? Color.green.opacity(0.14) : .clear)
                        }
                    }
                }.font(.system(.body,design:.monospaced)).textSelection(.enabled)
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
        for line in unifiedDiff.split(separator:"\n",omittingEmptySubsequences:false) {
            if line.hasPrefix("@@") {
                inHunk = true
                rows.append(DiffLineItem(kind:"hunk",text:String(line)))
            } else if inHunk {
                let kind = line.first == "+" ? "add" : line.first == "-" ? "del" : "context"
                rows.append(DiffLineItem(kind:kind,text:String(line)))
            }
        }
        return rows
    }
}
