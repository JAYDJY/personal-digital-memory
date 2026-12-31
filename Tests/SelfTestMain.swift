import AppKit
import Foundation

@main
struct SelfTestRunner {
    static func assertEqual<T: Equatable>(_ actual: T, _ expected: T, _ message: String) {
        if actual != expected {
            fputs("FAIL: \(message)\n  expected: \(expected)\n  actual:   \(actual)\n", stderr)
            exit(1)
        }
    }

    static func assertTrue(_ cond: Bool, _ message: String) {
        if !cond {
            fputs("FAIL: \(message)\n", stderr)
            exit(1)
        }
    }

    static func main() throws {
        let scriptPath = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : ""
        assertTrue(!scriptPath.isEmpty && FileManager.default.fileExists(atPath: scriptPath), "必须传入真实的 bridge.py 路径")

        // 使用含空格与中文的隔离临时目录 + 纯虚构数据
        let rootTemp = FileManager.default.temporaryDirectory
            .appendingPathComponent("pdm m2 final e2e 测试 \(UUID().uuidString)", isDirectory: true)
        let dataDir = rootTemp.appendingPathComponent("个人数字记忆 演示库", isDirectory: true)
        try FileManager.default.createDirectory(at: dataDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: rootTemp) }

        let dbURL = dataDir.appendingPathComponent("本地 演示.db")
        let jsonlURL = dataDir.appendingPathComponent("demo_events.jsonl")

        let config = BridgeConfig(
            pythonPath: BridgeConfig.detectDefaultPythonPath(),
            bridgeScriptPath: scriptPath,
            databasePath: dbURL.path
        )
        let backend = PythonBridgeBackend(config: config)

        // ========== Part A：M1 核心场景 100% 回归验证 ==========

        // 1. 首次调用初始化
        let initResp = backend.ensureInitialized()
        assertEqual(initResp.status, "UNKNOWN", "空查询初始化应返回 UNKNOWN")
        assertTrue(FileManager.default.fileExists(atPath: dbURL.path), "应自动创建本地 SQLite 库")
        assertTrue(FileManager.default.fileExists(atPath: jsonlURL.path), "应自动创建原始证据文件 demo_events.jsonl")

        // 2. 搜索「土豆兄弟」返回 ASK 并展示两个来源候选，不泄露正文
        let askResp = backend.search(query: "土豆兄弟", selectedId: nil, project: nil)
        assertEqual(askResp.status, "ASK", "搜「土豆兄弟」应返回 ASK")
        assertEqual(askResp.ids, ["Codex:1", "Antigravity:1"], "应返回 Codex:1 与 Antigravity:1 两个来源候选")
        assertEqual(askResp.quote, nil, "ASK 严禁返回正文 quote")
        assertTrue(!(askResp.question ?? "").contains("Brotato"), "ASK 追问文案严禁泄露记录正文 Brotato")
        assertEqual(askResp.displayCandidates.count, 2, "ASK 应附带 2 个候选元数据")

        // 3. 选择 Codex:1 后校验原文
        let foundCodex = backend.search(query: "土豆兄弟", selectedId: "Codex:1", project: nil)
        assertEqual(foundCodex.status, "FOUND", "选择 Codex:1 后应返回 FOUND")
        assertEqual(foundCodex.quote, "Brotato", "应返回原文 Brotato")
        assertEqual(foundCodex.evidenceValid, true, "evidence_valid 应为 true")
        assertEqual(foundCodex.project, "土豆兄弟", "应自动归一项目名为土豆兄弟")

        // 4. 自然中文口语检索
        let colloquialResp = backend.search(query: "请问之前记录的杀戮尖塔内容是什么", selectedId: nil, project: nil)
        assertEqual(colloquialResp.status, "FOUND", "自然中文口语检索杀戮尖塔应返回 FOUND")
        assertEqual(colloquialResp.quote, "Slay the Spire", "应返回原文 Slay the Spire")
        assertEqual(colloquialResp.evidenceValid, true, "evidence_valid 应为 true")

        // 5. 不存在的项目返回 UNKNOWN
        let unknownResp = backend.search(query: "黑神话悟空", selectedId: nil, project: nil)
        assertEqual(unknownResp.status, "UNKNOWN", "不存在的项目应返回 UNKNOWN")
        assertEqual(unknownResp.quote, nil, "UNKNOWN 时 quote 必须为 nil")
        assertEqual(unknownResp.evidenceValid, false, "UNKNOWN 时 evidence_valid 必须为 false")

        // 6. 改动演示原文后严格拒绝引用（UNKNOWN / evidence_valid=false）
        let origDemoText = try String(contentsOf: jsonlURL, encoding: .utf8)
        let tamperedDemoText = origDemoText.replacingOccurrences(of: "\"Slay the Spire\"", with: "\"Slay the Spire TAMPERED\"")
        try tamperedDemoText.write(to: jsonlURL, atomically: true, encoding: .utf8)
        let tamperedResp = backend.search(query: "杀戮尖塔", selectedId: nil, project: nil)
        assertEqual(tamperedResp.status, "UNKNOWN", "原文被篡改后必须拒绝引用并返回 UNKNOWN")
        assertEqual(tamperedResp.evidenceValid, false, "原文被篡改后 evidence_valid 必须为 false")
        assertEqual(tamperedResp.quote, nil, "原文被篡改后 quote 必须为 nil")

        // 恢复演示原文以便继续验证
        try origDemoText.write(to: jsonlURL, atomically: true, encoding: .utf8)

        // ========== Part B：M2 真实 B/C 融合闭环验证 ==========

        // 7. 默认配置：授权目录为空、来源开关关闭、DSH/Claude Code 可用
        let defaultCfg = backend.listConfig()
        assertTrue(defaultCfg.ok, "list_config 应成功")
        assertTrue(defaultCfg.config.authorizedDirs.isEmpty, "默认授权目录必须为空")
        assertTrue(defaultCfg.config.excludedDirs.isEmpty, "默认排除目录必须为空")
        assertEqual(defaultCfg.config.sources["codex"]?.enabled, false, "Codex 默认关闭")
        assertEqual(defaultCfg.config.sources["antigravity"]?.enabled, false, "Antigravity 默认关闭")
        assertEqual(defaultCfg.config.sources["dsh"]?.supported, true, "DSH 应支持")
        assertEqual(defaultCfg.config.sources["claude_code"]?.supported, true, "Claude Code 应支持")

        let emptyImport = backend.importSources()
        assertTrue(emptyImport.ok, "未授权目录时 import_sources 应正常返回提示")
        assertEqual(emptyImport.inserted, 0, "未授权目录时新增必须为 0")
        assertEqual(emptyImport.scannedFiles, 0, "未授权目录时扫描文件必须为 0")

        // 8. 构造虚构 Codex rollout + Antigravity JSONL & Markdown + 排除目录
        let authDir = rootTemp.appendingPathComponent("用户授权导出", isDirectory: true)
        let excludedDir = authDir.appendingPathComponent("敏感排除目录", isDirectory: true)
        try FileManager.default.createDirectory(at: excludedDir, withIntermediateDirectories: true)

        // Codex rollout 格式（带 cwd: /mock/repos/lunar-ledger/app）
        let codexRollout = authDir.appendingPathComponent("rollout-2026-12-29.jsonl")
        let rolloutLines = [
            #"{"timestamp":"2026-12-29T01:00:00Z","type":"session_meta","payload":{"id":"sess-lunar-1","cwd":"/mock/repos/lunar-ledger/app","timestamp":"2026-12-29T01:00:00Z"}}"#,
            #"{"timestamp":"2026-12-29T01:30:00Z","type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"机密正文甲：完成离线账本游标初始化"}]}}"#
        ].joined(separator: "\n") + "\n"
        try rolloutLines.write(to: codexRollout, atomically: true, encoding: .utf8)

        // Antigravity JSONL（带项目驼峰名 LunarLedger，跨来源同项目冲突）
        let agyJsonl = authDir.appendingPathComponent("antigravity_session.jsonl")
        let agyJsonlLine = #"{"source":"Antigravity","id":"m2-ag-1","project":"LunarLedger","timestamp":"2026-12-29T03:00:00Z","text":"机密正文乙：评审账本导出格式与界面"}"# + "\n"
        try agyJsonlLine.write(to: agyJsonl, atomically: true, encoding: .utf8)

        // Antigravity Markdown 格式
        let agyMd = authDir.appendingPathComponent("antigravity_note.md")
        let agyMdContent = """
        ---
        project: gamma-thesis
        timestamp: 2026-12-29T04:00:00Z
        ---

        ## User
        土卫六 M2 架构验收虚构笔记
        """ + "\n"
        try agyMdContent.write(to: agyMd, atomically: true, encoding: .utf8)

        // 排除目录中的文件，严禁入库
        let secretFile = excludedDir.appendingPathComponent("codex_private.jsonl")
        let secretLine = #"{"source":"Codex","id":"secret-999","text":"绝不应入库的排除记录","project":"隐私排除项目","timestamp":"2026-12-29T05:00:00Z"}"# + "\n"
        try secretLine.write(to: secretFile, atomically: true, encoding: .utf8)

        // 保存配置并首次增量导入
        var newSettings = defaultCfg.config
        newSettings.sources["codex"]?.enabled = true
        newSettings.sources["antigravity"]?.enabled = true
        newSettings.authorizedDirs = [authDir.path]
        newSettings.excludedDirs = [excludedDir.path]

        let savedCfg = backend.saveConfig(newSettings)
        assertTrue(savedCfg.ok, "save_config 应成功")
        assertEqual(savedCfg.config.authorizedDirs.count, 1, "应保存 1 个授权目录")
        assertEqual(savedCfg.config.excludedDirs.count, 1, "应保存 1 个排除目录")

        let imp1 = backend.importSources()
        assertTrue(imp1.ok, "首次增量导入应成功")
        assertEqual(imp1.inserted, 3, "应新增 3 条记录（Codex rollout 1 + Antigravity JSONL 1 + Markdown 1）")
        assertTrue(imp1.excluded >= 1, "排除目录应计入 excluded 统计")

        // 9. 重启/重复导入幂等校验：绝不重复
        let imp2 = backend.importSources()
        assertTrue(imp2.ok, "重复增量导入应成功")
        assertEqual(imp2.inserted, 0, "重复导入绝不能重复入库")

        // 10. 排除目录验证：检索不到且不在项目列表中
        let exclSearch = backend.search(query: "绝不应入库的排除记录", selectedId: nil, project: nil)
        assertEqual(exclSearch.status, "UNKNOWN", "排除目录中的记录绝不能被检索到")

        // 11. 跨路径/驼峰/连字符项目归一 + 正/倒序时间线验证
        let tlDesc = backend.timeline(project: "lunarledger", source: nil, order: "desc", limit: 50)
        assertTrue(tlDesc.ok, "倒序时间线查询应成功")
        assertEqual(tlDesc.items.count, 2, "lunar-ledger 与 LunarLedger 应跨来源归一为 2 条记录")
        assertEqual(tlDesc.items.first?.id, "Antigravity:m2-ag-1", "倒序时较新的 Antigravity 记录应排第一")

        let tlAsc = backend.timeline(project: "lunar-ledger", source: nil, order: "asc", limit: 50)
        assertTrue(tlAsc.ok, "正序时间线查询应成功")
        assertEqual(tlAsc.items.count, 2, "正序时间线应返回 2 条记录")
        assertEqual(tlAsc.items.last?.id, "Antigravity:m2-ag-1", "正序时较新的 Antigravity 记录应排最后")

        // 12. 同项目跨来源冲突带时间意图严格 ASK 且不泄露正文
        let conflictTimeResp = backend.search(query: "最近关于 LunarLedger 做了什么", selectedId: nil, project: nil)
        assertEqual(conflictTimeResp.status, "ASK", "同项目跨来源冲突带时间意图必须返回 ASK")
        assertEqual(conflictTimeResp.quote, nil, "ASK 严禁泄露正文")
        assertTrue(!(conflictTimeResp.question ?? "").contains("机密正文甲"), "ASK 追问不得泄露 Codex 正文")
        assertTrue(!(conflictTimeResp.question ?? "").contains("机密正文乙"), "ASK 追问不得泄露 Antigravity 正文")
        assertEqual(conflictTimeResp.ids.count, 2, "应返回跨来源 2 条候选")

        // 13. 点选 Antigravity 记录校验原文
        let verifiedM2 = backend.search(query: "", selectedId: "Antigravity:m2-ag-1", project: nil)
        assertEqual(verifiedM2.status, "FOUND", "导入记录点选后应校验通过")
        assertEqual(verifiedM2.quote, "机密正文乙：评审账本导出格式与界面", "应返回导入原文")
        assertEqual(verifiedM2.evidenceValid, true, "evidence_valid 应为 true")

        // 14. 按来源清除（仅清除 Codex）+ 全部清除（绝不删除原始文件）+ 清除后可重新导入
        let clrCodex = backend.clearRecords(source: "codex")
        assertTrue(clrCodex.ok, "按来源清除 Codex 应成功")
        assertTrue(clrCodex.deletedCount >= 1, "应至少清除 1 条 Codex 记录")
        assertTrue(FileManager.default.fileExists(atPath: codexRollout.path), "清除记录绝不能删除原始导出文件")

        let reimpCodex = backend.importSources()
        assertTrue(reimpCodex.ok, "清除 Codex 后重新导入应成功")
        assertEqual(reimpCodex.inserted, 1, "重新导入应仅恢复被清除的 1 条 Codex 记录")

        let clrAll = backend.clearRecords(source: "all")
        assertTrue(clrAll.ok, "全部清除应成功")
        assertEqual(clrAll.remainingCount, 0, "全部清除后剩余记录应为 0")
        assertTrue(FileManager.default.fileExists(atPath: agyJsonl.path), "全部清除绝不能删除原始导出文件")

        let reimpAll = backend.importSources()
        assertTrue(reimpAll.ok, "清空后重新导入应成功")
        assertEqual(reimpAll.inserted, 3, "清空后应可完整重新导入全部 3 条记录")

        // ========== Part C：M3 模型预算控制、MCP 共享与体验优化验证 ==========

        // 15. 默认无模型纯离线、云端关闭
        let defaultModelCfg = backend.getModelConfig()
        assertTrue(defaultModelCfg.ok, "get_model_config 应成功")
        assertEqual(defaultModelCfg.config.mode, "auto", "默认模式必须为 auto（无感自动兜底，平时纯本地秒搜）")
        assertEqual(defaultModelCfg.config.ollama.keepAlive, "0", "本地模型默认必须立即卸载（0）避免占内存")
        assertEqual(defaultModelCfg.config.cloud.enabled, false, "云端模型必须默认关闭")
        assertEqual(defaultModelCfg.config.cloud.provider, "deepseek", "云端默认服务商应为 deepseek")
        assertEqual(defaultModelCfg.config.ollama.baseUrl, "http://127.0.0.1:11434", "Ollama 默认地址应为 127.0.0.1:11434")

        // 16. 保存本地 Ollama 配置（含 think=true）
        var ollamaCfg = defaultModelCfg.config
        ollamaCfg.mode = "ollama"
        ollamaCfg.ollama.model = "qwen3:4b"
        ollamaCfg.ollama.think = true
        ollamaCfg.ollama.keepAlive = "15m"
        let savedOllama = backend.saveModelConfig(ollamaCfg)
        assertTrue(savedOllama.ok, "保存 Ollama 配置应成功")
        assertEqual(savedOllama.config.mode, "ollama", "模式应更新为 ollama")
        assertEqual(savedOllama.config.ollama.think, true, "思考模式开关 think=true 应持久化")

        // 17. 云端超预算强制拦截并自动降级回本地离线检索
        var cloudCfg = savedOllama.config
        cloudCfg.mode = "cloud"
        cloudCfg.cloud.enabled = true
        cloudCfg.cloud.apiKeyConfigured = true
        cloudCfg.budget.perCallLimitCny = 0.0001
        cloudCfg.budget.dailyLimitCny = 0.01
        cloudCfg.budget.monthlyLimitCny = 0.10
        let savedCloud = backend.saveModelConfig(cloudCfg)
        assertTrue(savedCloud.ok, "保存云端预算配置应成功")

        let overBudgetCheck = backend.checkBudget(estimatedTokens: 2000, overrideCostCny: 0.05, recordOnAllow: false)
        assertTrue(overBudgetCheck.ok, "check_budget 应成功")
        assertEqual(overBudgetCheck.intercepted, true, "超单次上限必须强制拦截")
        assertEqual(overBudgetCheck.fallbackToOffline, true, "超预算拦截后必须自动降级回本地离线检索")
        assertEqual(overBudgetCheck.effectiveMode, "offline", "降级后生效模式必须为 offline")

        // 注意：步骤 14 已清空演示库并重新导入了 authDir 的 3 条记录，使用其中存在的「土卫六」验证超预算降级本地检索
        let searchUnderOverBudget = backend.search(query: "土卫六", selectedId: nil, project: nil)
        assertEqual(searchUnderOverBudget.status, "FOUND", "超预算降级后核心本地检索仍必须可用")
        assertTrue((searchUnderOverBudget.quote ?? "").contains("土卫六 M2 架构验收虚构笔记"), "超预算降级后原文引用校验仍必须通过")
        assertEqual(searchUnderOverBudget.budgetGuard?.intercepted, true, "搜索响应应携带超预算拦截提示")

        // 恢复默认离线模式并重置统计
        _ = backend.saveModelConfig(ModelBudgetConfig())
        let resetResp = backend.resetUsage()
        assertTrue(resetResp.ok, "reset_usage 应成功")

        // 18. MCP 只读共享默认关闭 + 项目白名单与配置片段生成
        let defaultMCP = backend.getMCPConfig()
        assertTrue(defaultMCP.ok, "get_mcp_config 应成功")
        assertEqual(defaultMCP.config.enabled, false, "MCP 共享必须默认关闭")
        assertEqual(defaultMCP.config.readOnly, true, "MCP 共享必须恒为只读")

        var newMCP = defaultMCP.config
        newMCP.enabled = true
        newMCP.allowedProjects = ["土豆兄弟", "杀戮尖塔"]
        let savedMCP = backend.saveMCPConfig(newMCP)
        assertTrue(savedMCP.ok, "save_mcp_config 应成功")
        assertEqual(savedMCP.config.enabled, true, "MCP 开关应持久化")
        assertTrue(savedMCP.snippets.startCommand.contains("--read-only"), "MCP 启动命令必须包含 --read-only")
        assertTrue(savedMCP.snippets.antigravityJson.contains("personal-digital-memory"), "应生成可复制的客户端 JSON 片段")

        // 19. 体验优化验证：标准目录探测（使用隔离虚构 home，绝不触碰用户真实目录）
        let fakeHome = rootTemp.appendingPathComponent("fake_home", isDirectory: true)
        try FileManager.default.createDirectory(at: fakeHome.appendingPathComponent(".codex/sessions", isDirectory: true), withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: fakeHome.appendingPathComponent(".gemini/antigravity", isDirectory: true), withIntermediateDirectories: true)
        let detectedDirs = ImportSettingsView.detectStandardToolDirectories(homeDirectory: fakeHome.path)
        assertTrue(detectedDirs.count >= 2, "应检测到虚构 home 下的标准 Codex 与 Antigravity 目录")

        // 20. 体验优化验证：仅含 Word/PDF/Excel 文件目录导入返回 0 文件明确提示
        let officeOnlyDir = rootTemp.appendingPathComponent("office_only", isDirectory: true)
        try FileManager.default.createDirectory(at: officeOnlyDir, withIntermediateDirectories: true)
        try "mock pdf".write(to: officeOnlyDir.appendingPathComponent("demo.pdf"), atomically: true, encoding: .utf8)
        var zeroSettings = savedCfg.config
        zeroSettings.authorizedDirs = [officeOnlyDir.path]
        zeroSettings.excludedDirs = []
        _ = backend.saveConfig(zeroSettings)
        let zeroImport = backend.importSources()
        assertTrue(zeroImport.ok, "0 文件导入应正常返回")
        assertEqual(zeroImport.scannedFiles, 0, "纯 PDF 目录应扫描 0 个文件")
        assertTrue(zeroImport.message.contains("Word/PDF/Excel"), "扫描 0 文件时必须明确提示当前格式与后续支持说明")

        // ========== Part D：原生 AppKit UI 视图与热修防撑爆/防撑宽回归自测 ==========
        let _ = NSApplication.shared
        // M8.4 头像与外观使用隔离偏好域，验证重启、失败和删除路径。
        let suite = "pdm-style-test-" + UUID().uuidString
        let prefs = UserDefaults(suiteName:suite)!
        defer { prefs.removePersistentDomain(forName:suite) }
        let style = StudioStyle(prefs)
        let imageURL = dataDir.appendingPathComponent("头像.png")
        let bitmap = NSBitmapImageRep(bitmapDataPlanes:nil,pixelsWide:640,pixelsHigh:480,
            bitsPerSample:8,samplesPerPixel:4,hasAlpha:true,isPlanar:false,colorSpaceName:.deviceRGB,
            bytesPerRow:0,bitsPerPixel:0)!
        try bitmap.representation(using:.png,properties:[:])!.write(to:imageURL)
        try style.loadPhoto(imageURL)
        style.theme = 7
        style.custom = 0x177291
        style.round = false
        style.zoom = 2
        style.panX = 0.25
        let restored = StudioStyle(prefs)
        assertTrue(restored.theme == 7 && restored.custom == 0x177291 && restored.avatar == 6, "自定义颜色和头像应持久化")
        assertTrue(!restored.round && restored.zoom == 2 && restored.panX == 0.25, "头像裁剪应持久化")
        assertTrue(restored.photo?.representations.first?.pixelsWide == 384, "仅保存等比缩略图")
        do {
            try restored.loadPhoto(dbURL)
            assertTrue(false,"非图片不能成为头像")
        } catch { assertTrue(restored.photo != nil,"导入失败不能丢弃原头像") }
        restored.clearPhoto()
        assertTrue(StudioStyle(prefs).photo == nil && FileManager.default.fileExists(atPath:imageURL.path),"移除缩略图不应删除原图")
        let settingsView = ImportSettingsView(bridgeConfig: config)
        assertTrue(settingsView.subviews.count > 0, "ImportSettingsView 应正常构建原生视图树")
        let modelView = ModelBudgetSettingsView(bridgeConfig: config)
        assertTrue(modelView.subviews.count > 0, "ModelBudgetSettingsView 应正常构建原生视图树")
        let mcpView = MCPSettingsView(bridgeConfig: config)
        assertTrue(mcpView.subviews.count > 0, "MCPSettingsView 应正常构建原生视图树")

        let windowController = SearchWindowController(config: config)
        guard let win = windowController.window else {
            fputs("FAIL: SearchWindowController 应正常构建原生窗口\n", stderr)
            exit(1)
        }
        windowController.switchTabForTesting(index: 0)
        let initialWidth = win.frame.width
        let initialHeight = win.frame.height

        // 21. 模拟 200 条候选（含长 UUID）渲染，验证 NSScrollView 兜底绝不撑爆窗口高度或宽度
        let manyCandidates: [CandidateMeta] = (1...200).map { idx in
            let longId = "Codex:rollout-2026-12-29-\(UUID().uuidString)-\(UUID().uuidString)-\(idx)"
            return CandidateMeta(
                id: longId,
                source: "Codex",
                project: "长项目名测试-LunarLedger",
                timestamp: "2026-12-29 16:00:00",
                summary: "项目：长项目名测试 · 编号：\(longId)"
            )
        }
        let ask200 = BridgeResponse(
            status: "ASK",
            ids: manyCandidates.map(\.id),
            question: "命中 200 条候选，请选择：",
            quote: nil,
            evidenceValid: true,
            candidates: manyCandidates
        )
        windowController.renderForTesting(response: ask200, selectedId: nil)
        assertTrue(win.frame.height <= initialHeight + 80, "200 条候选不得撑爆窗口高度（当前 \(win.frame.height)，初始 \(initialHeight)）")
        assertTrue(win.frame.width <= initialWidth + 20, "200 条长 ID 候选不得撑宽窗口（当前 \(win.frame.width)，初始 \(initialWidth)）")

        // 22. 模拟超长 UUID 原文（FOUND + 超预算降级提示）渲染，验证 metaLabel 绝不撑宽窗口且窗口可自由缩放
        let ultraLongUUID = "Antigravity:\(UUID().uuidString)-\(UUID().uuidString)-\(UUID().uuidString)-\(UUID().uuidString)"
        let foundLongUUID = BridgeResponse(
            status: "FOUND",
            ids: [ultraLongUUID],
            question: nil,
            quote: "校验通过的虚构原文引用内容",
            evidenceValid: true,
            source: "Antigravity",
            project: "超长项目名称测试-PersonalDigitalMemory-M3-Verification",
            timestamp: "2026-12-29 16:15:00",
            modelMode: "cloud",
            budgetGuard: BudgetGuardInfo(
                intercepted: true,
                effectiveMode: "offline",
                fallbackToOffline: true,
                reason: "per_call_budget_exceeded",
                message: "已拦截云端调用并自动降级回本地离线检索：本次预估费用超过单次上限。"
            )
        )
        windowController.renderForTesting(response: foundLongUUID, selectedId: ultraLongUUID)
        assertTrue(win.frame.width <= initialWidth + 20, "超长 UUID 原文 metaLabel 不得撑宽窗口（当前 \(win.frame.width)，初始 \(initialWidth)）")

        // 验证窗口依然可自由缩窄至 minSize
        var resizedFrame = win.frame
        resizedFrame.size = NSSize(width: 720, height: 560)
        win.setFrame(resizedFrame, display: false)
        assertTrue(abs(win.frame.width - 720) <= 2 && abs(win.frame.height - 560) <= 2, "点选长 UUID 后窗口必须仍可自由上下左右缩放")

        // ========== Part E：M4 原生 FileHistoryView 协议解码与硬约束 UI 回归自测 ==========

        // 23. 校验 M4 协议数据模型编解码与字段别名兼容性
        let watchJson = """
        {"ok":true,"action":"get_watch_config","config":{"watch_dirs":["/mock/docs"],"excluded_dirs":["/mock/docs/private"]},"backend":"restic","restic_version":"0.20.0","repo_path":"/mock/repo","tracked_files":2,"total_versions":5}
        """.data(using: .utf8)!
        let decodedWatch = try JSONDecoder().decode(WatchConfigResponse.self, from: watchJson)
        assertTrue(decodedWatch.ok, "WatchConfigResponse 解码应成功")
        assertEqual(decodedWatch.config.watchDirs, ["/mock/docs"], "watch_dirs 应正确解码")
        assertEqual(decodedWatch.repoStatus.backend, "restic", "repoStatus.backend 应正确解码")
        assertEqual(decodedWatch.repoStatus.displayBackendName, "Restic 0.20.0", "应展示 Restic 版本号")

        let diffJson = """
        {"ok":true,"action":"diff_file_versions","diff_type":"xlsx","from_version_id":"v1","to_version_id":"v2","summary":"Sheet1!C2: 299 -> 259","cell_changes":[{"sheet":"Sheet1","cell":"C2","old_value":"299","new_value":"259","change_type":"modified"}]}
        """.data(using: .utf8)!
        let decodedDiff = try JSONDecoder().decode(FileVersionDiffResponse.self, from: diffJson)
        assertTrue(decodedDiff.ok, "FileVersionDiffResponse 解码应成功")
        assertEqual(decodedDiff.cellChanges.count, 1, "应解码 1 条 Excel 单元格变更")
        assertEqual(decodedDiff.cellChanges.first?.before, "299", "old_value 别名应映射到 before")
        assertEqual(decodedDiff.cellChanges.first?.after, "259", "new_value 别名应映射到 after")

        let restoreJson = """
        {"ok":true,"action":"restore_file_version","version_id":"v1","mode":"overwrite","restored_path":"/mock/docs/budget.xlsx","expected_sha256":"abcdef0123456789","actual_sha256":"abcdef0123456789","sha256_verified":true,"backup_version_id":"v4-backup"}
        """.data(using: .utf8)!
        let decodedRestore = try JSONDecoder().decode(RestoreFileVersionResponse.self, from: restoreJson)
        assertTrue(decodedRestore.ok && decodedRestore.sha256Verified, "RestoreFileVersionResponse 校验状态应正确解码")
        assertEqual(decodedRestore.backupVersionId, "v4-backup", "覆盖恢复前的自动备份版本 ID 应正确解码")

        // 24. 切换至「文件历史」标签页（M7-1 后索引为 2）并灌入 30 个长名文件 + A/B/C 三版（含缺口标注与 Excel diff），验证硬约束防撑爆/防重叠
        windowController.switchTabForTesting(index: 2)
        let mockFiles: [VersionedFileItem] = (1...30).map { idx in
            VersionedFileItem(
                filePath: "/mock/authorized/very-long-project-folder-name-\(idx)/预算报价表-第\(idx)版-20261229.xlsx",
                project: "土卫六毕设-M4",
                versionCount: 3,
                latestVersionId: "v3-\(idx)",
                latestVersionNumber: 3,
                latestCapturedAt: "2026-12-29 20:15:00",
                latestSizeBytes: 18432,
                hasGap: (idx == 1)
            )
        }
        let mockVersions: [FileVersionItem] = [
            FileVersionItem(
                versionId: "v3",
                filePath: mockFiles[0].filePath,
                versionNumber: 3,
                label: "V3 (当前稿)",
                capturedAt: "2026-12-29 20:15:00",
                sizeBytes: 18432,
                sha256: "3333333333334444444444445555555555556666666666667777777777778888",
                storageBackend: "restic",
                gapDetected: false,
                captureReason: "pre_restore_backup"
            ),
            FileVersionItem(
                versionId: "v2",
                filePath: mockFiles[0].filePath,
                versionNumber: 2,
                label: "V2",
                capturedAt: "2026-12-29 20:10:00",
                sizeBytes: 17920,
                sha256: "2222222222223333333333334444444444445555555555556666666666667777",
                storageBackend: "restic",
                gapDetected: true,
                gapReason: "检测到高频连续修改，中间可能存在未捕获稿件"
            ),
            FileVersionItem(
                versionId: "v1",
                filePath: mockFiles[0].filePath,
                versionNumber: 1,
                label: "V1",
                capturedAt: "2026-12-29 20:00:00",
                sizeBytes: 16384,
                sha256: "1111111111112222222222223333333333334444444444445555555555556666",
                storageBackend: "restic",
                gapDetected: false
            )
        ]
        windowController.fileHistoryView.renderForTesting(
            watchConfig: decodedWatch.config,
            repoStatus: decodedWatch.repoStatus,
            files: mockFiles,
            versions: mockVersions,
            preview: FileVersionPreviewResponse(
                ok: true,
                versionId: "v3",
                fileName: "预算报价表-第1版-20261229.xlsx",
                fileType: "xlsx",
                previewText: "Sheet1!C2 = 259",
                sizeBytes: 18432,
                sha256: mockVersions[0].sha256
            ),
            diff: decodedDiff,
            showDiffMode: true
        )
        win.contentView?.layoutSubtreeIfNeeded()

        assertTrue(windowController.fileHistoryView.currentRepoBadgeText.contains("Restic 0.20.0"), "顶部状态徽章应显示 Restic 0.20.0")
        assertTrue(windowController.fileHistoryView.currentDetailRenderedString.contains("Sheet1!C2"), "两版对比应高亮渲染 Excel 单元格位置 Sheet1!C2")
        assertTrue(windowController.fileHistoryView.currentDetailRenderedString.contains("299") && windowController.fileHistoryView.currentDetailRenderedString.contains("259"), "两版对比应展示 299 -> 259 变更")
        assertTrue(windowController.fileHistoryView.isRestoreActionEnabled, "选中历史版本后恢复操作按钮必须可用")
        assertTrue(win.frame.width <= initialWidth + 20, "文件历史标签页不得撑宽窗口（当前 \(win.frame.width)，初始 \(initialWidth)）")
        assertTrue(win.frame.height <= initialHeight + 80, "文件历史标签页不得撑爆窗口高度（当前 \(win.frame.height)，初始 \(initialHeight)）")

        // 验证在文件历史标签页下窗口依然可自由缩窄至 720x560
        var historyResized = win.frame
        historyResized.size = NSSize(width: 720, height: 560)
        win.setFrame(historyResized, display: false)
        assertTrue(abs(win.frame.width - 720) <= 2 && abs(win.frame.height - 560) <= 2, "文件历史标签页下窗口必须仍可自由缩窄至 720x560")

        // 切回检索标签页验证无异常
        windowController.switchTabForTesting(index: 0)
        win.orderOut(nil)

        // ========== Part F：M4 三合一真实后端端到端闭环（A->B->C 采集 + 预览 + 对比 + 另存/覆盖安全恢复） ==========

        // 25. 通过真实 PythonBridgeBackend 跑通 M4-C (version_store) + M4-B (version_diff) + M4-A 全链路
        let initWatch = backend.getWatchConfig()
        assertTrue(initWatch.ok, "get_watch_config 应成功")
        assertTrue(initWatch.config.watchDirs.isEmpty, "M4 默认授权监听目录必须为空（绝不扫全盘）")

        let m4WatchDir = rootTemp.appendingPathComponent("M4_授权文档目录", isDirectory: true)
        let m4ExclDir = m4WatchDir.appendingPathComponent("私有排除子目录", isDirectory: true)
        try FileManager.default.createDirectory(at: m4ExclDir, withIntermediateDirectories: true)

        let trackedDoc = m4WatchDir.appendingPathComponent("毕设实验记录.md")
        let excludedDoc = m4ExclDir.appendingPathComponent("绝不入库.md")
        try "机密排除内容".write(to: excludedDoc, atomically: true, encoding: .utf8)

        let versionAText = "# 毕设实验记录\n版本：A\n报价：299\n"
        let versionBText = "# 毕设实验记录\n版本：B\n报价：259\n"
        let versionCText = "# 毕设实验记录\n版本：C\n报价：239\n"

        var watchCfg = initWatch.config
        watchCfg.watchDirs = [m4WatchDir.path]
        watchCfg.excludedDirs = [m4ExclDir.path]
        let savedWatch = backend.saveWatchConfig(watchCfg)
        assertTrue(savedWatch.ok, "save_watch_config 应成功")
        assertEqual(savedWatch.config.watchDirs.count, 1, "应保存 1 个 M4 授权目录")

        // 采集版本 A
        try versionAText.write(to: trackedDoc, atomically: true, encoding: .utf8)
        let scanA = backend.scanFileVersions()
        assertTrue(scanA.ok, "首次扫描版本 A 应成功")
        assertEqual(scanA.capturedVersions, 1, "版本 A 应捕获 1 个新版本")
        assertTrue(scanA.excludedFiles >= 1, "排除子目录必须被跳过")

        // 采集版本 B
        try versionBText.write(to: trackedDoc, atomically: true, encoding: .utf8)
        let scanB = backend.scanFileVersions()
        assertTrue(scanB.ok && scanB.capturedVersions == 1, "版本 B 应捕获 1 个新版本")

        // 采集版本 C
        try versionCText.write(to: trackedDoc, atomically: true, encoding: .utf8)
        let scanC = backend.scanFileVersions()
        assertTrue(scanC.ok && scanC.capturedVersions == 1, "版本 C 应捕获 1 个新版本")

        // 列出已追踪文件与 A/B/C 版本时间线
        let trackedList = backend.listVersionedFiles()
        assertTrue(trackedList.ok, "list_versioned_files 应成功")
        assertEqual(trackedList.files.count, 1, "应仅追踪 1 个授权文档（排除目录不得入库）")
        assertEqual(trackedList.files[0].versionCount, 3, "应包含 A/B/C 共 3 个版本")

        let fileVersionsResp = backend.listFileVersions(filePath: trackedList.files[0].filePath)
        assertTrue(fileVersionsResp.ok && fileVersionsResp.versions.count == 3, "list_file_versions 应返回 3 个版本")
        let v3Item = fileVersionsResp.versions[0]
        let v1Item = fileVersionsResp.versions[2]
        assertEqual(v3Item.versionNumber, 3, "倒序首条应为第 3 版")
        assertEqual(v1Item.versionNumber, 1, "倒序末条应为第 1 版")

        // 真实预览第 1 版（从 Restic / local_cas 仓库提取并 SHA-256 校验）
        let previewV1 = backend.previewFileVersion(versionId: v1Item.versionId)
        assertTrue(previewV1.ok, "preview_file_version(V1) 应成功")
        assertTrue(previewV1.previewText.contains("报价：299"), "预览 V1 应还原版本 A 原文（299）")

        // 真实两版对比（V1 -> V3）
        let diffV1V3 = backend.diffFileVersions(fromVersionId: v1Item.versionId, toVersionId: v3Item.versionId)
        assertTrue(diffV1V3.ok, "diff_file_versions(V1 -> V3) 应成功")
        assertTrue(diffV1V3.unifiedDiff.contains("-报价：299") && diffV1V3.unifiedDiff.contains("+报价：239"), "两版对比应准确包含 -报价：299 与 +报价：239")
        assertTrue(diffV1V3.pairedRows.contains { $0.kind == "del" && $0.text.contains("299") } &&
                   diffV1V3.pairedRows.contains { $0.kind == "add" && $0.text.contains("239") }, "并排视图应可读取真实版本库的旧行和新行")

        // 另存为恢复 V1 + SHA-256 逐字节校验
        let copyRestoreTarget = rootTemp.appendingPathComponent("另存恢复-V1.md")
        let copyRestore = backend.restoreFileVersion(versionId: v1Item.versionId, mode: "copy", targetPath: copyRestoreTarget.path)
        assertTrue(copyRestore.ok && copyRestore.sha256Verified, "另存为恢复必须成功且 SHA-256 校验通过")
        let copiedText = try String(contentsOf: copyRestoreTarget, encoding: .utf8)
        assertEqual(copiedText, versionAText, "另存为恢复文件内容必须与版本 A 逐字节一致")

        // 覆盖恢复 V1：必须先为当前稿 C 自动拍「恢复前安全快照」，再覆盖并校验 SHA-256
        let overwriteRestore = backend.restoreFileVersion(versionId: v1Item.versionId, mode: "overwrite", targetPath: nil)
        assertTrue(overwriteRestore.ok && overwriteRestore.sha256Verified, "覆盖恢复必须成功且 SHA-256 校验通过")
        assertTrue(overwriteRestore.backupVersionId != nil && !(overwriteRestore.backupVersionId!.isEmpty), "覆盖恢复前必须生成自动安全快照 backupVersionId")
        let overwrittenText = try String(contentsOf: trackedDoc, encoding: .utf8)
        assertEqual(overwrittenText, versionAText, "覆盖恢复后磁盘文件必须等于版本 A")

        let afterRestoreVersions = backend.listFileVersions(filePath: trackedList.files[0].filePath)
        assertEqual(afterRestoreVersions.versions.count, 4, "覆盖恢复后总版本数应增至 4（含恢复前自动安全快照）")

        // ========== Part G：M5-A 云归档协议编解码、预集成桥接容错与原生 CloudArchiveView 硬约束 UI 自测 ==========

        // 26. 校验 M5 全部协议数据模型解码（覆盖 M5-C 10 动作 + M5-B 2 动作）
        let cloudCfgJson = """
        {"ok":true,"action":"get_cloud_archive_config","config":{"enabled":false,"provider":"gdrive_rclone","remote_name":"gdrive","remote_path":"PersonalDigitalMemory/restic_repo","allowed_upload_projects":["土卫六毕设"],"allowed_upload_dirs":["/mock/docs"],"only_on_ac_power":true,"pause_on_low_battery":true,"low_battery_threshold":20},"restic_available":true,"rclone_available":true,"restic_version":"0.20.0","rclone_version":"1.76.1","queue_pending_count":0}
        """.data(using: .utf8)!
        let decodedCloudCfg = try JSONDecoder().decode(CloudArchiveConfigResponse.self, from: cloudCfgJson)
        assertTrue(decodedCloudCfg.ok, "CloudArchiveConfigResponse 解码应成功")
        assertEqual(decodedCloudCfg.config.enabled, false, "云归档默认开关必须为 false")
        assertEqual(decodedCloudCfg.config.provider, "gdrive_rclone", "默认网盘适配器必须为 gdrive_rclone")
        assertEqual(decodedCloudCfg.config.allowedUploadProjects, ["土卫六毕设"], "allowed_upload_projects 应正确解码")
        assertEqual(decodedCloudCfg.config.onlyOnACPower, true, "only_on_ac_power 应默认 true")

        let powerJson = """
        {"ok":true,"action":"get_power_status","on_ac_power":false,"battery_percent":18,"charging":false,"source":"Battery Power","can_upload_now":false,"reason":"low_battery"}
        """.data(using: .utf8)!
        let decodedPower = try JSONDecoder().decode(PowerStatusInfo.self, from: powerJson)
        assertTrue(decodedPower.ok && !decodedPower.onACPower && decodedPower.batteryPercent == 18, "PowerStatusInfo 应正确解码低电量电池状态")
        assertTrue(decodedPower.displayBadgeText.contains("低电量"), "低电量徽章文案应明确提示低电量")

        let tierNestedJson = """
        {"ok":true,"action":"get_storage_tier_summary","tiers":{"hot_local":{"files":3,"versions":6,"bytes":20480},"synced_both":{"files":2,"versions":4,"bytes":40960},"cold_cloud":{"files":1,"versions":2,"bytes":1048576}},"local_used_bytes":61440,"freed_bytes":1048576}
        """.data(using: .utf8)!
        let decodedTier = try JSONDecoder().decode(StorageTierSummaryResponse.self, from: tierNestedJson)
        assertTrue(decodedTier.ok, "StorageTierSummaryResponse 嵌套格式解码应成功")
        assertEqual(decodedTier.hotLocal.files, 3, "热数据文件数应为 3")
        assertEqual(decodedTier.syncedBoth.versions, 4, "双份同步版本数应为 4")
        assertEqual(decodedTier.coldCloud.bytes, 1048576, "纯云端冷数据字节数应为 1048576")
        assertEqual(decodedTier.freedBytes, 1048576, "已释放空间字节数应为 1048576")

        let tieredSearchJson = """
        {"ok":true,"action":"search_tiered_versions","query":"毕设第1版","items":[{"version_id":"v1","file_path":"/mock/docs/thesis.docx","file_name":"thesis.docx","project":"土卫六毕设","version_number":1,"storage_tier":"cold_cloud","cloud_snapshot_id":"snap-abc12345","remote_provider":"gdrive_rclone","needs_cloud_retrieve":true,"hint":"本地热副本已释放，点击从云端按需取回"}]}
        """.data(using: .utf8)!
        let decodedTieredSearch = try JSONDecoder().decode(TieredSearchResponse.self, from: tieredSearchJson)
        assertTrue(decodedTieredSearch.ok && decodedTieredSearch.items.count == 1, "TieredSearchResponse 解码应成功")
        assertEqual(decodedTieredSearch.items[0].needsCloudRetrieve, true, "冷数据检索项必须标记 needs_cloud_retrieve=true")

        let verifyJson = """
        {"ok":true,"action":"verify_cloud_archive","version_id":"v1","verified":true,"cloud_snapshot_id":"snap-abc12345","expected_sha256":"aaa","actual_sha256":"aaa"}
        """.data(using: .utf8)!
        let decodedVerify = try JSONDecoder().decode(VerifyCloudArchiveResponse.self, from: verifyJson)
        assertTrue(decodedVerify.ok && decodedVerify.verified, "VerifyCloudArchiveResponse 解码应成功")

        let releaseJson = """
        {"ok":true,"action":"release_local_copy","version_id":"v1","released":true,"storage_tier":"cold_cloud","freed_bytes":524288}
        """.data(using: .utf8)!
        let decodedRelease = try JSONDecoder().decode(ReleaseLocalCopyResponse.self, from: releaseJson)
        assertTrue(decodedRelease.ok && decodedRelease.released && decodedRelease.storageTier == "cold_cloud", "ReleaseLocalCopyResponse 解码应成功")

        let retrieveJson = """
        {"ok":true,"action":"retrieve_cloud_version","version_id":"v1","restored_path":"/mock/out/thesis.docx","sha256_verified":true,"expected_sha256":"aaa","actual_sha256":"aaa"}
        """.data(using: .utf8)!
        let decodedRetrieve = try JSONDecoder().decode(RetrieveCloudVersionResponse.self, from: retrieveJson)
        assertTrue(decodedRetrieve.ok && decodedRetrieve.sha256Verified, "RetrieveCloudVersionResponse 解码应成功")

        // 27. 预集成桥接容错：在 M5-C/M5-B 后端尚未合入时调用 12 个桥接动作不崩溃，能优雅返回结构化响应
        let preCfg = backend.getCloudArchiveConfig()
        let prePower = backend.getPowerStatus()
        let preSummary = backend.getStorageTierSummary()
        let preList = backend.listCloudArchives()
        let preSearch = backend.searchTieredVersions(query: "测试")
        assertTrue(preCfg.action == "get_cloud_archive_config" && prePower.action == "get_power_status", "预集成桥接动作名应保持稳定")
        assertTrue(preSummary.action == "get_storage_tier_summary" && preList.action == "list_cloud_archives" && preSearch.action == "search_tiered_versions", "预集成桥接响应应优雅降级无崩溃")

        // 28. 原生 CloudArchiveView 硬约束 UI 自测（过程记忆加入后索引为 7）：默认关闭 + 空队列 + 未校验禁用释放 + 120 条归档条目 + 860/720 缩窄窗口零重叠零撑爆
        var baseFrame = win.frame
        baseFrame.size = NSSize(width: 860, height: 680)
        win.setFrame(baseFrame, display: false)
        windowController.switchTabForTesting(index: 7)

        // 场景 A：默认关闭 + 空队列
        windowController.cloudArchiveView.renderForTesting(
            config: CloudArchiveConfig(),
            power: PowerStatusInfo(ok: true, onACPower: true, batteryPercent: 100, charging: false, source: "AC Power", canUploadNow: true),
            summary: StorageTierSummaryResponse(),
            archives: [],
            queuePendingCount: 0,
            selectedVersionId: nil
        )
        win.contentView?.layoutSubtreeIfNeeded()
        assertEqual(windowController.cloudArchiveView.isCloudArchiveEnabled, false, "云归档视图默认总开关必须为关闭")
        assertTrue(windowController.cloudArchiveView.whitelistNoticeText.contains("仅勾选项目/目录允许上传云端"), "白名单区必须明确展示隔离安全提示")
        assertTrue(windowController.cloudArchiveView.queueCountText.contains("0 项"), "空队列时应展示 0 项待上传")
        assertEqual(windowController.cloudArchiveView.isReleaseActionEnabled, false, "空列表时安全释放按钮必须禁用")
        assertTrue(!windowController.cloudArchiveView.hasSubpaneOverlapOrOverflow(), "默认关闭+空队列在 860x680 下四个主面板必须零重叠零越界")

        // 场景 B：未校验归档条目严禁释放 vs 已校验归档条目允许释放
        let unverifiedItem = CloudArchiveItem(
            versionId: "v-unverified",
            filePath: "/mock/docs/未校验稿件.docx",
            project: "土卫六毕设",
            versionNumber: 1,
            storageTier: "synced_both",
            cloudSnapshotId: "snap-unverified-001",
            remoteProvider: "gdrive_rclone",
            verified: false,
            sha256: "11112222",
            sizeBytes: 32768,
            capturedAt: "2026-12-29 22:00:00"
        )
        let verifiedItem = CloudArchiveItem(
            versionId: "v-verified",
            filePath: "/mock/docs/已校验稿件.docx",
            project: "土卫六毕设",
            versionNumber: 2,
            storageTier: "synced_both",
            cloudSnapshotId: "snap-verified-002",
            remoteProvider: "gdrive_rclone",
            verified: true,
            verifiedAt: "2026-12-29 22:05:00",
            sha256: "33334444",
            sizeBytes: 65536,
            capturedAt: "2026-12-29 22:01:00"
        )
        windowController.cloudArchiveView.renderForTesting(
            config: decodedCloudCfg.config,
            power: decodedPower,
            summary: decodedTier,
            archives: [unverifiedItem, verifiedItem],
            queuePendingCount: 3,
            selectedVersionId: "v-unverified"
        )
        assertEqual(windowController.cloudArchiveView.isVerifyActionEnabled, true, "选中未校验云端快照时校验按钮应可用")
        assertEqual(windowController.cloudArchiveView.isReleaseActionEnabled, false, "未校验归档条目必须严格禁用「安全释放本地热副本」")
        assertEqual(windowController.cloudArchiveView.isRetrieveActionEnabled, true, "存在云端快照时按需取回按钮应可用")

        windowController.cloudArchiveView.renderForTesting(
            config: decodedCloudCfg.config,
            power: decodedPower,
            summary: decodedTier,
            archives: [unverifiedItem, verifiedItem],
            queuePendingCount: 3,
            selectedVersionId: "v-verified"
        )
        assertEqual(windowController.cloudArchiveView.isReleaseActionEnabled, true, "已校验的双份同步条目应启用「安全释放本地热副本」")

        // 场景 C：120 条（100+）超长文件名归档条目压力测试 + 860x680 / 720x560 缩窄窗口零重叠零撑爆
        let manyArchives: [CloudArchiveItem] = (1...120).map { idx in
            let tier: String
            switch idx % 3 {
            case 0: tier = "cold_cloud"
            case 1: tier = "synced_both"
            default: tier = "hot_local"
            }
            return CloudArchiveItem(
                versionId: "cloud-ver-\(idx)",
                filePath: "/mock/docs/very-long-archive-directory-name-\(idx)/土卫六毕设实验报告-长文件名压力测试-\(idx).docx",
                project: "土卫六毕设-M5",
                versionNumber: (idx % 5) + 1,
                storageTier: tier,
                cloudSnapshotId: tier == "hot_local" ? nil : "snap-\(UUID().uuidString)",
                remoteProvider: "gdrive_rclone",
                verified: (idx % 2 == 0),
                verifiedAt: (idx % 2 == 0) ? "2026-12-29 22:10:00" : nil,
                sha256: String(repeating: "a", count: 64),
                sizeBytes: Int64(idx * 4096),
                capturedAt: "2026-12-29 22:10:00"
            )
        }
        windowController.cloudArchiveView.renderForTesting(
            config: decodedCloudCfg.config,
            power: decodedPower,
            summary: decodedTier,
            archives: manyArchives + [CloudArchiveItem(versionId: "outside-scope", filePath: "/elsewhere/unapproved.txt", fileName: "unapproved.txt")],
            queuePendingCount: 12,
            selectedVersionId: "cloud-ver-1"
        )
        win.contentView?.layoutSubtreeIfNeeded()
        assertEqual(Set(windowController.cloudArchiveView.renderedArchiveIDs), Set(manyArchives.map(\.versionId)), "仅渲染范围内的 120 个真实 ID")
        assertEqual(windowController.cloudArchiveView.renderedArchiveCount, 120, "应正常渲染全部 120 条归档版本")
        assertTrue(win.frame.width <= 880, "120 条长名归档记录不得撑宽窗口（当前 \(win.frame.width)）")
        assertTrue(win.frame.height <= 740, "120 条归档记录不得撑爆窗口高度（当前 \(win.frame.height)）")
        assertTrue(!windowController.cloudArchiveView.hasSubpaneOverlapOrOverflow(), "120 条归档在 860x680 下四个主面板必须零重叠零越界")
        let clipped860 = windowController.cloudArchiveView.clippedKeyControlNames()
        assertTrue(clipped860.isEmpty, "860x680 下所有关键控件（保存配置/筛选/按需取回等）必须完整可见，被裁切项：\(clipped860)")

        // 缩窄窗口至 720x560 验证依然零重叠、零撑爆且所有关键按钮完整可见
        var narrowCloudFrame = win.frame
        narrowCloudFrame.size = NSSize(width: 720, height: 560)
        win.setFrame(narrowCloudFrame, display: false)
        win.contentView?.layoutSubtreeIfNeeded()
        assertTrue(abs(win.frame.width - 720) <= 2 && abs(win.frame.height - 560) <= 2, "云归档标签页下窗口必须可自由缩窄至 720x560")
        assertTrue(
            windowController.cloudArchiveView.bounds.width <= windowController.cloudArchiveView.visibleRect.width + 0.5,
            "720x560 下 cloudArchiveView.bounds.width(\(windowController.cloudArchiveView.bounds.width)) 不得超出 visibleRect.width(\(windowController.cloudArchiveView.visibleRect.width))"
        )
        assertTrue(!windowController.cloudArchiveView.hasSubpaneOverlapOrOverflow(), "120 条归档在缩窄窗口 720x560 下四个主面板必须零重叠零越界")
        let clipped720 = windowController.cloudArchiveView.clippedKeyControlNames()
        assertTrue(clipped720.isEmpty, "720x560 下所有关键控件（保存配置/筛选/按需取回等）必须完整可见，被裁切项：\(clipped720)")

        // 29. 验证 IOKit 实时电源监听与 NWPathMonitor 网络监听注册 + 停留本页拔插电源自动更新徽章
        assertTrue(windowController.cloudArchiveView.isPowerMonitorRegistered, "云归档视图挂载窗口后必须自动注册 IOKit 实时电源变更监听")
        assertTrue(windowController.cloudArchiveView.isNetworkMonitorRegistered, "云归档视图挂载窗口后必须自动注册 NWPathMonitor 网络恢复监听")
        windowController.cloudArchiveView.handlePowerSourceDidChangeForTesting(
            newPower: PowerStatusInfo(ok: true, onACPower: true, batteryPercent: 100, charging: false, source: "AC Power", canUploadNow: true)
        )
        assertTrue(windowController.cloudArchiveView.powerBadgeText.contains("已插电") && windowController.cloudArchiveView.powerBadgeText.contains("100%"), "插电事件后电源徽章应自动更新为已插电 100%")
        windowController.cloudArchiveView.handlePowerSourceDidChangeForTesting(
            newPower: PowerStatusInfo(ok: true, onACPower: false, batteryPercent: 42, charging: false, source: "Battery Power", canUploadNow: false)
        )
        assertTrue(windowController.cloudArchiveView.powerBadgeText.contains("电池供电") && windowController.cloudArchiveView.powerBadgeText.contains("42%"), "拔掉电源后电源徽章应自动更新为电池供电 42%")
        windowController.cloudArchiveView.handlePowerSourceDidChangeForTesting(
            newPower: PowerStatusInfo(ok: true, onACPower: false, batteryPercent: 15, charging: false, source: "Battery Power", canUploadNow: false)
        )
        assertTrue(windowController.cloudArchiveView.powerBadgeText.contains("低电量") && windowController.cloudArchiveView.powerBadgeText.contains("15%"), "低电量事件后电源徽章应自动更新为低电量 15%")

        // 29.5 M7-1「智能复盘」标签页与多供应商模型预设端到端自测
        windowController.switchTabForTesting(index: 1)
        let presetsResp = backend.getModelPresets()
        assertTrue(presetsResp.ok && presetsResp.providers.count >= 10, "M7-1 get_model_presets 应返回全部 10 家云端供应商预设")
        let gatherResp = backend.reviewGather(query: "整理过去一个月项目进展", days: 0, project: nil, limit: 20)
        assertTrue(gatherResp.ok && !gatherResp.items.isEmpty, "M7-1 review_gather 应在演示库中命中一手真实证据")
        let synthResp = backend.reviewSynthesize(
            query: "整理项目进展",
            selectedEvidence: Array(gatherResp.items.prefix(3)),
            targetEngine: "local_only",
            provider: nil,
            model: nil,
            baseUrl: nil,
            days: 0
        )
        assertTrue(synthResp.ok && synthResp.fallbackToLocal && synthResp.evidenceCount == min(3, gatherResp.items.count), "M7-1 纯本地复盘汇总应零费用成功返回")
        windowController.switchTabForTesting(index: 0)
        win.orderOut(nil)

        // 30. M5 三合一正式客户端界面逻辑端到端闭环回归（直连 .app 内嵌真实 bridge.py，不绕过用户入口）
        let m5TempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("pdm_m5_final_e2e_\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: m5TempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: m5TempDir) }

        let m5DocsDir = m5TempDir.appendingPathComponent("authorized_docs", isDirectory: true)
        let m5RemoteDir = m5TempDir.appendingPathComponent("cloud_remote_repo", isDirectory: true)
        let m5RestoreDir = m5TempDir.appendingPathComponent("cloud_retrieved", isDirectory: true)
        try FileManager.default.createDirectory(at: m5DocsDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: m5RemoteDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: m5RestoreDir, withIntermediateDirectories: true)

        let m5DocURL = m5DocsDir.appendingPathComponent("土卫六M5云归档演练.md")
        let m5OriginalText = "# 土卫六M5云归档演练\n\n冷热分层端到端校验口令：TITAN-M5-FINAL-SHA256-OK\n"
        try m5OriginalText.write(to: m5DocURL, atomically: true, encoding: .utf8)

        let m5DbURL = m5TempDir.appendingPathComponent("m5_e2e.db")
        let m5BridgeCfg = BridgeConfig(
            pythonPath: BridgeConfig.detectDefaultPythonPath(),
            bridgeScriptPath: scriptPath,
            databasePath: m5DbURL.path
        )
        let m5Backend = PythonBridgeBackend(config: m5BridgeCfg)
        let m5CloudView = CloudArchiveView(bridgeConfig: m5BridgeCfg)

        // 辅助：在当前主 RunLoop 中同步等待异步 UI 回调完成
        func runUntil(_ timeout: TimeInterval = 30.0, condition: () -> Bool) {
            let deadline = Date().addingTimeInterval(timeout)
            while !condition() && Date() < deadline {
                RunLoop.current.run(mode: .default, before: Date().addingTimeInterval(0.05))
            }
        }

        // 30.1 get_cloud_archive_config（默认关闭且白名单为空）
        let m5DefaultCfg = m5Backend.getCloudArchiveConfig()
        assertEqual(m5DefaultCfg.ok, true, "真实 bridge get_cloud_archive_config 必须成功：\(m5DefaultCfg.error ?? "")")
        assertEqual(m5DefaultCfg.config.enabled, false, "M5 默认云归档开关必须为关闭")
        assertTrue(m5DefaultCfg.config.allowedUploadDirs.isEmpty, "M5 默认云归档授权目录必须为空")

        // 30.2 get_power_status
        let m5Power = m5Backend.getPowerStatus()
        assertEqual(m5Power.ok, true, "真实 bridge get_power_status 必须成功：\(m5Power.error ?? "")")

        // 30.3 先通过 M4 版本引擎采集一次真实文件版本
        let m5WatchCfg = WatchConfig(
            watchDirs: [m5DocsDir.path],
            excludedDirs: [],
            allowedExtensions: [".md"],
            autoScanEnabled: false
        )
        let m5SavedWatch = m5Backend.saveWatchConfig(m5WatchCfg)
        assertEqual(m5SavedWatch.ok, true, "M5 联调保存 M4 监听目录失败：\(m5SavedWatch.error ?? "")")
        let m5Scanned = m5Backend.scanFileVersions(triggerType: "manual_scan")
        assertEqual(m5Scanned.ok, true, "M5 联调扫描目录失败：\(m5Scanned.error ?? "")")
        let versions = m5Backend.listFileVersions(filePath: m5DocURL.path)
        assertEqual(versions.ok, true, "M5 联调列出版本失败：\(versions.error ?? "")")
        guard let targetVersionId = versions.versions.first?.versionId, !targetVersionId.isEmpty else {
            fputs("ASSERTION FAILED: M5 联调未采集到目标文件版本\n", stderr)
            exit(1)
        }

        // 30.4 save_cloud_archive_config（启用 local_rclone 远端 + 授权目录 + 取消仅插电限制）
        let m5ActiveCfg = CloudArchiveConfig(
            enabled: true,
            provider: "local_rclone",
            remoteName: "local_test",
            remotePath: m5RemoteDir.path,
            allowedUploadProjects: [],
            allowedUploadDirs: [m5DocsDir.path],
            onlyOnACPower: false,
            pauseOnLowBattery: false,
            lowBatteryThreshold: 10
        )
        let m5SavedCloud = m5Backend.saveCloudArchiveConfig(m5ActiveCfg)
        assertEqual(m5SavedCloud.ok, true, "真实 bridge save_cloud_archive_config 必须成功：\(m5SavedCloud.error ?? "")")
        assertEqual(m5SavedCloud.config.enabled, true, "保存后 enabled 应为 true")
        assertEqual(m5SavedCloud.config.provider, "local_rclone", "保存后 provider 应为 local_rclone")

        // 30.5 test_cloud_remote
        let remoteTest = m5Backend.testCloudRemote(provider: "local_rclone", remoteName: "local_test", remotePath: m5RemoteDir.path)
        assertEqual(remoteTest.ok, true, "真实 bridge test_cloud_remote(local_rclone) 必须连通：\(remoteTest.error ?? remoteTest.message)")

        // 30.6 正式界面「立即执行队列同步」闭环（不手动调 enqueue，直接走 CloudArchiveView.performSyncQueueFromUI）
        for status in ["processed", "queue_empty"] {
            let data = Data(#"{"ok":true,"reason":"\#(status)","paused":false,"remaining_queued":1}"#.utf8)
            let batch = try JSONDecoder().decode(CloudArchiveQueueResponse.self, from: data)
            assertTrue(batch.deferredReason == nil, "正常批次不应被误判为暂停")
        }
        var uiSync1Done = false
        var uiSync1Enqueued = 0
        var uiSync1Resp: CloudArchiveQueueResponse?
        m5CloudView.performSyncQueueFromUI(onlineOverride: true) { enqCount, resp in
            uiSync1Enqueued = enqCount
            uiSync1Resp = resp
            uiSync1Done = true
        }
        runUntil(30.0) { uiSync1Done }
        assertTrue(uiSync1Done, "正式界面 performSyncQueueFromUI 必须在超时前完成")
        assertTrue(uiSync1Enqueued >= 1, "正式界面同步应自动将白名单内新版本入队（当前 \(uiSync1Enqueued)）")
        assertEqual(uiSync1Resp?.ok, true, "正式界面队列同步必须成功：\(uiSync1Resp?.error ?? uiSync1Resp?.message ?? "")")
        assertTrue((uiSync1Resp?.processedCount ?? 0) >= 1, "正式界面队列同步必须上传至少 1 个版本（当前 \(uiSync1Resp?.processedCount ?? 0)）")

        // 30.7 list_cloud_archives
        let listRes = m5Backend.listCloudArchives(limit: 50, offset: 0)
        assertEqual(listRes.ok, true, "真实 bridge list_cloud_archives 必须成功：\(listRes.error ?? "")")
        assertTrue(listRes.items.contains(where: { $0.versionId == targetVersionId }), "云归档列表中必须包含已上传版本 \(targetVersionId)")

        // 30.8 verify_cloud_archive（远端快照存在且回读 SHA-256 校验通过）
        let verifyRes = m5Backend.verifyCloudArchive(versionId: targetVersionId)
        assertEqual(verifyRes.ok, true, "真实 bridge verify_cloud_archive 必须成功：\(verifyRes.error ?? verifyRes.message)")
        assertEqual(verifyRes.verified, true, "真实云端归档快照校验 verified 必须为 true")

        // 30.9 release_local_copy（校验通过后安全释放本地热副本）
        let releaseRes = m5Backend.releaseLocalCopy(versionId: targetVersionId)
        assertEqual(releaseRes.ok, true, "真实 bridge release_local_copy 必须成功：\(releaseRes.error ?? releaseRes.message)")

        // 30.10 get_storage_tier_summary（M5-B 统计冷数据）
        let tierSummary = m5Backend.getStorageTierSummary()
        assertEqual(tierSummary.ok, true, "真实 bridge get_storage_tier_summary 必须成功：\(tierSummary.error ?? "")")
        assertTrue(tierSummary.coldCloud.versions >= 1, "释放本地热副本后 cold_cloud 版本数应 >= 1（当前 \(tierSummary.coldCloud.versions)）")

        // 30.11 正式界面冷版本搜索入口（CloudArchiveView.performTierSearchFromUI）
        var uiSearchDone = false
        var uiSearchResp: TieredSearchResponse?
        m5CloudView.performTierSearchFromUI(query: "云归档演练") { resp in
            uiSearchResp = resp
            uiSearchDone = true
        }
        runUntil(15.0) { uiSearchDone }
        assertTrue(uiSearchDone, "正式界面冷热版本搜索必须在超时前完成")
        assertEqual(uiSearchResp?.ok, true, "正式界面冷热版本搜索必须成功：\(uiSearchResp?.error ?? "")")
        assertTrue(
            (uiSearchResp?.items ?? []).contains(where: { $0.versionId == targetVersionId && $0.needsCloudRetrieve }),
            "释放本地热副本后正式界面搜索必须命中冷数据并标记需云端取回"
        )
        assertTrue(
            m5CloudView.currentArchivesSnapshot.contains(where: { $0.versionId == targetVersionId && $0.storageTier == "cold_cloud" }),
            "正式界面列表必须展示命中的纯云端冷数据条目"
        )
        assertEqual(m5CloudView.isRetrieveActionEnabled, true, "选中搜索命中的冷数据后「从云端按需取回」必须可用")

        // 30.12 retrieve_cloud_version（按需从云端取回并逐字节校验内容）
        let retrievedURL = m5RestoreDir.appendingPathComponent("restored_m5.md")
        let retrieveRes = m5Backend.retrieveCloudVersion(versionId: targetVersionId, targetPath: retrievedURL.path)
        assertEqual(retrieveRes.ok, true, "真实 bridge retrieve_cloud_version 必须成功：\(retrieveRes.error ?? retrieveRes.message)")
        assertEqual(retrieveRes.sha256Verified, true, "云端取回文件的 SHA-256 必须逐字节匹配")
        let retrievedText = try String(contentsOf: retrievedURL, encoding: .utf8)
        assertEqual(retrievedText, m5OriginalText, "云端取回的原文内容必须与原稿逐字节一致")

        // 30.13 回归缺陷 2：第二个版本断网入队 -> 对齐 queued_count / remaining_queued / reason + 电源恢复自动续传 + 撤权不传
        let m5SecondText = "# 土卫六M5云归档演练（第二版）\n\n断网队列计数与自动续传回归验证。\n"
        try m5SecondText.write(to: m5DocURL, atomically: true, encoding: .utf8)
        let m5Scan2 = m5Backend.scanFileVersions(triggerType: "manual_scan")
        assertEqual(m5Scan2.ok, true, "第二版扫描必须成功")

        var offlineSyncDone = false
        var offlineSyncResp: CloudArchiveQueueResponse?
        m5CloudView.performSyncQueueFromUI(onlineOverride: false) { _, resp in
            offlineSyncResp = resp
            offlineSyncDone = true
        }
        runUntil(20.0) { offlineSyncDone }
        assertTrue(offlineSyncDone, "断网队列同步回调必须完成")
        assertEqual(offlineSyncResp?.ok, true, "断网队列同步应安全返回 ok=true")
        assertEqual(offlineSyncResp?.remainingCount, 1, "断网后 remaining_queued 必须准确解码为 1（当前 \(offlineSyncResp?.remainingCount ?? -1)）")
        assertEqual(offlineSyncResp?.deferredReason, "network_offline", "断网暂停原因 reason 必须准确解码为 network_offline（当前 \(offlineSyncResp?.deferredReason ?? "nil")）")

        let cfgAfterOffline = m5Backend.getCloudArchiveConfig()
        assertEqual(cfgAfterOffline.queuePendingCount, 1, "get_cloud_archive_config 的 queued_count 必须准确解码为 1（当前 \(cfgAfterOffline.queuePendingCount)）")
        let listAfterOffline = m5Backend.listCloudArchives(limit: 50, offset: 0)
        assertEqual(listAfterOffline.queuePendingCount, 1, "list_cloud_archives 的 queued_count 必须准确解码为 1（当前 \(listAfterOffline.queuePendingCount)）")

        // 30.14a 持续插电（AC→AC）不切电源、不点手动同步：仅运行事件循环，验证退避调度自动续传清空队列
        let beforeBackoffResumeCount = m5CloudView.autoResumeCount
        // queued_count 不含 uploading，必须等本版归档校验成功再进入下一场景。
        func version2Verified() -> Bool {
            let result = m5Backend.listCloudArchives(limit: 50, offset: 0)
            return result.ok && result.items.contains { $0.versionNumber == 2 && $0.verified }
        }
        runUntil(30.0) { version2Verified() }
        assertTrue(version2Verified(), "第 2 版自动续传必须完成云端校验")
        assertTrue(m5CloudView.autoResumeCount > beforeBackoffResumeCount, "持续插电（AC→AC）下网络/远端恢复后必须自动触发续传（无需手动点同步）")
        assertEqual(m5Backend.getCloudArchiveConfig().queuePendingCount, 0, "AC→AC 自动续传完成后待上传队列必须清零")

        // 30.14b 持续插电（AC→AC）模拟 NWPathMonitor 离线→恢复事件，立即自动续传清空队列
        let m5NetRecoveryText = "# 土卫六M5云归档演练（网络恢复事件版）\n\nNWPathMonitor 网络恢复自动续传验证。\n"
        try m5NetRecoveryText.write(to: m5DocURL, atomically: true, encoding: .utf8)
        let m5ScanNet = m5Backend.scanFileVersions(triggerType: "manual_scan")
        assertEqual(m5ScanNet.ok, true, "网络恢复测试版扫描必须成功")
        var offlineNetDone = false
        m5CloudView.performSyncQueueFromUI(onlineOverride: false) { _, _ in
            offlineNetDone = true
        }
        runUntil(20.0) { offlineNetDone }
        assertEqual(m5Backend.getCloudArchiveConfig().queuePendingCount, 1, "网络恢复测试版断网入队后队列应为 1")
        let beforeNetEventCount = m5CloudView.autoResumeCount
        m5CloudView.handleNetworkAvailabilityDidChangeForTesting(isOnline: false)
        m5CloudView.handleNetworkAvailabilityDidChangeForTesting(isOnline: true)
        assertTrue(m5CloudView.autoResumeCount > beforeNetEventCount, "NWPathMonitor 收到离线→在线恢复事件后必须立即触发自动续传")
        // queued_count 不含 uploading，必须等本版归档校验成功再进入下一场景。
        func version3Verified() -> Bool {
            let result = m5Backend.listCloudArchives(limit: 50, offset: 0)
            return result.ok && result.items.contains { $0.versionNumber == 3 && $0.verified }
        }
        runUntil(30.0) { version3Verified() }
        assertTrue(version3Verified(), "第 3 版自动续传必须完成云端校验")
        assertEqual(m5Backend.getCloudArchiveConfig().queuePendingCount, 0, "网络恢复事件自动续传完成后队列必须清零")

        // 30.14c 电源条件恢复自动续传验证（从电池低电量切回插电，界面自动续传）
        let m5PowerRecoveryText = "# 土卫六M5云归档演练（电源恢复事件版）\n\n低电量转插电自动续传验证。\n"
        try m5PowerRecoveryText.write(to: m5DocURL, atomically: true, encoding: .utf8)
        let m5ScanPwr = m5Backend.scanFileVersions(triggerType: "manual_scan")
        assertEqual(m5ScanPwr.ok, true, "电源恢复测试版扫描必须成功")
        var offlinePwrDone = false
        m5CloudView.performSyncQueueFromUI(onlineOverride: false) { _, _ in
            offlinePwrDone = true
        }
        runUntil(20.0) { offlinePwrDone }
        var acOnlyCfg = m5ActiveCfg
        acOnlyCfg.onlyOnACPower = true
        acOnlyCfg.pauseOnLowBattery = true
        m5CloudView.renderForTesting(
            config: acOnlyCfg,
            power: PowerStatusInfo(ok: true, onACPower: false, batteryPercent: 18, charging: false, source: "Battery Power", canUploadNow: false),
            summary: tierSummary,
            archives: m5Backend.listCloudArchives(limit: 50, offset: 0).items,
            queuePendingCount: m5Backend.getCloudArchiveConfig().queuePendingCount
        )
        let beforeResumeCount = m5CloudView.autoResumeCount
        m5CloudView.handlePowerSourceDidChangeForTesting(
            newPower: PowerStatusInfo(ok: true, onACPower: true, batteryPercent: 85, charging: true, source: "AC Power", canUploadNow: true)
        )
        assertEqual(m5CloudView.autoResumeCount, beforeResumeCount + 1, "电源条件从低电量恢复插电后必须自动触发队列续传")
        // queued_count 不含 uploading，必须等本版归档校验成功再进入下一场景。
        func version4Verified() -> Bool {
            let result = m5Backend.listCloudArchives(limit: 50, offset: 0)
            return result.ok && result.items.contains { $0.versionNumber == 4 && $0.verified }
        }
        runUntil(30.0) { version4Verified() }
        assertTrue(version4Verified(), "第 4 版自动续传必须完成云端校验")
        assertEqual(m5Backend.getCloudArchiveConfig().queuePendingCount, 0, "电源自动续传完成后待上传队列必须清零")

        // 30.15 撤权不传验证：写入新版并清空目录/项目白名单，调用正式界面同步绝不入队、绝不上传
        let m5ThirdText = "# 土卫六M5云归档演练（撤权后绝不外传）\n"
        try m5ThirdText.write(to: m5DocURL, atomically: true, encoding: .utf8)
        let m5Scan3 = m5Backend.scanFileVersions(triggerType: "manual_scan")
        assertEqual(m5Scan3.ok, true, "第三版扫描必须成功")
        var revokedCfg = m5ActiveCfg
        revokedCfg.allowedUploadDirs = []
        revokedCfg.allowedUploadProjects = []
        let savedRevoked = m5Backend.saveCloudArchiveConfig(revokedCfg)
        assertEqual(savedRevoked.ok, true, "保存撤权空白名单配置必须成功")

        var revokedSyncDone = false
        var revokedEnqCount = -1
        var revokedSyncResp: CloudArchiveQueueResponse?
        m5CloudView.performSyncQueueFromUI(onlineOverride: true) { enqCount, resp in
            revokedEnqCount = enqCount
            revokedSyncResp = resp
            revokedSyncDone = true
        }
        runUntil(20.0) { revokedSyncDone }
        assertTrue(revokedSyncDone, "撤权后同步回调必须完成")
        assertEqual(revokedEnqCount, 0, "撤权清空白名单后正式界面绝不允许自动入队")
        assertEqual(revokedSyncResp?.processedCount, 0, "撤权清空白名单后正式界面绝不允许上传任何版本")

        print("ALL M1+M2+M3+M4+M5 FULL INTEGRATED REAL BACKEND, BUDGET GUARD & NATIVE UI SELF-TESTS PASSED")
    }
}
