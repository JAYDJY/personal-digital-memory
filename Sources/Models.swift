import Foundation
import Security

/// 跨组协议响应结构（兼容 M1 五字段契约 + M2 搜索时间线元数据）：
/// M1: python3 bridge.py --db <本地库路径> --query <中文> [--id 来源:id]
/// M2: python3 bridge.py --db <本地库路径> --action search [--query <中文>] [--id 来源:id] [--project <项目>]
public struct BridgeResponse: Codable, Sendable, Equatable {
    public let status: String
    public let ids: [String]
    public let question: String?
    public let quote: String?
    public let evidenceValid: Bool

    /// 可选扩展字段（严格兼容 5 字段协议 + M2 project/timestamp/timeline + M3 modelMode/budgetGuard）
    public let reason: String?
    public let source: String?
    public let project: String?
    public let timestamp: String?
    public let candidates: [CandidateMeta]?
    public let timeline: [TimelineItem]?
    public let modelMode: String?
    public let budgetGuard: BudgetGuardInfo?
    public let sourceFile: String?
    public let cwd: String?
    public let sessionId: String?

    enum CodingKeys: String, CodingKey {
        case status
        case ids
        case question
        case quote
        case evidenceValid = "evidence_valid"
        case reason
        case source
        case project
        case timestamp
        case candidates
        case timeline
        case modelMode = "model_mode"
        case budgetGuard = "budget_guard"
        case sourceFile = "source_file"
        case cwd
        case sessionId = "session_id"
    }

    public init(
        status: String,
        ids: [String],
        question: String?,
        quote: String?,
        evidenceValid: Bool,
        reason: String? = nil,
        source: String? = nil,
        project: String? = nil,
        timestamp: String? = nil,
        candidates: [CandidateMeta]? = nil,
        timeline: [TimelineItem]? = nil,
        modelMode: String? = nil,
        budgetGuard: BudgetGuardInfo? = nil,
        sourceFile: String? = nil,
        cwd: String? = nil,
        sessionId: String? = nil
    ) {
        self.status = status
        self.ids = ids
        self.question = question
        self.quote = quote
        self.evidenceValid = evidenceValid
        self.reason = reason
        self.source = source
        self.project = project
        self.timestamp = timestamp
        self.candidates = candidates
        self.timeline = timeline
        self.modelMode = modelMode
        self.budgetGuard = budgetGuard
        self.sourceFile = sourceFile
        self.cwd = cwd
        self.sessionId = sessionId
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.status = try container.decode(String.self, forKey: .status)
        self.ids = try container.decodeIfPresent([String].self, forKey: .ids) ?? []
        self.question = try container.decodeIfPresent(String.self, forKey: .question)
        self.quote = try container.decodeIfPresent(String.self, forKey: .quote)
        self.evidenceValid = try container.decodeIfPresent(Bool.self, forKey: .evidenceValid) ?? false
        self.reason = try container.decodeIfPresent(String.self, forKey: .reason)
        self.source = try container.decodeIfPresent(String.self, forKey: .source)
        self.project = try container.decodeIfPresent(String.self, forKey: .project)
        self.timestamp = try container.decodeIfPresent(String.self, forKey: .timestamp)
        self.candidates = try container.decodeIfPresent([CandidateMeta].self, forKey: .candidates)
        self.timeline = try container.decodeIfPresent([TimelineItem].self, forKey: .timeline)
        self.modelMode = try container.decodeIfPresent(String.self, forKey: .modelMode)
        self.budgetGuard = try container.decodeIfPresent(BudgetGuardInfo.self, forKey: .budgetGuard)
        self.sourceFile = try container.decodeIfPresent(String.self, forKey: .sourceFile)
        self.cwd = try container.decodeIfPresent(String.self, forKey: .cwd)
        self.sessionId = try container.decodeIfPresent(String.self, forKey: .sessionId)
    }

    public var normalizedStatus: ResponseStatus {
        switch status.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() {
        case "FOUND":
            return evidenceValid ? .foundValid : .evidenceInvalid
        case "ASK":
            return .ask
        case "UNKNOWN":
            return .unknown
        case "INVALID", "INVALID_EVIDENCE", "EVIDENCE_INVALID":
            return .evidenceInvalid
        default:
            return .error(status)
        }
    }

    /// 供界面展示的候选列表：仅展示来源、项目、时间与编号区分信息，绝不展示正文
    public var displayCandidates: [CandidateMeta] {
        if let candidates, !candidates.isEmpty {
            return candidates
        }
        return ids.map { CandidateMeta.from(idString: $0) }
    }
}

public enum ResponseStatus: Equatable, Sendable {
    case foundValid
    case evidenceInvalid
    case ask
    case unknown
    case error(String)
}

public struct CandidateMeta: Codable, Sendable, Equatable {
    public let id: String
    public let source: String
    public let project: String?
    public let timestamp: String?
    public let summary: String
    public let category: String?
    public let recommended: Bool?
    public let title: String?

    public init(
        id: String,
        source: String,
        project: String? = nil,
        timestamp: String? = nil,
        summary: String,
        category: String? = nil,
        recommended: Bool? = nil,
        title: String? = nil
    ) {
        self.id = id
        self.source = source
        self.project = project
        self.timestamp = timestamp
        self.summary = summary
        self.category = category
        self.recommended = recommended
        self.title = title
    }

    public static func from(idString: String) -> CandidateMeta {
        let parts = idString.split(separator: ":", maxSplits: 1).map(String.init)
        let rawSource = parts.first ?? "未知来源"
        let recordId = parts.count > 1 ? parts[1] : idString
        let label = Self.prettySourceName(rawSource)
        return CandidateMeta(
            id: idString,
            source: label,
            project: nil,
            timestamp: nil,
            summary: "记录编号：\(recordId)（\(idString)）"
        )
    }

    public static func prettySourceName(_ raw: String) -> String {
        switch raw.lowercased() {
        case "codex":
            return "Codex"
        case "antigravity", "agy":
            return "Antigravity（反重力）"
        case "dsh":
            return "DSH"
        case "claude", "claude_code", "claudecode":
            return "Claude Code"
        case "wechat", "wx":
            return "微信导出"
        case "documents", "document":
            return "普通文档"
        case "kimi", "moonshot":
            return "Kimi"
        case "qwen", "qianwen":
            return "通义千问"
        case "chatgpt", "openai":
            return "ChatGPT"
        case "deepseek_export", "deepseek":
            return "DeepSeek"
        case "doubao":
            return "豆包"
        case "cursor", "windsurf":
            return "Cursor / Windsurf"
        case "other_ai":
            return "其他 AI"
        case "fileversion":
            return "文件版本"
        default:
            return raw
        }
    }
}

// MARK: - M2 授权导入、排除目录、清除记录与时间线模型

public struct SourceToggleSpec: Codable, Sendable, Equatable {
    public var enabled: Bool
    public let supported: Bool
    public let label: String

    public init(enabled: Bool, supported: Bool, label: String) {
        self.enabled = enabled
        self.supported = supported
        self.label = label
    }
}

public struct ImportSettingsConfig: Codable, Sendable, Equatable {
    public var timezoneName = ""
    public var sources: [String: SourceToggleSpec]
    public var authorizedDirs: [String]
    public var excludedDirs: [String]

    enum CodingKeys: String, CodingKey {
        case timezoneName = "timezone_name"
        case sources
        case authorizedDirs = "authorized_dirs"
        case excludedDirs = "excluded_dirs"
    }

    public init(
        sources: [String: SourceToggleSpec] = ImportSettingsConfig.defaultSources(),
        authorizedDirs: [String] = [],
        excludedDirs: [String] = []
    ) {
        self.sources = sources
        self.authorizedDirs = authorizedDirs
        self.excludedDirs = excludedDirs
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        sources = try c.decodeIfPresent([String:SourceToggleSpec].self, forKey: .sources) ?? Self.defaultSources()
        authorizedDirs = try c.decodeIfPresent([String].self, forKey: .authorizedDirs) ?? []
        excludedDirs = try c.decodeIfPresent([String].self, forKey: .excludedDirs) ?? []
        timezoneName = try c.decodeIfPresent(String.self, forKey: .timezoneName) ?? ""
    }

    public static func defaultSources() -> [String: SourceToggleSpec] {
        [
            "wechat": SourceToggleSpec(enabled: false, supported: true, label: "微信"),
            "documents": SourceToggleSpec(enabled: false, supported: true, label: "普通资料"),
            "codex": SourceToggleSpec(enabled: false, supported: true, label: "Codex"),
            "antigravity": SourceToggleSpec(enabled: false, supported: true, label: "Antigravity（反重力）"),
            "dsh": SourceToggleSpec(enabled: false, supported: true, label: "DSH（DeepSeek Harness）"),
            "claude_code": SourceToggleSpec(enabled: false, supported: true, label: "Claude Code"),
            "kimi": SourceToggleSpec(enabled: false, supported: true, label: "Kimi"),
            "qwen": SourceToggleSpec(enabled: false, supported: true, label: "通义千问 (Qwen)"),
            "chatgpt": SourceToggleSpec(enabled: false, supported: true, label: "ChatGPT 导出"),
            "deepseek_export": SourceToggleSpec(enabled: false, supported: true, label: "DeepSeek 导出"),
            "doubao": SourceToggleSpec(enabled: false, supported: true, label: "豆包"),
            "cursor": SourceToggleSpec(enabled: false, supported: true, label: "Cursor / Windsurf"),
            "other_ai": SourceToggleSpec(enabled: false, supported: true, label: "通用 AI 对话导出")
        ]
    }
}

public struct ConfigResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let config: ImportSettingsConfig
    public let projects: [String]
    public let recordCounts: [String: Int]
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case config
        case projects
        case recordCounts = "record_counts"
        case error
    }

    public init(
        ok: Bool,
        action: String = "list_config",
        config: ImportSettingsConfig = ImportSettingsConfig(),
        projects: [String] = [],
        recordCounts: [String: Int] = [:],
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.config = config
        self.projects = projects
        self.recordCounts = recordCounts
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "list_config"
        self.config = try c.decodeIfPresent(ImportSettingsConfig.self, forKey: .config) ?? ImportSettingsConfig()
        self.projects = try c.decodeIfPresent([String].self, forKey: .projects) ?? []
        self.recordCounts = try c.decodeIfPresent([String: Int].self, forKey: .recordCounts) ?? [:]
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

public struct ImportResultResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let inserted: Int
    public let skipped: Int
    public let excluded: Int
    public let scannedFiles: Int
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case inserted
        case skipped
        case excluded
        case scannedFiles = "scanned_files"
        case message
        case error
    }

    public init(
        ok: Bool,
        action: String = "import_sources",
        inserted: Int = 0,
        skipped: Int = 0,
        excluded: Int = 0,
        scannedFiles: Int = 0,
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.inserted = inserted
        self.skipped = skipped
        self.excluded = excluded
        self.scannedFiles = scannedFiles
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "import_sources"
        self.inserted = try c.decodeIfPresent(Int.self, forKey: .inserted) ?? 0
        self.skipped = try c.decodeIfPresent(Int.self, forKey: .skipped) ?? 0
        self.excluded = try c.decodeIfPresent(Int.self, forKey: .excluded) ?? 0
        self.scannedFiles = try c.decodeIfPresent(Int.self, forKey: .scannedFiles) ?? 0
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

public struct ClearRecordsResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let scope: String
    public let deletedCount: Int
    public let remainingCount: Int
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case scope
        case deletedCount = "deleted_count"
        case remainingCount = "remaining_count"
        case message
        case error
    }

    public init(
        ok: Bool,
        action: String = "clear_records",
        scope: String = "all",
        deletedCount: Int = 0,
        remainingCount: Int = 0,
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.scope = scope
        self.deletedCount = deletedCount
        self.remainingCount = remainingCount
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "clear_records"
        self.scope = try c.decodeIfPresent(String.self, forKey: .scope) ?? "all"
        self.deletedCount = try c.decodeIfPresent(Int.self, forKey: .deletedCount) ?? 0
        self.remainingCount = try c.decodeIfPresent(Int.self, forKey: .remainingCount) ?? 0
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

public struct TimelineItem: Codable, Sendable, Equatable {
    public let id: String
    public let source: String
    public let project: String
    public let timestamp: String
    public let title: String
    public let evidenceValid: Bool?

    enum CodingKeys: String, CodingKey {
        case id
        case source
        case project
        case timestamp
        case title
        case evidenceValid = "evidence_valid"
    }

    public init(
        id: String,
        source: String,
        project: String,
        timestamp: String,
        title: String,
        evidenceValid: Bool? = nil
    ) {
        self.id = id
        self.source = source
        self.project = project
        self.timestamp = timestamp
        self.title = title
        self.evidenceValid = evidenceValid
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decodeIfPresent(String.self, forKey: .id) ?? ""
        self.source = try c.decodeIfPresent(String.self, forKey: .source) ?? "未知来源"
        self.project = try c.decodeIfPresent(String.self, forKey: .project) ?? "未分类"
        self.timestamp = try c.decodeIfPresent(String.self, forKey: .timestamp) ?? "-"
        self.title = try c.decodeIfPresent(String.self, forKey: .title) ?? "记录 \(self.id)"
        self.evidenceValid = try c.decodeIfPresent(Bool.self, forKey: .evidenceValid)
    }
}

public struct TimelineResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let projects: [String]
    public let items: [TimelineItem]
    public let total: Int
    public let error: String?

    public init(
        ok: Bool,
        action: String = "timeline",
        projects: [String] = [],
        items: [TimelineItem] = [],
        total: Int = 0,
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.projects = projects
        self.items = items
        self.total = total
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "timeline"
        self.projects = try c.decodeIfPresent([String].self, forKey: .projects) ?? []
        self.items = try c.decodeIfPresent([TimelineItem].self, forKey: .items) ?? []
        self.total = try c.decodeIfPresent(Int.self, forKey: .total) ?? self.items.count
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

/// 真实本地后端配置（仅支持 Python bridge.py + 本地 SQLite）
public struct BridgeConfig: Sendable, Equatable {
    public var pythonPath: String
    public var bridgeScriptPath: String
    public var databasePath: String

    public init(
        pythonPath: String = BridgeConfig.detectDefaultPythonPath(),
        bridgeScriptPath: String = BridgeConfig.bundledBridgeScriptPath(),
        databasePath: String = BridgeConfig.defaultDatabasePath()
    ) {
        self.pythonPath = pythonPath
        self.bridgeScriptPath = bridgeScriptPath
        self.databasePath = databasePath
    }

    /// 与本地 SQLite 库同目录的原始演示证据文件（demo_events.jsonl）
    public var evidenceFileURL: URL {
        let dbURL = URL(fileURLWithPath: (databasePath as NSString).expandingTildeInPath)
        return dbURL.deletingLastPathComponent().appendingPathComponent("demo_events.jsonl")
    }

    public var dataDirectoryURL: URL {
        let dbURL = URL(fileURLWithPath: (databasePath as NSString).expandingTildeInPath)
        return dbURL.deletingLastPathComponent()
    }

    public static func detectDefaultPythonPath() -> String {
        if let path = Bundle.main.resourceURL?.appendingPathComponent("runtime/python/bin/python3").path,
           FileManager.default.isExecutableFile(atPath: path) { return path }
        return "/usr/bin/python3"
    }

    public static func bundledBridgeScriptPath() -> String {
        if let resourceURL = Bundle.main.resourceURL {
            let bundled = resourceURL
                .appendingPathComponent("backend", isDirectory: true)
                .appendingPathComponent("bridge.py")
            if FileManager.default.fileExists(atPath: bundled.path) {
                return bundled.path
            }
        }
        return ""
    }

    public static func defaultAppSupportDirectory() -> URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        let dir = base.appendingPathComponent("个人数字记忆", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    public static func defaultDatabasePath() -> String {
        defaultAppSupportDirectory().appendingPathComponent("demo.db").path
    }

    public static func loadInitial() -> BridgeConfig {
        let env = ProcessInfo.processInfo.environment
        let defaults = UserDefaults.standard

        let defaultPython = detectDefaultPythonPath()
        let defaultBridge = bundledBridgeScriptPath()
        let defaultDB = defaultDatabasePath()

        let envPython = env["PDM_PYTHON_PATH"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let envBridge = env["PDM_BRIDGE_PATH"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let envDB = env["PDM_DB_PATH"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""

        if !envBridge.isEmpty || !envDB.isEmpty || !envPython.isEmpty {
            return BridgeConfig(
                pythonPath: envPython.isEmpty ? defaultPython : envPython,
                bridgeScriptPath: envBridge.isEmpty ? defaultBridge : envBridge,
                databasePath: envDB.isEmpty ? defaultDB : envDB
            )
        }

        let savedPython = defaults.string(forKey: "PDM.PythonPath")?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let savedBridge = defaults.string(forKey: "PDM.BridgePath")?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let savedDB = defaults.string(forKey: "PDM.DatabasePath")?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""

        let effectiveBridge: String
        if !savedBridge.isEmpty && FileManager.default.fileExists(atPath: savedBridge) {
            effectiveBridge = savedBridge
        } else {
            effectiveBridge = defaultBridge
        }

        let effectivePython: String
        if !savedPython.isEmpty && FileManager.default.isExecutableFile(atPath: savedPython) {
            effectivePython = savedPython
        } else {
            effectivePython = defaultPython
        }

        return BridgeConfig(
            pythonPath: effectivePython,
            bridgeScriptPath: effectiveBridge,
            databasePath: savedDB.isEmpty ? defaultDB : savedDB
        )
    }

    public func save() {
        let defaults = UserDefaults.standard
        defaults.set(pythonPath, forKey: "PDM.PythonPath")
        defaults.set(bridgeScriptPath, forKey: "PDM.BridgePath")
        defaults.set(databasePath, forKey: "PDM.DatabasePath")
    }

    public static func resetSavedToBundledDefaults() -> BridgeConfig {
        let defaults = UserDefaults.standard
        defaults.removeObject(forKey: "PDM.PythonPath")
        defaults.removeObject(forKey: "PDM.BridgePath")
        defaults.removeObject(forKey: "PDM.DatabasePath")
        return BridgeConfig()
    }
}

public protocol MemoryBackend: Sendable {
    func query(text: String, selectedId: String?) -> BridgeResponse
}

// MARK: - M3 模型与预算管理 & MCP 只读共享模型

public struct BudgetGuardInfo: Codable, Sendable, Equatable {
    public let intercepted: Bool
    public let effectiveMode: String
    public let fallbackToOffline: Bool
    public let reason: String?
    public let message: String

    enum CodingKeys: String, CodingKey {
        case intercepted
        case effectiveMode = "effective_mode"
        case fallbackToOffline = "fallback_to_offline"
        case reason
        case message
    }

    public init(
        intercepted: Bool,
        effectiveMode: String,
        fallbackToOffline: Bool,
        reason: String? = nil,
        message: String
    ) {
        self.intercepted = intercepted
        self.effectiveMode = effectiveMode
        self.fallbackToOffline = fallbackToOffline
        self.reason = reason
        self.message = message
    }
}

public struct OllamaModelConfig: Codable, Sendable, Equatable {
    public var baseUrl: String
    public var model: String
    public var think: Bool
    public var keepAlive: String

    enum CodingKeys: String, CodingKey {
        case baseUrl = "base_url"
        case model
        case think
        case keepAlive = "keep_alive"
    }

    public init(
        baseUrl: String = "http://127.0.0.1:11434",
        model: String = "qwen3:8b",
        think: Bool = false,
        keepAlive: String = "0"
    ) {
        self.baseUrl = baseUrl
        self.model = model
        self.think = think
        self.keepAlive = keepAlive
    }
}

public struct CloudModelConfig: Codable, Sendable, Equatable {
    public var enabled: Bool
    public var provider: String
    public var model: String
    public var baseUrl: String
    public var apiKeyConfigured: Bool

    enum CodingKeys: String, CodingKey {
        case enabled
        case provider
        case model
        case baseUrl = "base_url"
        case apiKeyConfigured = "api_key_configured"
    }

    public init(
        enabled: Bool = false,
        provider: String = "deepseek",
        model: String = "deepseek-chat",
        baseUrl: String = "https://api.deepseek.com/v1",
        apiKeyConfigured: Bool = false
    ) {
        self.enabled = enabled
        self.provider = provider
        self.model = model
        self.baseUrl = baseUrl
        self.apiKeyConfigured = apiKeyConfigured
    }
}

public struct BudgetConfig: Codable, Sendable, Equatable {
    public var perCallLimitCny: Double
    public var dailyLimitCny: Double
    public var monthlyLimitCny: Double

    enum CodingKeys: String, CodingKey {
        case perCallLimitCny = "per_call_limit_cny"
        case dailyLimitCny = "daily_limit_cny"
        case monthlyLimitCny = "monthly_limit_cny"
    }

    public init(
        perCallLimitCny: Double = 0.05,
        dailyLimitCny: Double = 1.00,
        monthlyLimitCny: Double = 10.00
    ) {
        self.perCallLimitCny = perCallLimitCny
        self.dailyLimitCny = dailyLimitCny
        self.monthlyLimitCny = monthlyLimitCny
    }
}

public struct ModelBudgetConfig: Codable, Sendable, Equatable {
    public var mode: String
    public var ollama: OllamaModelConfig
    public var cloud: CloudModelConfig
    public var budget: BudgetConfig

    public init(
        mode: String = "auto",
        ollama: OllamaModelConfig = OllamaModelConfig(),
        cloud: CloudModelConfig = CloudModelConfig(),
        budget: BudgetConfig = BudgetConfig()
    ) {
        self.mode = mode
        self.ollama = ollama
        self.cloud = cloud
        self.budget = budget
    }
}

public struct ModelUsageStats: Codable, Sendable, Equatable {
    public let date: String
    public let month: String
    public let localCalls: Int
    public let localTokens: Int
    public let cloudCalls: Int
    public let cloudTokens: Int
    public let dailyCostCny: Double
    public let monthlyCostCny: Double
    public let lastCallCostCny: Double
    public let blockedCount: Int
    public let lastBlockedReason: String?

    enum CodingKeys: String, CodingKey {
        case date
        case month
        case localCalls = "local_calls"
        case localTokens = "local_tokens"
        case cloudCalls = "cloud_calls"
        case cloudTokens = "cloud_tokens"
        case dailyCostCny = "daily_cost_cny"
        case monthlyCostCny = "monthly_cost_cny"
        case lastCallCostCny = "last_call_cost_cny"
        case blockedCount = "blocked_count"
        case lastBlockedReason = "last_blocked_reason"
    }

    public init(
        date: String = "",
        month: String = "",
        localCalls: Int = 0,
        localTokens: Int = 0,
        cloudCalls: Int = 0,
        cloudTokens: Int = 0,
        dailyCostCny: Double = 0,
        monthlyCostCny: Double = 0,
        lastCallCostCny: Double = 0,
        blockedCount: Int = 0,
        lastBlockedReason: String? = nil
    ) {
        self.date = date
        self.month = month
        self.localCalls = localCalls
        self.localTokens = localTokens
        self.cloudCalls = cloudCalls
        self.cloudTokens = cloudTokens
        self.dailyCostCny = dailyCostCny
        self.monthlyCostCny = monthlyCostCny
        self.lastCallCostCny = lastCallCostCny
        self.blockedCount = blockedCount
        self.lastBlockedReason = lastBlockedReason
    }
}

public struct ModelConfigResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let config: ModelBudgetConfig
    public let usage: ModelUsageStats
    public let error: String?

    public init(
        ok: Bool,
        action: String = "get_model_config",
        config: ModelBudgetConfig = ModelBudgetConfig(),
        usage: ModelUsageStats = ModelUsageStats(),
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.config = config
        self.usage = usage
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "get_model_config"
        self.config = try c.decodeIfPresent(ModelBudgetConfig.self, forKey: .config) ?? ModelBudgetConfig()
        self.usage = try c.decodeIfPresent(ModelUsageStats.self, forKey: .usage) ?? ModelUsageStats()
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

public struct OllamaTestResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let connected: Bool
    public let baseUrl: String
    public let latencyMs: Int
    public let models: [String]
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case connected
        case baseUrl = "base_url"
        case latencyMs = "latency_ms"
        case models
        case message
        case error
    }

    public init(
        ok: Bool,
        connected: Bool = false,
        baseUrl: String = "http://127.0.0.1:11434",
        latencyMs: Int = 0,
        models: [String] = [],
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.connected = connected
        self.baseUrl = baseUrl
        self.latencyMs = latencyMs
        self.models = models
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.connected = try c.decodeIfPresent(Bool.self, forKey: .connected) ?? false
        self.baseUrl = try c.decodeIfPresent(String.self, forKey: .baseUrl) ?? "http://127.0.0.1:11434"
        self.latencyMs = try c.decodeIfPresent(Int.self, forKey: .latencyMs) ?? 0
        self.models = try c.decodeIfPresent([String].self, forKey: .models) ?? []
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

public struct BudgetCheckResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let allowed: Bool
    public let intercepted: Bool
    public let effectiveMode: String
    public let fallbackToOffline: Bool
    public let estimatedCostCny: Double
    public let reason: String?
    public let message: String
    public let usage: ModelUsageStats
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case allowed
        case intercepted
        case effectiveMode = "effective_mode"
        case fallbackToOffline = "fallback_to_offline"
        case estimatedCostCny = "estimated_cost_cny"
        case reason
        case message
        case usage
        case error
    }

    public init(
        ok: Bool,
        allowed: Bool = false,
        intercepted: Bool = false,
        effectiveMode: String = "offline",
        fallbackToOffline: Bool = false,
        estimatedCostCny: Double = 0,
        reason: String? = nil,
        message: String = "",
        usage: ModelUsageStats = ModelUsageStats(),
        error: String? = nil
    ) {
        self.ok = ok
        self.allowed = allowed
        self.intercepted = intercepted
        self.effectiveMode = effectiveMode
        self.fallbackToOffline = fallbackToOffline
        self.estimatedCostCny = estimatedCostCny
        self.reason = reason
        self.message = message
        self.usage = usage
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.allowed = try c.decodeIfPresent(Bool.self, forKey: .allowed) ?? false
        self.intercepted = try c.decodeIfPresent(Bool.self, forKey: .intercepted) ?? false
        self.effectiveMode = try c.decodeIfPresent(String.self, forKey: .effectiveMode) ?? "offline"
        self.fallbackToOffline = try c.decodeIfPresent(Bool.self, forKey: .fallbackToOffline) ?? false
        self.estimatedCostCny = try c.decodeIfPresent(Double.self, forKey: .estimatedCostCny) ?? 0
        self.reason = try c.decodeIfPresent(String.self, forKey: .reason)
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.usage = try c.decodeIfPresent(ModelUsageStats.self, forKey: .usage) ?? ModelUsageStats()
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

public struct MCPConfig: Codable, Sendable, Equatable {
    public var enabled: Bool
    public let readOnly: Bool
    public var allowedProjects: [String]

    enum CodingKeys: String, CodingKey {
        case enabled
        case readOnly = "read_only"
        case allowedProjects = "allowed_projects"
    }

    public init(enabled: Bool = false, readOnly: Bool = true, allowedProjects: [String] = []) {
        self.enabled = enabled
        self.readOnly = readOnly
        self.allowedProjects = allowedProjects
    }
}

public struct MCPClientSnippets: Codable, Sendable, Equatable {
    public let startCommand: String
    public let genericJson: String
    public let antigravityJson: String
    public let claudeCodeJson: String
    public let codexJson: String

    enum CodingKeys: String, CodingKey {
        case startCommand = "start_command"
        case genericJson = "generic_json"
        case antigravityJson = "antigravity_json"
        case claudeCodeJson = "claude_code_json"
        case codexJson = "codex_json"
    }

    public init(
        startCommand: String = "",
        genericJson: String = "{}",
        antigravityJson: String = "{}",
        claudeCodeJson: String = "{}",
        codexJson: String = "{}"
    ) {
        self.startCommand = startCommand
        self.genericJson = genericJson
        self.antigravityJson = antigravityJson
        self.claudeCodeJson = claudeCodeJson
        self.codexJson = codexJson
    }
}

public struct MCPConfigResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let config: MCPConfig
    public let availableProjects: [String]
    public let snippets: MCPClientSnippets
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case config
        case availableProjects = "available_projects"
        case snippets
        case error
    }

    public init(
        ok: Bool,
        action: String = "get_mcp_config",
        config: MCPConfig = MCPConfig(),
        availableProjects: [String] = [],
        snippets: MCPClientSnippets = MCPClientSnippets(),
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.config = config
        self.availableProjects = availableProjects
        self.snippets = snippets
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "get_mcp_config"
        self.config = try c.decodeIfPresent(MCPConfig.self, forKey: .config) ?? MCPConfig()
        self.availableProjects = try c.decodeIfPresent([String].self, forKey: .availableProjects) ?? []
        self.snippets = try c.decodeIfPresent(MCPClientSnippets.self, forKey: .snippets) ?? MCPClientSnippets()
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

/// 安全保存云端 API Key（优先使用仅当前用户可读的 0600 独立本地凭据文件，与百度/夸克网盘方案一致，
/// 彻底避免 macOS 钥匙串在重编译/切换证书后反复弹窗要求输入密码；绝不写入源码、SQLite 或日志）
public enum KeychainKeyStore {
    private static let service = "com.titan.PersonalDigitalMemory.CloudAPIKey"
    private static var memoryCache: [String: String] = [:]

    private static var keyFileURL: URL {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Library/Application Support", isDirectory: true)
        return appSupport
            .appendingPathComponent("个人数字记忆", isDirectory: true)
            .appendingPathComponent("cloud_api_keys.json")
    }

    private static func readKeyFileDict() -> [String: String] {
        guard let data = try? Data(contentsOf: keyFileURL),
              let dict = try? JSONDecoder().decode([String: String].self, from: data) else {
            return [:]
        }
        return dict
    }

    @discardableResult
    private static func writeKeyFileDict(_ dict: [String: String]) -> Bool {
        let dir = keyFileURL.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        guard let data = try? JSONEncoder().encode(dict) else { return false }
        do {
            try data.write(to: keyFileURL, options: .atomic)
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: keyFileURL.path)
            return true
        } catch {
            return false
        }
    }

    @discardableResult
    public static func saveKey(_ key: String, forProvider provider: String) -> Bool {
        let p = provider.lowercased()
        let trimmed = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        var dict = readKeyFileDict()
        dict[p] = trimmed
        let ok = writeKeyFileDict(dict)
        if ok {
            memoryCache[p] = trimmed
        }
        return ok
    }

    @discardableResult
    public static func deleteKey(forProvider provider: String) -> Bool {
        let p = provider.lowercased()
        var dict = readKeyFileDict()
        dict.removeValue(forKey: p)
        writeKeyFileDict(dict)
        memoryCache.removeValue(forKey: p)
        let account = "provider.\(p)"
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account
        ]
        SecItemDelete(query as CFDictionary)
        return true
    }

    public static func hasKey(forProvider provider: String) -> Bool {
        let p = provider.lowercased()
        if let cached = memoryCache[p], !cached.isEmpty {
            return true
        }
        if let fileVal = readKeyFileDict()[p], !fileVal.isEmpty {
            memoryCache[p] = fileVal
            return true
        }
        let account = "provider.\(p)"
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnAttributes as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        return status == errSecSuccess
    }

    /// 优先从内存与 0600 独立本地凭据文件读取（零弹窗），仅在首次迁移旧版钥匙串时兜底读一次并自动迁入 0600 文件
    public static func loadKey(forProvider provider: String) -> String? {
        let p = provider.lowercased()
        if let cached = memoryCache[p], !cached.isEmpty {
            return cached
        }
        if let fileVal = readKeyFileDict()[p], !fileVal.isEmpty {
            memoryCache[p] = fileVal
            return fileVal
        }
        let account = "provider.\(p)"
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess, let data = item as? Data else { return nil }
        let val = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines)
        if let val, !val.isEmpty {
            var dict = readKeyFileDict()
            dict[p] = val
            writeKeyFileDict(dict)
            memoryCache[p] = val
        }
        return val
    }

    public static func cachedSessionKey(forProvider provider: String) -> String? {
        let p = provider.lowercased()
        if let cached = memoryCache[p], !cached.isEmpty { return cached }
        if let fileVal = readKeyFileDict()[p], !fileVal.isEmpty {
            memoryCache[p] = fileVal
            return fileVal
        }
        return nil
    }

    /// 返回全部已保存的供应商密钥（优先从内存与 0600 独立凭据文件合并，绝不触发钥匙串弹窗）
    public static func allCachedSessionKeys() -> [String: String] {
        var merged = readKeyFileDict()
        for (k, v) in memoryCache where !v.isEmpty {
            merged[k] = v
        }
        return merged
    }
}

// MARK: - M4 文件历史版本、差异对比与安全恢复模型

public struct WatchConfig: Codable, Sendable, Equatable {
    public var watchDirs: [String]
    public var excludedDirs: [String]
    public var allowedExtensions: [String]
    public var includeCodeFiles: Bool
    public var maxFileSizeMb: Int
    public var autoScanEnabled: Bool

    enum CodingKeys: String, CodingKey {
        case watchDirs = "watch_dirs"
        case authorizedDirs = "authorized_dirs"
        case excludedDirs = "excluded_dirs"
        case allowedExtensions = "allowed_extensions"
        case includeCodeFiles = "include_code_files"
        case maxFileSizeMb = "max_file_size_mb"
        case autoScanEnabled = "auto_scan_enabled"
    }

    public static let docExtensions: [String] = [
        ".docx", ".doc", ".wps", ".xlsx", ".xls", ".et", ".pptx", ".ppt", ".dps", ".pdf", ".md", ".txt", ".csv"
    ]

    public static let codeExtensions: [String] = [
        ".py", ".swift", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".cpp", ".h", ".go", ".rs", ".sh", ".sql", ".json", ".yaml", ".yml"
    ]

    public static let defaultExtensions: [String] = [
        ".md", ".txt", ".csv", ".json", ".py", ".swift", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".pdf"
    ]

    public init(
        watchDirs: [String] = [],
        excludedDirs: [String] = [],
        allowedExtensions: [String] = WatchConfig.docExtensions,
        includeCodeFiles: Bool = false,
        maxFileSizeMb: Int = 50,
        autoScanEnabled: Bool = false
    ) {
        self.watchDirs = watchDirs
        self.excludedDirs = excludedDirs
        self.allowedExtensions = allowedExtensions
        self.includeCodeFiles = includeCodeFiles
        self.maxFileSizeMb = maxFileSizeMb
        self.autoScanEnabled = autoScanEnabled
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let dirs = try c.decodeIfPresent([String].self, forKey: .watchDirs) {
            self.watchDirs = dirs
        } else {
            self.watchDirs = try c.decodeIfPresent([String].self, forKey: .authorizedDirs) ?? []
        }
        self.excludedDirs = try c.decodeIfPresent([String].self, forKey: .excludedDirs) ?? []
        self.allowedExtensions = try c.decodeIfPresent([String].self, forKey: .allowedExtensions) ?? WatchConfig.docExtensions
        self.includeCodeFiles = try c.decodeIfPresent(Bool.self, forKey: .includeCodeFiles) ?? false
        self.maxFileSizeMb = try c.decodeIfPresent(Int.self, forKey: .maxFileSizeMb) ?? 50
        self.autoScanEnabled = try c.decodeIfPresent(Bool.self, forKey: .autoScanEnabled) ?? false
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(watchDirs, forKey: .authorizedDirs)
        try c.encode(watchDirs, forKey: .watchDirs)
        try c.encode(excludedDirs, forKey: .excludedDirs)
        try c.encode(allowedExtensions, forKey: .allowedExtensions)
        try c.encode(includeCodeFiles, forKey: .includeCodeFiles)
        try c.encode(maxFileSizeMb, forKey: .maxFileSizeMb)
        try c.encode(autoScanEnabled, forKey: .autoScanEnabled)
    }
}

public struct VersionRepoStatus: Codable, Sendable, Equatable {
    public let backend: String
    public let resticPath: String?
    public let resticVersion: String?
    public let repoPath: String
    public let trackedFiles: Int
    public let totalVersions: Int
    public let healthy: Bool

    enum CodingKeys: String, CodingKey {
        case backend
        case repoBackend = "repo_backend"
        case resticPath = "restic_path"
        case resticBin = "restic_bin"
        case resticVersion = "restic_version"
        case repoPath = "repo_path"
        case repoDir = "repo_dir"
        case trackedFiles = "tracked_files"
        case totalVersions = "total_versions"
        case healthy
    }

    public init(
        backend: String = "local_cas",
        resticPath: String? = nil,
        resticVersion: String? = nil,
        repoPath: String = "",
        trackedFiles: Int = 0,
        totalVersions: Int = 0,
        healthy: Bool = true
    ) {
        self.backend = backend
        self.resticPath = resticPath
        self.resticVersion = resticVersion
        self.repoPath = repoPath
        self.trackedFiles = trackedFiles
        self.totalVersions = totalVersions
        self.healthy = healthy
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.backend = try c.decodeIfPresent(String.self, forKey: .backend)
            ?? (try c.decodeIfPresent(String.self, forKey: .repoBackend))
            ?? "local_cas"
        self.resticPath = try c.decodeIfPresent(String.self, forKey: .resticPath)
            ?? (try c.decodeIfPresent(String.self, forKey: .resticBin))
        self.resticVersion = try c.decodeIfPresent(String.self, forKey: .resticVersion)
        self.repoPath = try c.decodeIfPresent(String.self, forKey: .repoPath)
            ?? (try c.decodeIfPresent(String.self, forKey: .repoDir))
            ?? ""
        self.trackedFiles = try c.decodeIfPresent(Int.self, forKey: .trackedFiles) ?? 0
        self.totalVersions = try c.decodeIfPresent(Int.self, forKey: .totalVersions) ?? 0
        self.healthy = try c.decodeIfPresent(Bool.self, forKey: .healthy) ?? true
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(backend, forKey: .backend)
        try c.encodeIfPresent(resticPath, forKey: .resticPath)
        try c.encodeIfPresent(resticVersion, forKey: .resticVersion)
        try c.encode(repoPath, forKey: .repoPath)
        try c.encode(trackedFiles, forKey: .trackedFiles)
        try c.encode(totalVersions, forKey: .totalVersions)
        try c.encode(healthy, forKey: .healthy)
    }

    public var displayBackendName: String {
        if backend.lowercased() == "restic" {
            if let ver = resticVersion, !ver.isEmpty {
                return "Restic \(ver)"
            }
            return "Restic 快照仓"
        }
        return "本地对象仓 (local_cas)"
    }
}

public struct WatchConfigResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let config: WatchConfig
    public let repoStatus: VersionRepoStatus
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case config
        case repoStatus = "repo_status"
        case backend
        case resticPath = "restic_path"
        case resticBin = "restic_bin"
        case resticVersion = "restic_version"
        case repoPath = "repo_path"
        case repoDir = "repo_dir"
        case trackedFiles = "tracked_files"
        case totalVersions = "total_versions"
        case message
        case error
    }

    public init(
        ok: Bool,
        action: String = "get_watch_config",
        config: WatchConfig = WatchConfig(),
        repoStatus: VersionRepoStatus = VersionRepoStatus(),
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.config = config
        self.repoStatus = repoStatus
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "get_watch_config"
        self.config = try c.decodeIfPresent(WatchConfig.self, forKey: .config) ?? WatchConfig()
        if let nested = try c.decodeIfPresent(VersionRepoStatus.self, forKey: .repoStatus) {
            self.repoStatus = nested
        } else {
            let resolvedResticPath = try c.decodeIfPresent(String.self, forKey: .resticPath)
                ?? (try c.decodeIfPresent(String.self, forKey: .resticBin))
            let resolvedRepoPath = try c.decodeIfPresent(String.self, forKey: .repoPath)
                ?? (try c.decodeIfPresent(String.self, forKey: .repoDir))
                ?? ""
            self.repoStatus = VersionRepoStatus(
                backend: try c.decodeIfPresent(String.self, forKey: .backend) ?? "local_cas",
                resticPath: resolvedResticPath,
                resticVersion: try c.decodeIfPresent(String.self, forKey: .resticVersion),
                repoPath: resolvedRepoPath,
                trackedFiles: try c.decodeIfPresent(Int.self, forKey: .trackedFiles) ?? 0,
                totalVersions: try c.decodeIfPresent(Int.self, forKey: .totalVersions) ?? 0,
                healthy: self.ok
            )
        }
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(config, forKey: .config)
        try c.encode(repoStatus, forKey: .repoStatus)
        try c.encode(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct ScanFileVersionsResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let scannedFiles: Int
    public let totalCandidates: Int
    public let remainingPending: Int
    public let capturedVersions: Int
    public let unchangedFiles: Int
    public let excludedFiles: Int
    public let skippedOversize: Int
    public let gapsDetected: Int
    public let backend: String
    public let trackedFiles: Int
    public let totalVersions: Int
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case scannedFiles = "scanned_files"
        case totalCandidates = "total_candidates"
        case remainingPending = "remaining_pending"
        case capturedCount = "captured_count"
        case capturedVersions = "captured_versions"
        case newVersions = "new_versions"
        case unchangedFiles = "unchanged_files"
        case unchangedCount = "unchanged_count"
        case skipped
        case excludedFiles = "excluded_files"
        case skippedExcluded = "skipped_excluded"
        case skippedOversize = "skipped_oversize"
        case excluded
        case gapsDetected = "gaps_detected"
        case gapCount = "gap_count"
        case backend
        case trackedFiles = "tracked_files"
        case totalVersions = "total_versions"
        case message
        case error
    }

    public init(
        ok: Bool,
        action: String = "scan_file_versions",
        scannedFiles: Int = 0,
        totalCandidates: Int = 0,
        remainingPending: Int = 0,
        capturedVersions: Int = 0,
        unchangedFiles: Int = 0,
        excludedFiles: Int = 0,
        skippedOversize: Int = 0,
        gapsDetected: Int = 0,
        backend: String = "local_cas",
        trackedFiles: Int = 0,
        totalVersions: Int = 0,
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.scannedFiles = scannedFiles
        self.totalCandidates = totalCandidates
        self.remainingPending = remainingPending
        self.capturedVersions = capturedVersions
        self.unchangedFiles = unchangedFiles
        self.excludedFiles = excludedFiles
        self.skippedOversize = skippedOversize
        self.gapsDetected = gapsDetected
        self.backend = backend
        self.trackedFiles = trackedFiles
        self.totalVersions = totalVersions
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "scan_file_versions"
        self.scannedFiles = try c.decodeIfPresent(Int.self, forKey: .scannedFiles) ?? 0
        self.totalCandidates = try c.decodeIfPresent(Int.self, forKey: .totalCandidates) ?? self.scannedFiles
        self.remainingPending = try c.decodeIfPresent(Int.self, forKey: .remainingPending) ?? 0
        self.capturedVersions = (try? c.decodeIfPresent(Int.self, forKey: .capturedCount))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .capturedVersions))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .newVersions))
            ?? 0
        self.unchangedFiles = (try? c.decodeIfPresent(Int.self, forKey: .unchangedCount))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .unchangedFiles))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .skipped))
            ?? 0
        self.excludedFiles = (try? c.decodeIfPresent(Int.self, forKey: .skippedExcluded))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .excludedFiles))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .excluded))
            ?? 0
        self.skippedOversize = try c.decodeIfPresent(Int.self, forKey: .skippedOversize) ?? 0
        self.gapsDetected = (try? c.decodeIfPresent(Int.self, forKey: .gapCount))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .gapsDetected))
            ?? 0
        self.backend = try c.decodeIfPresent(String.self, forKey: .backend) ?? "local_cas"
        self.trackedFiles = try c.decodeIfPresent(Int.self, forKey: .trackedFiles) ?? 0
        self.totalVersions = try c.decodeIfPresent(Int.self, forKey: .totalVersions) ?? 0
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(scannedFiles, forKey: .scannedFiles)
        try c.encode(capturedVersions, forKey: .capturedVersions)
        try c.encode(unchangedFiles, forKey: .unchangedFiles)
        try c.encode(excludedFiles, forKey: .excludedFiles)
        try c.encode(gapsDetected, forKey: .gapsDetected)
        try c.encode(backend, forKey: .backend)
        try c.encode(trackedFiles, forKey: .trackedFiles)
        try c.encode(totalVersions, forKey: .totalVersions)
        try c.encode(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct VersionedFileItem: Codable, Sendable, Equatable {
    public let filePath: String
    public let fileName: String
    public let project: String
    public let versionCount: Int
    public let latestVersionId: String?
    public let latestVersionNumber: Int
    public let latestCapturedAt: String
    public let latestSizeBytes: Int64
    public let hasGap: Bool

    enum CodingKeys: String, CodingKey {
        case filePath = "file_path"
        case path
        case fileName = "file_name"
        case filename
        case project
        case versionCount = "version_count"
        case latestVersionId = "latest_version_id"
        case latestVersionNumber = "latest_version_number"
        case latestVersionNum = "latest_version_num"
        case latestCapturedAt = "latest_captured_at"
        case latestTimestamp = "latest_timestamp"
        case updatedAt = "updated_at"
        case latestSizeBytes = "latest_size_bytes"
        case sizeBytes = "size_bytes"
        case hasGap = "has_gap"
        case gapDetected = "gap_detected"
    }

    public init(
        filePath: String,
        fileName: String? = nil,
        project: String = "未分类",
        versionCount: Int = 1,
        latestVersionId: String? = nil,
        latestVersionNumber: Int = 1,
        latestCapturedAt: String = "-",
        latestSizeBytes: Int64 = 0,
        hasGap: Bool = false
    ) {
        self.filePath = filePath
        self.fileName = fileName ?? URL(fileURLWithPath: filePath).lastPathComponent
        self.project = project
        self.versionCount = versionCount
        self.latestVersionId = latestVersionId
        self.latestVersionNumber = latestVersionNumber
        self.latestCapturedAt = latestCapturedAt
        self.latestSizeBytes = latestSizeBytes
        self.hasGap = hasGap
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let resolvedPath = try c.decodeIfPresent(String.self, forKey: .filePath)
            ?? (try c.decodeIfPresent(String.self, forKey: .path))
            ?? ""
        self.filePath = resolvedPath
        let rawName = try c.decodeIfPresent(String.self, forKey: .fileName)
            ?? (try c.decodeIfPresent(String.self, forKey: .filename))
        self.fileName = (rawName?.isEmpty == false)
            ? rawName!
            : URL(fileURLWithPath: resolvedPath).lastPathComponent
        self.project = try c.decodeIfPresent(String.self, forKey: .project) ?? "未分类"
        self.versionCount = try c.decodeIfPresent(Int.self, forKey: .versionCount) ?? 0
        self.latestVersionId = try c.decodeIfPresent(String.self, forKey: .latestVersionId)
        self.latestVersionNumber = try c.decodeIfPresent(Int.self, forKey: .latestVersionNumber)
            ?? (try c.decodeIfPresent(Int.self, forKey: .latestVersionNum))
            ?? self.versionCount
        self.latestCapturedAt = try c.decodeIfPresent(String.self, forKey: .latestCapturedAt)
            ?? (try c.decodeIfPresent(String.self, forKey: .latestTimestamp))
            ?? (try c.decodeIfPresent(String.self, forKey: .updatedAt))
            ?? "-"
        self.latestSizeBytes = try c.decodeIfPresent(Int64.self, forKey: .latestSizeBytes)
            ?? (try c.decodeIfPresent(Int64.self, forKey: .sizeBytes))
            ?? 0
        self.hasGap = try c.decodeIfPresent(Bool.self, forKey: .hasGap)
            ?? (try c.decodeIfPresent(Bool.self, forKey: .gapDetected))
            ?? false
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(filePath, forKey: .filePath)
        try c.encode(fileName, forKey: .fileName)
        try c.encode(project, forKey: .project)
        try c.encode(versionCount, forKey: .versionCount)
        try c.encodeIfPresent(latestVersionId, forKey: .latestVersionId)
        try c.encode(latestVersionNumber, forKey: .latestVersionNumber)
        try c.encode(latestCapturedAt, forKey: .latestCapturedAt)
        try c.encode(latestSizeBytes, forKey: .latestSizeBytes)
        try c.encode(hasGap, forKey: .hasGap)
    }
}

public struct VersionedFilesResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let files: [VersionedFileItem]
    public let total: Int
    public let allTotal: Int
    public let untrackedCount: Int
    public let backend: String
    public let repoPath: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case files
        case items
        case total
        case allTotal = "all_total"
        case untrackedCount = "untracked_count"
        case backend
        case repoPath = "repo_path"
        case error
    }

    public init(
        ok: Bool,
        action: String = "list_versioned_files",
        files: [VersionedFileItem] = [],
        total: Int = 0,
        allTotal: Int = 0,
        untrackedCount: Int = 0,
        backend: String = "local_cas",
        repoPath: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.files = files
        self.total = total
        self.allTotal = allTotal
        self.untrackedCount = untrackedCount
        self.backend = backend
        self.repoPath = repoPath
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "list_versioned_files"
        self.files = try c.decodeIfPresent([VersionedFileItem].self, forKey: .files)
            ?? (try c.decodeIfPresent([VersionedFileItem].self, forKey: .items))
            ?? []
        self.total = try c.decodeIfPresent(Int.self, forKey: .total) ?? self.files.count
        self.allTotal = try c.decodeIfPresent(Int.self, forKey: .allTotal) ?? self.total
        self.untrackedCount = try c.decodeIfPresent(Int.self, forKey: .untrackedCount) ?? 0
        self.backend = try c.decodeIfPresent(String.self, forKey: .backend) ?? "local_cas"
        self.repoPath = try c.decodeIfPresent(String.self, forKey: .repoPath) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(files, forKey: .files)
        try c.encode(total, forKey: .total)
        try c.encode(allTotal, forKey: .allTotal)
        try c.encode(untrackedCount, forKey: .untrackedCount)
        try c.encode(backend, forKey: .backend)
        try c.encode(repoPath, forKey: .repoPath)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct PruneUntrackedResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let removedFiles: Int
    public let removedVersions: Int
    public let remainingFiles: Int
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case removedFiles = "removed_files"
        case removedVersions = "removed_versions"
        case remainingFiles = "remaining_files"
        case message
        case error
    }

    public init(
        ok: Bool,
        removedFiles: Int = 0,
        removedVersions: Int = 0,
        remainingFiles: Int = 0,
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.removedFiles = removedFiles
        self.removedVersions = removedVersions
        self.remainingFiles = remainingFiles
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.removedFiles = try c.decodeIfPresent(Int.self, forKey: .removedFiles) ?? 0
        self.removedVersions = try c.decodeIfPresent(Int.self, forKey: .removedVersions) ?? 0
        self.remainingFiles = try c.decodeIfPresent(Int.self, forKey: .remainingFiles) ?? 0
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

public struct FileVersionItem: Codable, Sendable, Equatable {
    public let versionId: String
    public let filePath: String
    public let fileName: String
    public let versionNumber: Int
    public let label: String
    public let capturedAt: String
    public let mtime: String?
    public let sizeBytes: Int64
    public let sha256: String
    public let storageBackend: String
    public let snapshotId: String?
    public let gapDetected: Bool
    public let gapReason: String?
    public let captureReason: String?

    enum CodingKeys: String, CodingKey {
        case versionId = "version_id"
        case id
        case filePath = "file_path"
        case path
        case fileName = "file_name"
        case filename
        case versionNumber = "version_number"
        case versionNum = "version_num"
        case versionNo = "version_no"
        case label
        case capturedAt = "captured_at"
        case timestamp
        case mtime
        case fileMtime = "file_mtime"
        case sizeBytes = "size_bytes"
        case size
        case sha256
        case contentSha256 = "content_sha256"
        case storageBackend = "storage_backend"
        case backend
        case snapshotId = "snapshot_id"
        case resticSnapshotId = "restic_snapshot_id"
        case gapDetected = "gap_detected"
        case gapReason = "gap_reason"
        case captureReason = "capture_reason"
        case triggerType = "trigger_type"
        case note
    }

    public init(
        versionId: String,
        filePath: String,
        fileName: String? = nil,
        versionNumber: Int,
        label: String? = nil,
        capturedAt: String,
        mtime: String? = nil,
        sizeBytes: Int64,
        sha256: String,
        storageBackend: String = "local_cas",
        snapshotId: String? = nil,
        gapDetected: Bool = false,
        gapReason: String? = nil,
        captureReason: String? = nil
    ) {
        self.versionId = versionId
        self.filePath = filePath
        self.fileName = fileName ?? URL(fileURLWithPath: filePath).lastPathComponent
        self.versionNumber = versionNumber
        self.label = label ?? "V\(versionNumber)"
        self.capturedAt = capturedAt
        self.mtime = mtime
        self.sizeBytes = sizeBytes
        self.sha256 = sha256
        self.storageBackend = storageBackend
        self.snapshotId = snapshotId
        self.gapDetected = gapDetected
        self.gapReason = gapReason
        self.captureReason = captureReason
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let strId = try? c.decodeIfPresent(String.self, forKey: .versionId) {
            self.versionId = strId
        } else if let intId = try? c.decodeIfPresent(Int.self, forKey: .versionId) {
            self.versionId = String(intId)
        } else if let strId = try? c.decodeIfPresent(String.self, forKey: .id) {
            self.versionId = strId
        } else if let intId = try? c.decodeIfPresent(Int.self, forKey: .id) {
            self.versionId = String(intId)
        } else {
            self.versionId = ""
        }
        let resolvedPath = try c.decodeIfPresent(String.self, forKey: .filePath)
            ?? (try c.decodeIfPresent(String.self, forKey: .path))
            ?? ""
        self.filePath = resolvedPath
        let rawName = try c.decodeIfPresent(String.self, forKey: .fileName)
            ?? (try c.decodeIfPresent(String.self, forKey: .filename))
        self.fileName = (rawName?.isEmpty == false)
            ? rawName!
            : URL(fileURLWithPath: resolvedPath).lastPathComponent
        let verNo = try c.decodeIfPresent(Int.self, forKey: .versionNumber)
            ?? (try c.decodeIfPresent(Int.self, forKey: .versionNum))
            ?? (try c.decodeIfPresent(Int.self, forKey: .versionNo))
            ?? 1
        self.versionNumber = verNo
        let rawLabel = try c.decodeIfPresent(String.self, forKey: .label)
        self.label = (rawLabel?.isEmpty == false) ? rawLabel! : "V\(verNo)"
        self.capturedAt = try c.decodeIfPresent(String.self, forKey: .capturedAt)
            ?? (try c.decodeIfPresent(String.self, forKey: .timestamp))
            ?? "-"
        self.mtime = try c.decodeIfPresent(String.self, forKey: .fileMtime)
            ?? (try c.decodeIfPresent(String.self, forKey: .mtime))
        self.sizeBytes = try c.decodeIfPresent(Int64.self, forKey: .sizeBytes)
            ?? (try c.decodeIfPresent(Int64.self, forKey: .size))
            ?? 0
        self.sha256 = try c.decodeIfPresent(String.self, forKey: .sha256)
            ?? (try c.decodeIfPresent(String.self, forKey: .contentSha256))
            ?? ""
        self.storageBackend = try c.decodeIfPresent(String.self, forKey: .storageBackend)
            ?? (try c.decodeIfPresent(String.self, forKey: .backend))
            ?? "local_cas"
        self.snapshotId = try c.decodeIfPresent(String.self, forKey: .snapshotId)
            ?? (try c.decodeIfPresent(String.self, forKey: .resticSnapshotId))
        self.gapDetected = try c.decodeIfPresent(Bool.self, forKey: .gapDetected) ?? false
        self.gapReason = try c.decodeIfPresent(String.self, forKey: .gapReason)
        self.captureReason = try c.decodeIfPresent(String.self, forKey: .captureReason)
            ?? (try c.decodeIfPresent(String.self, forKey: .triggerType))
            ?? (try c.decodeIfPresent(String.self, forKey: .note))
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(versionId, forKey: .versionId)
        try c.encode(filePath, forKey: .filePath)
        try c.encode(fileName, forKey: .fileName)
        try c.encode(versionNumber, forKey: .versionNumber)
        try c.encode(label, forKey: .label)
        try c.encode(capturedAt, forKey: .capturedAt)
        try c.encodeIfPresent(mtime, forKey: .mtime)
        try c.encode(sizeBytes, forKey: .sizeBytes)
        try c.encode(sha256, forKey: .sha256)
        try c.encode(storageBackend, forKey: .storageBackend)
        try c.encodeIfPresent(snapshotId, forKey: .snapshotId)
        try c.encode(gapDetected, forKey: .gapDetected)
        try c.encodeIfPresent(gapReason, forKey: .gapReason)
        try c.encodeIfPresent(captureReason, forKey: .captureReason)
    }

    public var shortSha256: String {
        guard !sha256.isEmpty else { return "-" }
        return String(sha256.prefix(12))
    }

    public var formattedSize: String {
        let b = Double(max(0, sizeBytes))
        if b < 1024 {
            return "\(sizeBytes) B"
        } else if b < 1024 * 1024 {
            return String(format: "%.1f KB", b / 1024.0)
        } else {
            return String(format: "%.2f MB", b / (1024.0 * 1024.0))
        }
    }
}

public struct FileVersionsResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let filePath: String
    public let versions: [FileVersionItem]
    public let total: Int
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case filePath = "file_path"
        case versions
        case items
        case total
        case error
    }

    public init(
        ok: Bool,
        action: String = "list_file_versions",
        filePath: String = "",
        versions: [FileVersionItem] = [],
        total: Int = 0,
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.filePath = filePath
        self.versions = versions
        self.total = total
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "list_file_versions"
        self.filePath = try c.decodeIfPresent(String.self, forKey: .filePath) ?? ""
        self.versions = try c.decodeIfPresent([FileVersionItem].self, forKey: .versions)
            ?? (try c.decodeIfPresent([FileVersionItem].self, forKey: .items))
            ?? []
        self.total = try c.decodeIfPresent(Int.self, forKey: .total) ?? self.versions.count
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(filePath, forKey: .filePath)
        try c.encode(versions, forKey: .versions)
        try c.encode(total, forKey: .total)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct FileVersionPreviewResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let versionId: String
    public let fileName: String
    public let fileType: String
    public let previewText: String
    public let previewFilePath: String?
    public let truncated: Bool
    public let sizeBytes: Int64
    public let sha256: String
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case versionId = "version_id"
        case fileName = "file_name"
        case filename
        case fileType = "file_type"
        case kind
        case previewText = "preview_text"
        case previewFilePath = "preview_file_path"
        case content
        case preview
        case truncated
        case sizeBytes = "size_bytes"
        case size
        case sha256
        case message
        case error
    }

    public init(
        ok: Bool,
        action: String = "preview_file_version",
        versionId: String = "",
        fileName: String = "",
        fileType: String = "text",
        previewText: String = "",
        previewFilePath: String? = nil,
        truncated: Bool = false,
        sizeBytes: Int64 = 0,
        sha256: String = "",
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.versionId = versionId
        self.fileName = fileName
        self.fileType = fileType
        self.previewText = previewText
        self.previewFilePath = previewFilePath
        self.truncated = truncated
        self.sizeBytes = sizeBytes
        self.sha256 = sha256
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "preview_file_version"
        if let s = try? c.decodeIfPresent(String.self, forKey: .versionId) {
            self.versionId = s
        } else if let i = try? c.decodeIfPresent(Int.self, forKey: .versionId) {
            self.versionId = String(i)
        } else {
            self.versionId = ""
        }
        self.fileName = try c.decodeIfPresent(String.self, forKey: .fileName)
            ?? (try c.decodeIfPresent(String.self, forKey: .filename))
            ?? ""
        self.fileType = try c.decodeIfPresent(String.self, forKey: .fileType)
            ?? (try c.decodeIfPresent(String.self, forKey: .kind))
            ?? "text"
        self.previewText = try c.decodeIfPresent(String.self, forKey: .previewText)
            ?? (try c.decodeIfPresent(String.self, forKey: .content))
            ?? (try c.decodeIfPresent(String.self, forKey: .preview))
            ?? ""
        self.previewFilePath = try c.decodeIfPresent(String.self, forKey: .previewFilePath)
        self.truncated = try c.decodeIfPresent(Bool.self, forKey: .truncated) ?? false
        self.sizeBytes = try c.decodeIfPresent(Int64.self, forKey: .sizeBytes)
            ?? (try c.decodeIfPresent(Int64.self, forKey: .size))
            ?? 0
        self.sha256 = try c.decodeIfPresent(String.self, forKey: .sha256) ?? ""
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(versionId, forKey: .versionId)
        try c.encode(fileName, forKey: .fileName)
        try c.encode(fileType, forKey: .fileType)
        try c.encode(previewText, forKey: .previewText)
        try c.encode(truncated, forKey: .truncated)
        try c.encode(sizeBytes, forKey: .sizeBytes)
        try c.encode(sha256, forKey: .sha256)
        try c.encode(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct ExcelCellChange: Codable, Sendable, Equatable {
    public let sheet: String
    public let cell: String
    public let before: String
    public let after: String
    public let changeType: String

    enum CodingKeys: String, CodingKey {
        case sheet
        case cell
        case before
        case oldValue = "old_value"
        case after
        case newValue = "new_value"
        case changeType = "change_type"
        case type
    }

    public init(
        sheet: String,
        cell: String,
        before: String,
        after: String,
        changeType: String = "modified"
    ) {
        self.sheet = sheet
        self.cell = cell
        self.before = before
        self.after = after
        self.changeType = changeType
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.sheet = try c.decodeIfPresent(String.self, forKey: .sheet) ?? "Sheet1"
        self.cell = try c.decodeIfPresent(String.self, forKey: .cell) ?? ""
        self.before = try c.decodeIfPresent(String.self, forKey: .before)
            ?? (try c.decodeIfPresent(String.self, forKey: .oldValue))
            ?? ""
        self.after = try c.decodeIfPresent(String.self, forKey: .after)
            ?? (try c.decodeIfPresent(String.self, forKey: .newValue))
            ?? ""
        self.changeType = try c.decodeIfPresent(String.self, forKey: .changeType)
            ?? (try c.decodeIfPresent(String.self, forKey: .type))
            ?? "modified"
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(sheet, forKey: .sheet)
        try c.encode(cell, forKey: .cell)
        try c.encode(before, forKey: .before)
        try c.encode(after, forKey: .after)
        try c.encode(changeType, forKey: .changeType)
    }
}

public struct DiffLineItem: Codable, Sendable, Equatable {
    public let kind: String
    public let text: String
    public let oldLineNo: Int?
    public let newLineNo: Int?

    enum CodingKeys: String, CodingKey {
        case kind
        case type
        case text
        case line
        case content
        case oldLineNo = "old_line"
        case newLineNo = "new_line"
    }

    public init(kind: String, text: String, oldLineNo: Int? = nil, newLineNo: Int? = nil) {
        self.kind = kind
        self.text = text
        self.oldLineNo = oldLineNo
        self.newLineNo = newLineNo
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.kind = try c.decodeIfPresent(String.self, forKey: .kind)
            ?? (try c.decodeIfPresent(String.self, forKey: .type))
            ?? "ctx"
        self.text = try c.decodeIfPresent(String.self, forKey: .text)
            ?? (try c.decodeIfPresent(String.self, forKey: .line))
            ?? (try c.decodeIfPresent(String.self, forKey: .content))
            ?? ""
        self.oldLineNo = try c.decodeIfPresent(Int.self, forKey: .oldLineNo)
        self.newLineNo = try c.decodeIfPresent(Int.self, forKey: .newLineNo)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(kind, forKey: .kind)
        try c.encode(text, forKey: .text)
        try c.encodeIfPresent(oldLineNo, forKey: .oldLineNo)
        try c.encodeIfPresent(newLineNo, forKey: .newLineNo)
    }
}

public struct FileVersionDiffResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let diffType: String
    public let fromVersionId: String
    public let toVersionId: String
    public let summary: String
    public let addedCount: Int
    public let removedCount: Int
    public let modifiedCount: Int
    public let unifiedDiff: String
    public let lines: [DiffLineItem]
    public let cellChanges: [ExcelCellChange]
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case diffType = "diff_type"
        case kind
        case fromVersionId = "from_version_id"
        case versionA = "version_a"
        case toVersionId = "to_version_id"
        case versionB = "version_b"
        case summary
        case addedCount = "added_count"
        case added
        case removedCount = "removed_count"
        case removed
        case deletedCount = "deleted_count"
        case modifiedCount = "modified_count"
        case unifiedDiff = "unified_diff"
        case diffText = "diff_text"
        case lines
        case cellChanges = "cell_changes"
        case changes
        case error
    }

    private struct DiffSummaryObject: Decodable {
        let summaryText: String?
        let addedLines: Int?
        let removedLines: Int?
        let modifiedCells: Int?
        let addedCells: Int?
        let removedCells: Int?

        enum CodingKeys: String, CodingKey {
            case summaryText = "summary_text"
            case addedLines = "added_lines"
            case removedLines = "removed_lines"
            case modifiedCells = "modified_cells"
            case addedCells = "added_cells"
            case removedCells = "removed_cells"
        }
    }

    public init(
        ok: Bool,
        action: String = "diff_file_versions",
        diffType: String = "text",
        fromVersionId: String = "",
        toVersionId: String = "",
        summary: String = "",
        addedCount: Int = 0,
        removedCount: Int = 0,
        modifiedCount: Int = 0,
        unifiedDiff: String = "",
        lines: [DiffLineItem] = [],
        cellChanges: [ExcelCellChange] = [],
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.diffType = diffType
        self.fromVersionId = fromVersionId
        self.toVersionId = toVersionId
        self.summary = summary
        self.addedCount = addedCount
        self.removedCount = removedCount
        self.modifiedCount = modifiedCount
        self.unifiedDiff = unifiedDiff
        self.lines = lines
        self.cellChanges = cellChanges
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "diff_file_versions"
        self.diffType = try c.decodeIfPresent(String.self, forKey: .diffType)
            ?? (try c.decodeIfPresent(String.self, forKey: .kind))
            ?? "text"
        self.fromVersionId = try c.decodeIfPresent(String.self, forKey: .fromVersionId)
            ?? (try c.decodeIfPresent(String.self, forKey: .versionA))
            ?? ""
        self.toVersionId = try c.decodeIfPresent(String.self, forKey: .toVersionId)
            ?? (try c.decodeIfPresent(String.self, forKey: .versionB))
            ?? ""
        let summaryObj = try? c.decodeIfPresent(DiffSummaryObject.self, forKey: .summary)
        if let strSummary = try? c.decodeIfPresent(String.self, forKey: .summary) {
            self.summary = strSummary
        } else if let objText = summaryObj?.summaryText {
            self.summary = objText
        } else {
            self.summary = ""
        }
        self.addedCount = (try? c.decodeIfPresent(Int.self, forKey: .addedCount))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .added))
            ?? summaryObj?.addedLines
            ?? summaryObj?.addedCells
            ?? 0
        self.removedCount = (try? c.decodeIfPresent(Int.self, forKey: .removedCount))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .removed))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .deletedCount))
            ?? summaryObj?.removedLines
            ?? summaryObj?.removedCells
            ?? 0
        self.modifiedCount = (try? c.decodeIfPresent(Int.self, forKey: .modifiedCount))
            ?? summaryObj?.modifiedCells
            ?? 0
        self.unifiedDiff = try c.decodeIfPresent(String.self, forKey: .unifiedDiff)
            ?? (try c.decodeIfPresent(String.self, forKey: .diffText))
            ?? ""
        self.lines = try c.decodeIfPresent([DiffLineItem].self, forKey: .lines) ?? []
        self.cellChanges = try c.decodeIfPresent([ExcelCellChange].self, forKey: .cellChanges)
            ?? (try c.decodeIfPresent([ExcelCellChange].self, forKey: .changes))
            ?? []
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(diffType, forKey: .diffType)
        try c.encode(fromVersionId, forKey: .fromVersionId)
        try c.encode(toVersionId, forKey: .toVersionId)
        try c.encode(summary, forKey: .summary)
        try c.encode(addedCount, forKey: .addedCount)
        try c.encode(removedCount, forKey: .removedCount)
        try c.encode(modifiedCount, forKey: .modifiedCount)
        try c.encode(unifiedDiff, forKey: .unifiedDiff)
        try c.encode(lines, forKey: .lines)
        try c.encode(cellChanges, forKey: .cellChanges)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct RestoreFileVersionResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let versionId: String
    public let mode: String
    public let restoredPath: String
    public let expectedSha256: String
    public let actualSha256: String
    public let sha256Verified: Bool
    public let backupVersionId: String?
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case versionId = "version_id"
        case mode
        case restoredPath = "restored_path"
        case targetPath = "target_path"
        case expectedSha256 = "expected_sha256"
        case actualSha256 = "actual_sha256"
        case sha256Verified = "sha256_verified"
        case verified
        case backupVersionId = "backup_version_id"
        case preRestoreBackup = "pre_restore_backup"
        case message
        case error
    }

    private struct BackupVersionObject: Decodable {
        let versionId: String?
        enum CodingKeys: String, CodingKey {
            case versionId = "version_id"
        }
    }

    public init(
        ok: Bool,
        action: String = "restore_file_version",
        versionId: String = "",
        mode: String = "copy",
        restoredPath: String = "",
        expectedSha256: String = "",
        actualSha256: String = "",
        sha256Verified: Bool = false,
        backupVersionId: String? = nil,
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.versionId = versionId
        self.mode = mode
        self.restoredPath = restoredPath
        self.expectedSha256 = expectedSha256
        self.actualSha256 = actualSha256
        self.sha256Verified = sha256Verified
        self.backupVersionId = backupVersionId
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "restore_file_version"
        if let s = try? c.decodeIfPresent(String.self, forKey: .versionId) {
            self.versionId = s
        } else if let i = try? c.decodeIfPresent(Int.self, forKey: .versionId) {
            self.versionId = String(i)
        } else {
            self.versionId = ""
        }
        self.mode = try c.decodeIfPresent(String.self, forKey: .mode) ?? "copy"
        self.restoredPath = try c.decodeIfPresent(String.self, forKey: .restoredPath)
            ?? (try c.decodeIfPresent(String.self, forKey: .targetPath))
            ?? ""
        self.expectedSha256 = try c.decodeIfPresent(String.self, forKey: .expectedSha256) ?? ""
        self.actualSha256 = try c.decodeIfPresent(String.self, forKey: .actualSha256) ?? ""
        self.sha256Verified = try c.decodeIfPresent(Bool.self, forKey: .sha256Verified)
            ?? (try c.decodeIfPresent(Bool.self, forKey: .verified))
            ?? false
        if let s = try? c.decodeIfPresent(String.self, forKey: .backupVersionId) {
            self.backupVersionId = s
        } else if let i = try? c.decodeIfPresent(Int.self, forKey: .backupVersionId) {
            self.backupVersionId = String(i)
        } else if let nested = try? c.decodeIfPresent(BackupVersionObject.self, forKey: .preRestoreBackup),
                  let vid = nested.versionId {
            self.backupVersionId = vid
        } else {
            self.backupVersionId = nil
        }
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(versionId, forKey: .versionId)
        try c.encode(mode, forKey: .mode)
        try c.encode(restoredPath, forKey: .restoredPath)
        try c.encode(expectedSha256, forKey: .expectedSha256)
        try c.encode(actualSha256, forKey: .actualSha256)
        try c.encode(sha256Verified, forKey: .sha256Verified)
        try c.encodeIfPresent(backupVersionId, forKey: .backupVersionId)
        try c.encode(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

// MARK: - M5 可选云归档、电源调度、冷热分层与按需取回协议模型（对应 M5-C 10 动作 + M5-B 2 动作）

public struct CloudAdapterInfo: Codable, Sendable, Equatable {
    public let id: String
    public let name: String
    public let supported: Bool
    public let status: String
    public let note: String?

    enum CodingKeys: String, CodingKey {
        case id
        case provider
        case name
        case displayName = "display_name"
        case supported
        case status
        case note
        case description
    }

    public init(
        id: String,
        name: String,
        supported: Bool,
        status: String = "ready",
        note: String? = nil
    ) {
        self.id = id
        self.name = name
        self.supported = supported
        self.status = status
        self.note = note
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rawId = try c.decodeIfPresent(String.self, forKey: .id)
            ?? c.decodeIfPresent(String.self, forKey: .provider)
            ?? ""
        self.id = rawId
        let rawName = try c.decodeIfPresent(String.self, forKey: .name)
            ?? c.decodeIfPresent(String.self, forKey: .displayName)
        self.name = (rawName?.isEmpty == false ? rawName! : rawId)
        self.supported = try c.decodeIfPresent(Bool.self, forKey: .supported) ?? false
        self.status = try c.decodeIfPresent(String.self, forKey: .status) ?? (self.supported ? "ready" : "reserved")
        self.note = try c.decodeIfPresent(String.self, forKey: .note)
            ?? c.decodeIfPresent(String.self, forKey: .description)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(id, forKey: .id)
        try c.encode(name, forKey: .name)
        try c.encode(supported, forKey: .supported)
        try c.encode(status, forKey: .status)
        try c.encodeIfPresent(note, forKey: .note)
    }

    public static func defaultAdapters() -> [CloudAdapterInfo] {
        [
            CloudAdapterInfo(
                id: "gdrive_rclone",
                name: "Google Drive（via Rclone，默认优先）",
                supported: true,
                status: "ready",
                note: "通过 Restic + Rclone 加密传输至用户授权的 Google Drive"
            ),
            CloudAdapterInfo(
                id: "local_rclone",
                name: "本机 Rclone 演练仓库（离线端到端验证）",
                supported: true,
                status: "ready",
                note: "无需云端账号即可在本地验证 Restic + Rclone 归档、校验、释放与按需取回"
            ),
            CloudAdapterInfo(
                id: "quark",
                name: "夸克网盘（国内直连 · Cookie 授权）",
                supported: true,
                status: "ready",
                note: "通过纯 Python 夸克网盘 API + 本机 Restic REST 代理加密归档至夸克网盘"
            ),
            CloudAdapterInfo(
                id: "baidu",
                name: "百度网盘（开放平台 · 国内直连）",
                supported: true,
                status: "ready",
                note: "通过百度网盘官方开放平台 OAuth 2.0 + 本机 Restic REST 代理加密归档至 /apps/个人数字记忆"
            )
        ]
    }
}

public struct BaiduOAuthActionResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let message: String
    public let reason: String?
    public let error: String?
    public let hasAppCredentials: Bool
    public let authorized: Bool
    public let baiduName: String
    public let appKeyPreview: String

    enum CodingKeys: String, CodingKey {
        case ok, message, reason, error, authorized
        case hasAppCredentials = "has_app_credentials"
        case baiduName = "baidu_name"
        case appKeyPreview = "app_key_preview"
    }

    public init(
        ok: Bool,
        message: String = "",
        reason: String? = nil,
        error: String? = nil,
        hasAppCredentials: Bool = false,
        authorized: Bool = false,
        baiduName: String = "",
        appKeyPreview: String = ""
    ) {
        self.ok = ok
        self.message = message
        self.reason = reason
        self.error = error
        self.hasAppCredentials = hasAppCredentials
        self.authorized = authorized
        self.baiduName = baiduName
        self.appKeyPreview = appKeyPreview
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.reason = try c.decodeIfPresent(String.self, forKey: .reason)
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
        self.hasAppCredentials = try c.decodeIfPresent(Bool.self, forKey: .hasAppCredentials) ?? false
        self.authorized = try c.decodeIfPresent(Bool.self, forKey: .authorized) ?? false
        self.baiduName = try c.decodeIfPresent(String.self, forKey: .baiduName) ?? ""
        self.appKeyPreview = try c.decodeIfPresent(String.self, forKey: .appKeyPreview) ?? ""
    }
}

public struct QuarkAuthActionResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let message: String
    public let reason: String?
    public let error: String?
    public let hasCookie: Bool
    public let authorized: Bool
    public let nickname: String
    public let memberType: String
    public let freeGb: Double
    public let totalGb: Double

    enum CodingKeys: String, CodingKey {
        case ok, message, reason, error, authorized, nickname
        case hasCookie = "has_cookie"
        case memberType = "member_type"
        case freeGb = "free_gb"
        case totalGb = "total_gb"
    }

    public init(
        ok: Bool,
        message: String = "",
        reason: String? = nil,
        error: String? = nil,
        hasCookie: Bool = false,
        authorized: Bool = false,
        nickname: String = "",
        memberType: String = "",
        freeGb: Double = 0,
        totalGb: Double = 0
    ) {
        self.ok = ok
        self.message = message
        self.reason = reason
        self.error = error
        self.hasCookie = hasCookie
        self.authorized = authorized
        self.nickname = nickname
        self.memberType = memberType
        self.freeGb = freeGb
        self.totalGb = totalGb
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.reason = try c.decodeIfPresent(String.self, forKey: .reason)
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
        self.hasCookie = try c.decodeIfPresent(Bool.self, forKey: .hasCookie) ?? false
        self.authorized = try c.decodeIfPresent(Bool.self, forKey: .authorized) ?? false
        self.nickname = try c.decodeIfPresent(String.self, forKey: .nickname) ?? ""
        self.memberType = try c.decodeIfPresent(String.self, forKey: .memberType) ?? ""
        self.freeGb = try c.decodeIfPresent(Double.self, forKey: .freeGb) ?? 0
        self.totalGb = try c.decodeIfPresent(Double.self, forKey: .totalGb) ?? 0
    }
}

public struct CloudArchiveConfig: Codable, Sendable, Equatable {
    public var enabled: Bool
    public var provider: String
    public var remoteName: String
    public var remotePath: String
    public var allowedUploadProjects: [String]
    public var allowedUploadDirs: [String]
    public var onlyOnACPower: Bool
    public var pauseOnLowBattery: Bool
    public var lowBatteryThreshold: Int
    public var autoVerifyAfterUpload: Bool = true
    public var allowUnverifiedRelease: Bool = false
    public var providerSettings: [String:[String:String]] = [:]
    public var syncTargets: [String]

    enum CodingKeys: String, CodingKey {
        case enabled
        case provider
        case remoteProvider = "remote_provider"
        case remoteName = "remote_name"
        case remotePath = "remote_path"
        case allowedUploadProjects = "allowed_upload_projects"
        case allowedUploadDirs = "allowed_upload_dirs"
        case onlyOnACPower = "only_on_ac_power"
        case pauseOnLowBattery = "pause_on_low_battery"
        case lowBatteryThreshold = "low_battery_threshold"
        case autoVerifyAfterUpload = "auto_verify_after_upload"
        case allowUnverifiedRelease = "allow_unverified_release"
        case providerSettings = "provider_settings"
        case syncTargets = "sync_targets"
    }

    public init(
        enabled: Bool = false,
        provider: String = "gdrive_rclone",
        remoteName: String = "gdrive",
        remotePath: String = "PersonalDigitalMemory/restic_repo",
        allowedUploadProjects: [String] = [],
        allowedUploadDirs: [String] = [],
        onlyOnACPower: Bool = true,
        pauseOnLowBattery: Bool = true,
        lowBatteryThreshold: Int = 20,
        autoVerifyAfterUpload: Bool = true,
        allowUnverifiedRelease: Bool = false,
        syncTargets: [String] = []
    ) {
        self.enabled = enabled
        self.provider = provider
        self.remoteName = remoteName
        self.remotePath = remotePath
        self.allowedUploadProjects = allowedUploadProjects
        self.allowedUploadDirs = allowedUploadDirs
        self.onlyOnACPower = onlyOnACPower
        self.pauseOnLowBattery = pauseOnLowBattery
        self.lowBatteryThreshold = lowBatteryThreshold
        self.autoVerifyAfterUpload = autoVerifyAfterUpload
        self.allowUnverifiedRelease = allowUnverifiedRelease
        self.syncTargets = syncTargets
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.enabled = try c.decodeIfPresent(Bool.self, forKey: .enabled) ?? false
        self.provider = try c.decodeIfPresent(String.self, forKey: .provider)
            ?? (try c.decodeIfPresent(String.self, forKey: .remoteProvider))
            ?? "gdrive_rclone"
        self.remoteName = try c.decodeIfPresent(String.self, forKey: .remoteName) ?? "gdrive"
        self.remotePath = try c.decodeIfPresent(String.self, forKey: .remotePath) ?? "PersonalDigitalMemory/restic_repo"
        self.allowedUploadProjects = try c.decodeIfPresent([String].self, forKey: .allowedUploadProjects) ?? []
        self.allowedUploadDirs = try c.decodeIfPresent([String].self, forKey: .allowedUploadDirs) ?? []
        self.onlyOnACPower = try c.decodeIfPresent(Bool.self, forKey: .onlyOnACPower) ?? true
        self.pauseOnLowBattery = try c.decodeIfPresent(Bool.self, forKey: .pauseOnLowBattery) ?? true
        self.lowBatteryThreshold = try c.decodeIfPresent(Int.self, forKey: .lowBatteryThreshold) ?? 20
        self.autoVerifyAfterUpload = try c.decodeIfPresent(Bool.self, forKey: .autoVerifyAfterUpload) ?? true
        self.allowUnverifiedRelease = try c.decodeIfPresent(Bool.self, forKey: .allowUnverifiedRelease) ?? false
        self.providerSettings = try c.decodeIfPresent([String:[String:String]].self, forKey: .providerSettings) ?? [:]
        self.syncTargets = try c.decodeIfPresent([String].self, forKey: .syncTargets) ?? []
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(enabled, forKey: .enabled)
        try c.encode(provider, forKey: .provider)
        try c.encode(remoteName, forKey: .remoteName)
        try c.encode(remotePath, forKey: .remotePath)
        try c.encode(allowedUploadProjects, forKey: .allowedUploadProjects)
        try c.encode(allowedUploadDirs, forKey: .allowedUploadDirs)
        try c.encode(onlyOnACPower, forKey: .onlyOnACPower)
        try c.encode(pauseOnLowBattery, forKey: .pauseOnLowBattery)
        try c.encode(lowBatteryThreshold, forKey: .lowBatteryThreshold)
        try c.encode(autoVerifyAfterUpload, forKey: .autoVerifyAfterUpload)
        try c.encode(allowUnverifiedRelease, forKey: .allowUnverifiedRelease)
        try c.encode(providerSettings, forKey: .providerSettings)
        try c.encode(syncTargets, forKey: .syncTargets)
    }
}

public struct CloudArchiveConfigResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let config: CloudArchiveConfig
    public let adapters: [CloudAdapterInfo]
    public let resticAvailable: Bool
    public let rcloneAvailable: Bool
    public let resticVersion: String?
    public let rcloneVersion: String?
    public let queuePendingCount: Int
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case config
        case adapters
        case resticAvailable = "restic_available"
        case rcloneAvailable = "rclone_available"
        case resticVersion = "restic_version"
        case rcloneVersion = "rclone_version"
        case tools
        case queuePendingCount = "queue_pending_count"
        case pendingCount = "pending_count"
        case queuedCount = "queued_count"
        case message
        case error
    }

    private struct ToolsPayload: Decodable {
        let resticAvailable: Bool?
        let rcloneAvailable: Bool?
        let resticVersion: String?
        let rcloneVersion: String?

        enum CodingKeys: String, CodingKey {
            case resticAvailable = "restic_available"
            case rcloneAvailable = "rclone_available"
            case resticVersion = "restic_version"
            case rcloneVersion = "rclone_version"
        }
    }

    public init(
        ok: Bool,
        action: String = "get_cloud_archive_config",
        config: CloudArchiveConfig = CloudArchiveConfig(),
        adapters: [CloudAdapterInfo] = CloudAdapterInfo.defaultAdapters(),
        resticAvailable: Bool = false,
        rcloneAvailable: Bool = false,
        resticVersion: String? = nil,
        rcloneVersion: String? = nil,
        queuePendingCount: Int = 0,
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.config = config
        self.adapters = adapters.isEmpty ? CloudAdapterInfo.defaultAdapters() : adapters
        self.resticAvailable = resticAvailable
        self.rcloneAvailable = rcloneAvailable
        self.resticVersion = resticVersion
        self.rcloneVersion = rcloneVersion
        self.queuePendingCount = queuePendingCount
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "get_cloud_archive_config"
        self.config = try c.decodeIfPresent(CloudArchiveConfig.self, forKey: .config) ?? CloudArchiveConfig()
        let decodedAdapters = try c.decodeIfPresent([CloudAdapterInfo].self, forKey: .adapters) ?? []
        self.adapters = decodedAdapters.isEmpty ? CloudAdapterInfo.defaultAdapters() : decodedAdapters
        let toolsObj = try c.decodeIfPresent(ToolsPayload.self, forKey: .tools)
        self.resticAvailable = try c.decodeIfPresent(Bool.self, forKey: .resticAvailable)
            ?? toolsObj?.resticAvailable
            ?? false
        self.rcloneAvailable = try c.decodeIfPresent(Bool.self, forKey: .rcloneAvailable)
            ?? toolsObj?.rcloneAvailable
            ?? false
        self.resticVersion = try c.decodeIfPresent(String.self, forKey: .resticVersion)
            ?? toolsObj?.resticVersion
        self.rcloneVersion = try c.decodeIfPresent(String.self, forKey: .rcloneVersion)
            ?? toolsObj?.rcloneVersion
        self.queuePendingCount = try c.decodeIfPresent(Int.self, forKey: .queuePendingCount)
            ?? (try c.decodeIfPresent(Int.self, forKey: .pendingCount))
            ?? (try c.decodeIfPresent(Int.self, forKey: .queuedCount))
            ?? 0
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(config, forKey: .config)
        try c.encode(adapters, forKey: .adapters)
        try c.encode(resticAvailable, forKey: .resticAvailable)
        try c.encode(rcloneAvailable, forKey: .rcloneAvailable)
        try c.encodeIfPresent(resticVersion, forKey: .resticVersion)
        try c.encodeIfPresent(rcloneVersion, forKey: .rcloneVersion)
        try c.encode(queuePendingCount, forKey: .queuePendingCount)
        try c.encode(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct PowerStatusInfo: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let onACPower: Bool
    public let batteryPercent: Int
    public let charging: Bool
    public let source: String
    public let canUploadNow: Bool
    public let reason: String?
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case onACPower = "on_ac_power"
        case isACPower = "is_ac_power"
        case acPower = "ac_power"
        case batteryPercent = "battery_percent"
        case batteryLevel = "battery_level"
        case percent
        case charging
        case isCharging = "is_charging"
        case source
        case powerSource = "power_source"
        case canUploadNow = "can_upload_now"
        case uploadAllowed = "upload_allowed"
        case reason
        case error
    }

    public init(
        ok: Bool = true,
        action: String = "get_power_status",
        onACPower: Bool = true,
        batteryPercent: Int = 100,
        charging: Bool = false,
        source: String = "AC Power",
        canUploadNow: Bool = true,
        reason: String? = nil,
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.onACPower = onACPower
        self.batteryPercent = batteryPercent
        self.charging = charging
        self.source = source
        self.canUploadNow = canUploadNow
        self.reason = reason
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "get_power_status"
        self.onACPower = try c.decodeIfPresent(Bool.self, forKey: .onACPower)
            ?? (try c.decodeIfPresent(Bool.self, forKey: .isACPower))
            ?? (try c.decodeIfPresent(Bool.self, forKey: .acPower))
            ?? false
        self.batteryPercent = try c.decodeIfPresent(Int.self, forKey: .batteryPercent)
            ?? (try c.decodeIfPresent(Int.self, forKey: .batteryLevel))
            ?? (try c.decodeIfPresent(Int.self, forKey: .percent))
            ?? -1
        self.charging = try c.decodeIfPresent(Bool.self, forKey: .charging)
            ?? (try c.decodeIfPresent(Bool.self, forKey: .isCharging))
            ?? false
        self.source = try c.decodeIfPresent(String.self, forKey: .source)
            ?? (try c.decodeIfPresent(String.self, forKey: .powerSource))
            ?? (self.onACPower ? "AC Power" : "Battery Power")
        self.canUploadNow = try c.decodeIfPresent(Bool.self, forKey: .canUploadNow)
            ?? (try c.decodeIfPresent(Bool.self, forKey: .uploadAllowed))
            ?? self.onACPower
        self.reason = try c.decodeIfPresent(String.self, forKey: .reason)
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(onACPower, forKey: .onACPower)
        try c.encode(batteryPercent, forKey: .batteryPercent)
        try c.encode(charging, forKey: .charging)
        try c.encode(source, forKey: .source)
        try c.encode(canUploadNow, forKey: .canUploadNow)
        try c.encodeIfPresent(reason, forKey: .reason)
        try c.encodeIfPresent(error, forKey: .error)
    }

    public var displayBadgeText: String {
        if !ok {
            return "电源状态未知"
        }
        let pctText = batteryPercent >= 0 ? " · \(batteryPercent)%" : ""
        if onACPower {
            return "已插电\(pctText)"
        }
        if batteryPercent >= 0 && batteryPercent <= 20 {
            return "低电量\(pctText)"
        }
        return "电池供电\(pctText)"
    }
}

public struct TestCloudRemoteResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let connected: Bool
    public let provider: String
    public let remoteName: String
    public let remotePath: String
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case connected
        case reachable
        case provider
        case remoteName = "remote_name"
        case remotePath = "remote_path"
        case message
        case error
    }

    public init(
        ok: Bool,
        action: String = "test_cloud_remote",
        connected: Bool = false,
        provider: String = "gdrive_rclone",
        remoteName: String = "",
        remotePath: String = "",
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.connected = connected
        self.provider = provider
        self.remoteName = remoteName
        self.remotePath = remotePath
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "test_cloud_remote"
        self.connected = try c.decodeIfPresent(Bool.self, forKey: .connected)
            ?? (try c.decodeIfPresent(Bool.self, forKey: .reachable))
            ?? self.ok
        self.provider = try c.decodeIfPresent(String.self, forKey: .provider) ?? "gdrive_rclone"
        self.remoteName = try c.decodeIfPresent(String.self, forKey: .remoteName) ?? ""
        self.remotePath = try c.decodeIfPresent(String.self, forKey: .remotePath) ?? ""
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(connected, forKey: .connected)
        try c.encode(provider, forKey: .provider)
        try c.encode(remoteName, forKey: .remoteName)
        try c.encode(remotePath, forKey: .remotePath)
        try c.encode(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct CloudArchiveQueueResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let queuedCount: Int
    public let processedCount: Int
    public let failedCount: Int
    public let remainingCount: Int
    public let deferredReason: String?
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case queuedCount = "queued_count"
        case enqueuedCount = "enqueued_count"
        case processedCount = "processed_count"
        case uploadedCount = "uploaded_count"
        case syncedCount = "synced_count"
        case failedCount = "failed_count"
        case remainingCount = "remaining_count"
        case remainingQueued = "remaining_queued"
        case pendingCount = "pending_count"
        case deferredReason = "deferred_reason"
        case pausedReason = "paused_reason"
        case reason
        case message
        case error
    }

    public init(
        ok: Bool,
        action: String = "process_cloud_archive_queue",
        queuedCount: Int = 0,
        processedCount: Int = 0,
        failedCount: Int = 0,
        remainingCount: Int = 0,
        deferredReason: String? = nil,
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.queuedCount = queuedCount
        self.processedCount = processedCount
        self.failedCount = failedCount
        self.remainingCount = remainingCount
        self.deferredReason = deferredReason
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "process_cloud_archive_queue"
        self.queuedCount = try c.decodeIfPresent(Int.self, forKey: .queuedCount)
            ?? (try c.decodeIfPresent(Int.self, forKey: .enqueuedCount))
            ?? 0
        self.processedCount = try c.decodeIfPresent(Int.self, forKey: .processedCount)
            ?? (try c.decodeIfPresent(Int.self, forKey: .uploadedCount))
            ?? (try c.decodeIfPresent(Int.self, forKey: .syncedCount))
            ?? 0
        self.failedCount = try c.decodeIfPresent(Int.self, forKey: .failedCount) ?? 0
        self.remainingCount = try c.decodeIfPresent(Int.self, forKey: .remainingCount)
            ?? (try c.decodeIfPresent(Int.self, forKey: .remainingQueued))
            ?? (try c.decodeIfPresent(Int.self, forKey: .pendingCount))
            ?? 0
        let reason = try c.decodeIfPresent(String.self, forKey: .deferredReason)
            ?? (try c.decodeIfPresent(String.self, forKey: .pausedReason))
            ?? (try c.decodeIfPresent(String.self, forKey: .reason))
        // "processed" is a successful limit=1 batch, not a pause.
        self.deferredReason = reason == "processed" || reason == "queue_empty" ? nil : reason
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(queuedCount, forKey: .queuedCount)
        try c.encode(processedCount, forKey: .processedCount)
        try c.encode(failedCount, forKey: .failedCount)
        try c.encode(remainingCount, forKey: .remainingCount)
        try c.encodeIfPresent(deferredReason, forKey: .deferredReason)
        try c.encode(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct CloudArchiveItem: Codable, Sendable, Equatable {
    public var providerChecks: [String:Bool] = [:]
    public var providerErrors: [String:String] = [:]
    public let versionId: String
    public let filePath: String
    public let fileName: String
    public let project: String
    public let versionNumber: Int
    public let storageTier: String
    public let cloudSnapshotId: String?
    public let remoteProvider: String
    public let remoteProviders: [String]
    public let verified: Bool
    public let verifiedAt: String?
    public let sha256: String
    public let sizeBytes: Int64
    public let capturedAt: String
    public let needsCloudRetrieve: Bool

    enum CodingKeys: String, CodingKey {
        case versionId = "version_id"
        case id
        case filePath = "file_path"
        case path
        case fileName = "file_name"
        case filename
        case project
        case versionNumber = "version_number"
        case versionNum = "version_num"
        case versionNo = "version_no"
        case storageTier = "storage_tier"
        case tier
        case cloudSnapshotId = "cloud_snapshot_id"
        case snapshotId = "snapshot_id"
        case remoteProvider = "remote_provider"
        case providerChecks = "provider_checks"
        case providerErrors = "provider_errors"
        case remoteProviders = "remote_providers"
        case provider
        case verified
        case isVerified = "is_verified"
        case verifiedAt = "verified_at"
        case sha256
        case contentSha256 = "content_sha256"
        case sizeBytes = "size_bytes"
        case size
        case capturedAt = "captured_at"
        case timestamp
        case needsCloudRetrieve = "needs_cloud_retrieve"
    }

    public init(
        versionId: String,
        filePath: String,
        fileName: String? = nil,
        project: String = "未分类",
        versionNumber: Int = 1,
        storageTier: String = "hot_local",
        cloudSnapshotId: String? = nil,
        remoteProvider: String = "gdrive_rclone",
        remoteProviders: [String]? = nil,
        verified: Bool = false,
        verifiedAt: String? = nil,
        sha256: String = "",
        sizeBytes: Int64 = 0,
        capturedAt: String = "-",
        needsCloudRetrieve: Bool? = nil
    ) {
        self.versionId = versionId
        self.filePath = filePath
        self.fileName = fileName ?? URL(fileURLWithPath: filePath).lastPathComponent
        self.project = project
        self.versionNumber = versionNumber
        self.storageTier = storageTier
        self.cloudSnapshotId = cloudSnapshotId
        self.remoteProvider = remoteProvider
        self.remoteProviders = (remoteProviders?.isEmpty == false) ? remoteProviders! : [remoteProvider]
        self.verified = verified
        self.verifiedAt = verifiedAt
        self.sha256 = sha256
        self.sizeBytes = sizeBytes
        self.capturedAt = capturedAt
        self.needsCloudRetrieve = needsCloudRetrieve ?? (storageTier == "cold_cloud")
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let strId = try? c.decodeIfPresent(String.self, forKey: .versionId) {
            self.versionId = strId
        } else if let intId = try? c.decodeIfPresent(Int.self, forKey: .versionId) {
            self.versionId = String(intId)
        } else if let strId = try? c.decodeIfPresent(String.self, forKey: .id) {
            self.versionId = strId
        } else if let intId = try? c.decodeIfPresent(Int.self, forKey: .id) {
            self.versionId = String(intId)
        } else {
            self.versionId = ""
        }
        let resolvedPath = try c.decodeIfPresent(String.self, forKey: .filePath)
            ?? (try c.decodeIfPresent(String.self, forKey: .path))
            ?? ""
        self.filePath = resolvedPath
        let rawName = try c.decodeIfPresent(String.self, forKey: .fileName)
            ?? (try c.decodeIfPresent(String.self, forKey: .filename))
        self.fileName = (rawName?.isEmpty == false)
            ? rawName!
            : URL(fileURLWithPath: resolvedPath).lastPathComponent
        self.project = try c.decodeIfPresent(String.self, forKey: .project) ?? "未分类"
        self.versionNumber = try c.decodeIfPresent(Int.self, forKey: .versionNumber)
            ?? (try c.decodeIfPresent(Int.self, forKey: .versionNum))
            ?? (try c.decodeIfPresent(Int.self, forKey: .versionNo))
            ?? 1
        let resolvedTier = try c.decodeIfPresent(String.self, forKey: .storageTier)
            ?? (try c.decodeIfPresent(String.self, forKey: .tier))
            ?? "hot_local"
        self.storageTier = resolvedTier
        self.cloudSnapshotId = try c.decodeIfPresent(String.self, forKey: .cloudSnapshotId)
            ?? (try c.decodeIfPresent(String.self, forKey: .snapshotId))
        let resolvedProv = try c.decodeIfPresent(String.self, forKey: .remoteProvider)
            ?? (try c.decodeIfPresent(String.self, forKey: .provider))
            ?? "gdrive_rclone"
        self.remoteProvider = resolvedProv
        providerChecks = try c.decodeIfPresent([String:Bool].self, forKey: .providerChecks) ?? [:]
        providerErrors = try c.decodeIfPresent([String:String].self, forKey: .providerErrors) ?? [:]
        let decodedProvs = try c.decodeIfPresent([String].self, forKey: .remoteProviders) ?? []
        self.remoteProviders = decodedProvs.isEmpty ? [resolvedProv] : decodedProvs
        let rawVerifiedAt = try c.decodeIfPresent(String.self, forKey: .verifiedAt)
        self.verifiedAt = rawVerifiedAt
        self.verified = try c.decodeIfPresent(Bool.self, forKey: .verified)
            ?? (try c.decodeIfPresent(Bool.self, forKey: .isVerified))
            ?? false
        self.sha256 = try c.decodeIfPresent(String.self, forKey: .sha256)
            ?? (try c.decodeIfPresent(String.self, forKey: .contentSha256))
            ?? ""
        self.sizeBytes = try c.decodeIfPresent(Int64.self, forKey: .sizeBytes)
            ?? (try c.decodeIfPresent(Int64.self, forKey: .size))
            ?? 0
        self.capturedAt = try c.decodeIfPresent(String.self, forKey: .capturedAt)
            ?? (try c.decodeIfPresent(String.self, forKey: .timestamp))
            ?? "-"
        self.needsCloudRetrieve = try c.decodeIfPresent(Bool.self, forKey: .needsCloudRetrieve)
            ?? (resolvedTier == "cold_cloud")
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(versionId, forKey: .versionId)
        try c.encode(filePath, forKey: .filePath)
        try c.encode(fileName, forKey: .fileName)
        try c.encode(project, forKey: .project)
        try c.encode(versionNumber, forKey: .versionNumber)
        try c.encode(storageTier, forKey: .storageTier)
        try c.encodeIfPresent(cloudSnapshotId, forKey: .cloudSnapshotId)
        try c.encode(remoteProvider, forKey: .remoteProvider)
        try c.encode(verified, forKey: .verified)
        try c.encodeIfPresent(verifiedAt, forKey: .verifiedAt)
        try c.encode(sha256, forKey: .sha256)
        try c.encode(sizeBytes, forKey: .sizeBytes)
        try c.encode(capturedAt, forKey: .capturedAt)
        try c.encode(needsCloudRetrieve, forKey: .needsCloudRetrieve)
    }

    public var displayTierLabel: String {
        switch storageTier {
        case "synced_both":
            return "双份同步"
        case "cold_cloud":
            return "纯云端冷数据"
        default:
            return "热数据(本地)"
        }
    }

    public var shortSnapshotId: String {
        guard let sid = cloudSnapshotId, !sid.isEmpty else { return "-" }
        return String(sid.prefix(10))
    }

    public var canSafelyReleaseLocalCopy: Bool {
        verified && storageTier == "synced_both" && (cloudSnapshotId?.isEmpty == false)
    }

    public var canRetrieveFromCloud: Bool {
        cloudSnapshotId?.isEmpty == false
    }

    public var formattedSize: String {
        Self.formatBytes(sizeBytes)
    }

    public static func formatBytes(_ bytes: Int64) -> String {
        let b = Double(max(0, bytes))
        if b < 1024 {
            return "\(max(0, bytes)) B"
        } else if b < 1024 * 1024 {
            return String(format: "%.1f KB", b / 1024.0)
        } else if b < 1024 * 1024 * 1024 {
            return String(format: "%.2f MB", b / (1024.0 * 1024.0))
        } else {
            return String(format: "%.2f GB", b / (1024.0 * 1024.0 * 1024.0))
        }
    }
}

public struct CloudArchiveListResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let items: [CloudArchiveItem]
    public let total: Int
    public let queuePendingCount: Int
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case items
        case archives
        case total
        case queuePendingCount = "queue_pending_count"
        case pendingCount = "pending_count"
        case queuedCount = "queued_count"
        case error
    }

    public init(
        ok: Bool,
        action: String = "list_cloud_archives",
        items: [CloudArchiveItem] = [],
        total: Int = 0,
        queuePendingCount: Int = 0,
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.items = items
        self.total = total
        self.queuePendingCount = queuePendingCount
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "list_cloud_archives"
        self.items = try c.decodeIfPresent([CloudArchiveItem].self, forKey: .items)
            ?? (try c.decodeIfPresent([CloudArchiveItem].self, forKey: .archives))
            ?? []
        self.total = try c.decodeIfPresent(Int.self, forKey: .total) ?? self.items.count
        self.queuePendingCount = try c.decodeIfPresent(Int.self, forKey: .queuePendingCount)
            ?? (try c.decodeIfPresent(Int.self, forKey: .pendingCount))
            ?? (try c.decodeIfPresent(Int.self, forKey: .queuedCount))
            ?? 0
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(items, forKey: .items)
        try c.encode(total, forKey: .total)
        try c.encode(queuePendingCount, forKey: .queuePendingCount)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct VerifyCloudArchiveResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let versionId: String
    public let verified: Bool
    public let cloudSnapshotId: String?
    public let verifiedAt: String?
    public let expectedSha256: String
    public let actualSha256: String
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case versionId = "version_id"
        case verified
        case sha256Verified = "sha256_verified"
        case cloudSnapshotId = "cloud_snapshot_id"
        case snapshotId = "snapshot_id"
        case verifiedAt = "verified_at"
        case expectedSha256 = "expected_sha256"
        case actualSha256 = "actual_sha256"
        case message
        case error
    }

    public init(
        ok: Bool,
        action: String = "verify_cloud_archive",
        versionId: String = "",
        verified: Bool = false,
        cloudSnapshotId: String? = nil,
        verifiedAt: String? = nil,
        expectedSha256: String = "",
        actualSha256: String = "",
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.versionId = versionId
        self.verified = verified
        self.cloudSnapshotId = cloudSnapshotId
        self.verifiedAt = verifiedAt
        self.expectedSha256 = expectedSha256
        self.actualSha256 = actualSha256
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "verify_cloud_archive"
        if let s = try? c.decodeIfPresent(String.self, forKey: .versionId) {
            self.versionId = s
        } else if let i = try? c.decodeIfPresent(Int.self, forKey: .versionId) {
            self.versionId = String(i)
        } else {
            self.versionId = ""
        }
        self.verified = try c.decodeIfPresent(Bool.self, forKey: .verified)
            ?? (try c.decodeIfPresent(Bool.self, forKey: .sha256Verified))
            ?? false
        self.cloudSnapshotId = try c.decodeIfPresent(String.self, forKey: .cloudSnapshotId)
            ?? (try c.decodeIfPresent(String.self, forKey: .snapshotId))
        self.verifiedAt = try c.decodeIfPresent(String.self, forKey: .verifiedAt)
        self.expectedSha256 = try c.decodeIfPresent(String.self, forKey: .expectedSha256) ?? ""
        self.actualSha256 = try c.decodeIfPresent(String.self, forKey: .actualSha256) ?? ""
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(versionId, forKey: .versionId)
        try c.encode(verified, forKey: .verified)
        try c.encodeIfPresent(cloudSnapshotId, forKey: .cloudSnapshotId)
        try c.encodeIfPresent(verifiedAt, forKey: .verifiedAt)
        try c.encode(expectedSha256, forKey: .expectedSha256)
        try c.encode(actualSha256, forKey: .actualSha256)
        try c.encode(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct ReleaseLocalCopyResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let versionId: String
    public let released: Bool
    public let storageTier: String
    public let freedBytes: Int64
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case versionId = "version_id"
        case released
        case storageTier = "storage_tier"
        case freedBytes = "freed_bytes"
        case releasedBytes = "released_bytes"
        case message
        case error
    }

    public init(
        ok: Bool,
        action: String = "release_local_copy",
        versionId: String = "",
        released: Bool = false,
        storageTier: String = "synced_both",
        freedBytes: Int64 = 0,
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.versionId = versionId
        self.released = released
        self.storageTier = storageTier
        self.freedBytes = freedBytes
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "release_local_copy"
        if let s = try? c.decodeIfPresent(String.self, forKey: .versionId) {
            self.versionId = s
        } else if let i = try? c.decodeIfPresent(Int.self, forKey: .versionId) {
            self.versionId = String(i)
        } else {
            self.versionId = ""
        }
        self.released = try c.decodeIfPresent(Bool.self, forKey: .released) ?? self.ok
        self.storageTier = try c.decodeIfPresent(String.self, forKey: .storageTier) ?? (self.released ? "cold_cloud" : "synced_both")
        self.freedBytes = try c.decodeIfPresent(Int64.self, forKey: .freedBytes)
            ?? (try c.decodeIfPresent(Int64.self, forKey: .releasedBytes))
            ?? 0
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(versionId, forKey: .versionId)
        try c.encode(released, forKey: .released)
        try c.encode(storageTier, forKey: .storageTier)
        try c.encode(freedBytes, forKey: .freedBytes)
        try c.encode(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct RetrieveCloudVersionResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let versionId: String
    public let restoredPath: String
    public let sha256Verified: Bool
    public let expectedSha256: String
    public let actualSha256: String
    public let storageTier: String
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case versionId = "version_id"
        case restoredPath = "restored_path"
        case targetPath = "target_path"
        case sha256Verified = "sha256_verified"
        case verified
        case expectedSha256 = "expected_sha256"
        case actualSha256 = "actual_sha256"
        case storageTier = "storage_tier"
        case message
        case error
    }

    public init(
        ok: Bool,
        action: String = "retrieve_cloud_version",
        versionId: String = "",
        restoredPath: String = "",
        sha256Verified: Bool = false,
        expectedSha256: String = "",
        actualSha256: String = "",
        storageTier: String = "cold_cloud",
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.versionId = versionId
        self.restoredPath = restoredPath
        self.sha256Verified = sha256Verified
        self.expectedSha256 = expectedSha256
        self.actualSha256 = actualSha256
        self.storageTier = storageTier
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "retrieve_cloud_version"
        if let s = try? c.decodeIfPresent(String.self, forKey: .versionId) {
            self.versionId = s
        } else if let i = try? c.decodeIfPresent(Int.self, forKey: .versionId) {
            self.versionId = String(i)
        } else {
            self.versionId = ""
        }
        self.restoredPath = try c.decodeIfPresent(String.self, forKey: .restoredPath)
            ?? (try c.decodeIfPresent(String.self, forKey: .targetPath))
            ?? ""
        self.sha256Verified = try c.decodeIfPresent(Bool.self, forKey: .sha256Verified)
            ?? (try c.decodeIfPresent(Bool.self, forKey: .verified))
            ?? false
        self.expectedSha256 = try c.decodeIfPresent(String.self, forKey: .expectedSha256) ?? ""
        self.actualSha256 = try c.decodeIfPresent(String.self, forKey: .actualSha256) ?? ""
        self.storageTier = try c.decodeIfPresent(String.self, forKey: .storageTier) ?? "cold_cloud"
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(versionId, forKey: .versionId)
        try c.encode(restoredPath, forKey: .restoredPath)
        try c.encode(sha256Verified, forKey: .sha256Verified)
        try c.encode(expectedSha256, forKey: .expectedSha256)
        try c.encode(actualSha256, forKey: .actualSha256)
        try c.encode(storageTier, forKey: .storageTier)
        try c.encode(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct TierBucketStats: Codable, Sendable, Equatable {
    public let files: Int
    public let versions: Int
    public let bytes: Int64

    enum CodingKeys: String, CodingKey {
        case files
        case fileCount = "file_count"
        case versions
        case versionCount = "version_count"
        case bytes
        case totalBytes = "total_bytes"
        case sizeBytes = "size_bytes"
    }

    public init(files: Int = 0, versions: Int = 0, bytes: Int64 = 0) {
        self.files = files
        self.versions = versions
        self.bytes = bytes
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.files = try c.decodeIfPresent(Int.self, forKey: .files)
            ?? (try c.decodeIfPresent(Int.self, forKey: .fileCount))
            ?? 0
        self.versions = try c.decodeIfPresent(Int.self, forKey: .versions)
            ?? (try c.decodeIfPresent(Int.self, forKey: .versionCount))
            ?? 0
        self.bytes = try c.decodeIfPresent(Int64.self, forKey: .totalBytes)
            ?? (try c.decodeIfPresent(Int64.self, forKey: .bytes))
            ?? (try c.decodeIfPresent(Int64.self, forKey: .sizeBytes))
            ?? 0
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(files, forKey: .files)
        try c.encode(versions, forKey: .versions)
        try c.encode(bytes, forKey: .bytes)
    }
}

public struct StorageTierSummaryResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let hotLocal: TierBucketStats
    public let syncedBoth: TierBucketStats
    public let coldCloud: TierBucketStats
    public let localUsedBytes: Int64
    public let freedBytes: Int64
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case tiers
        case summary
        case hotLocal = "hot_local"
        case syncedBoth = "synced_both"
        case coldCloud = "cold_cloud"
        case hotLocalFiles = "hot_local_files"
        case hotLocalVersions = "hot_local_versions"
        case hotLocalBytes = "hot_local_bytes"
        case syncedBothFiles = "synced_both_files"
        case syncedBothVersions = "synced_both_versions"
        case syncedBothBytes = "synced_both_bytes"
        case coldCloudFiles = "cold_cloud_files"
        case coldCloudVersions = "cold_cloud_versions"
        case coldCloudBytes = "cold_cloud_bytes"
        case localUsedBytes = "local_used_bytes"
        case freedBytes = "freed_bytes"
        case savedLocalBytes = "saved_local_bytes"
        case releasedBytes = "released_bytes"
        case error
    }

    private struct NestedTiers: Decodable {
        let hotLocal: TierBucketStats?
        let syncedBoth: TierBucketStats?
        let coldCloud: TierBucketStats?

        enum CodingKeys: String, CodingKey {
            case hotLocal = "hot_local"
            case syncedBoth = "synced_both"
            case coldCloud = "cold_cloud"
        }
    }

    public init(
        ok: Bool = true,
        action: String = "get_storage_tier_summary",
        hotLocal: TierBucketStats = TierBucketStats(),
        syncedBoth: TierBucketStats = TierBucketStats(),
        coldCloud: TierBucketStats = TierBucketStats(),
        localUsedBytes: Int64? = nil,
        freedBytes: Int64? = nil,
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.hotLocal = hotLocal
        self.syncedBoth = syncedBoth
        self.coldCloud = coldCloud
        self.localUsedBytes = localUsedBytes ?? (hotLocal.bytes + syncedBoth.bytes)
        self.freedBytes = freedBytes ?? coldCloud.bytes
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "get_storage_tier_summary"

        let nested = (try? c.decodeIfPresent(NestedTiers.self, forKey: .tiers))
            ?? (try? c.decodeIfPresent(NestedTiers.self, forKey: .summary))

        let hot = (try? c.decodeIfPresent(TierBucketStats.self, forKey: .hotLocal))
            ?? nested?.hotLocal
            ?? TierBucketStats(
                files: (try? c.decodeIfPresent(Int.self, forKey: .hotLocalFiles)) ?? 0,
                versions: (try? c.decodeIfPresent(Int.self, forKey: .hotLocalVersions)) ?? 0,
                bytes: (try? c.decodeIfPresent(Int64.self, forKey: .hotLocalBytes)) ?? 0
            )
        let synced = (try? c.decodeIfPresent(TierBucketStats.self, forKey: .syncedBoth))
            ?? nested?.syncedBoth
            ?? TierBucketStats(
                files: (try? c.decodeIfPresent(Int.self, forKey: .syncedBothFiles)) ?? 0,
                versions: (try? c.decodeIfPresent(Int.self, forKey: .syncedBothVersions)) ?? 0,
                bytes: (try? c.decodeIfPresent(Int64.self, forKey: .syncedBothBytes)) ?? 0
            )
        let cold = (try? c.decodeIfPresent(TierBucketStats.self, forKey: .coldCloud))
            ?? nested?.coldCloud
            ?? TierBucketStats(
                files: (try? c.decodeIfPresent(Int.self, forKey: .coldCloudFiles)) ?? 0,
                versions: (try? c.decodeIfPresent(Int.self, forKey: .coldCloudVersions)) ?? 0,
                bytes: (try? c.decodeIfPresent(Int64.self, forKey: .coldCloudBytes)) ?? 0
            )

        self.hotLocal = hot
        self.syncedBoth = synced
        self.coldCloud = cold
        self.localUsedBytes = try c.decodeIfPresent(Int64.self, forKey: .localUsedBytes)
            ?? (hot.bytes + synced.bytes)
        self.freedBytes = try c.decodeIfPresent(Int64.self, forKey: .freedBytes)
            ?? (try c.decodeIfPresent(Int64.self, forKey: .savedLocalBytes))
            ?? (try c.decodeIfPresent(Int64.self, forKey: .releasedBytes))
            ?? cold.bytes
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(hotLocal, forKey: .hotLocal)
        try c.encode(syncedBoth, forKey: .syncedBoth)
        try c.encode(coldCloud, forKey: .coldCloud)
        try c.encode(localUsedBytes, forKey: .localUsedBytes)
        try c.encode(freedBytes, forKey: .freedBytes)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

public struct TieredSearchItem: Codable, Sendable, Equatable {
    public let versionId: String
    public let filePath: String
    public let fileName: String
    public let project: String
    public let versionNumber: Int
    public let storageTier: String
    public let cloudSnapshotId: String?
    public let remoteProvider: String?
    public let needsCloudRetrieve: Bool
    public let hint: String?
    public let capturedAt: String

    enum CodingKeys: String, CodingKey {
        case versionId = "version_id"
        case id
        case filePath = "file_path"
        case path
        case fileName = "file_name"
        case filename
        case project
        case versionNumber = "version_number"
        case versionNum = "version_num"
        case versionNo = "version_no"
        case storageTier = "storage_tier"
        case tier
        case cloudSnapshotId = "cloud_snapshot_id"
        case snapshotId = "snapshot_id"
        case remoteProvider = "remote_provider"
        case remoteProviders = "remote_providers"
        case provider
        case needsCloudRetrieve = "needs_cloud_retrieve"
        case hint
        case notice
        case message
        case capturedAt = "captured_at"
        case timestamp
    }

    public init(
        versionId: String,
        filePath: String,
        fileName: String? = nil,
        project: String = "未分类",
        versionNumber: Int = 1,
        storageTier: String = "hot_local",
        cloudSnapshotId: String? = nil,
        remoteProvider: String? = nil,
        needsCloudRetrieve: Bool? = nil,
        hint: String? = nil,
        capturedAt: String = "-"
    ) {
        self.versionId = versionId
        self.filePath = filePath
        self.fileName = fileName ?? URL(fileURLWithPath: filePath).lastPathComponent
        self.project = project
        self.versionNumber = versionNumber
        self.storageTier = storageTier
        self.cloudSnapshotId = cloudSnapshotId
        self.remoteProvider = remoteProvider
        self.needsCloudRetrieve = needsCloudRetrieve ?? (storageTier == "cold_cloud")
        self.hint = hint
        self.capturedAt = capturedAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let strId = try? c.decodeIfPresent(String.self, forKey: .versionId) {
            self.versionId = strId
        } else if let intId = try? c.decodeIfPresent(Int.self, forKey: .versionId) {
            self.versionId = String(intId)
        } else if let strId = try? c.decodeIfPresent(String.self, forKey: .id) {
            self.versionId = strId
        } else if let intId = try? c.decodeIfPresent(Int.self, forKey: .id) {
            self.versionId = String(intId)
        } else {
            self.versionId = ""
        }
        let resolvedPath = try c.decodeIfPresent(String.self, forKey: .filePath)
            ?? (try c.decodeIfPresent(String.self, forKey: .path))
            ?? ""
        self.filePath = resolvedPath
        let rawName = try c.decodeIfPresent(String.self, forKey: .fileName)
            ?? (try c.decodeIfPresent(String.self, forKey: .filename))
        self.fileName = (rawName?.isEmpty == false)
            ? rawName!
            : URL(fileURLWithPath: resolvedPath).lastPathComponent
        self.project = try c.decodeIfPresent(String.self, forKey: .project) ?? "未分类"
        self.versionNumber = try c.decodeIfPresent(Int.self, forKey: .versionNumber)
            ?? (try c.decodeIfPresent(Int.self, forKey: .versionNum))
            ?? (try c.decodeIfPresent(Int.self, forKey: .versionNo))
            ?? 1
        let resolvedTier = try c.decodeIfPresent(String.self, forKey: .storageTier)
            ?? (try c.decodeIfPresent(String.self, forKey: .tier))
            ?? "hot_local"
        self.storageTier = resolvedTier
        self.cloudSnapshotId = try c.decodeIfPresent(String.self, forKey: .cloudSnapshotId)
            ?? (try c.decodeIfPresent(String.self, forKey: .snapshotId))
        self.remoteProvider = try c.decodeIfPresent(String.self, forKey: .remoteProvider)
            ?? (try c.decodeIfPresent(String.self, forKey: .provider))
        self.needsCloudRetrieve = try c.decodeIfPresent(Bool.self, forKey: .needsCloudRetrieve)
            ?? (resolvedTier == "cold_cloud")
        self.hint = try c.decodeIfPresent(String.self, forKey: .hint)
            ?? (try c.decodeIfPresent(String.self, forKey: .notice))
            ?? (try c.decodeIfPresent(String.self, forKey: .message))
        self.capturedAt = try c.decodeIfPresent(String.self, forKey: .capturedAt)
            ?? (try c.decodeIfPresent(String.self, forKey: .timestamp))
            ?? "-"
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(versionId, forKey: .versionId)
        try c.encode(filePath, forKey: .filePath)
        try c.encode(fileName, forKey: .fileName)
        try c.encode(project, forKey: .project)
        try c.encode(versionNumber, forKey: .versionNumber)
        try c.encode(storageTier, forKey: .storageTier)
        try c.encodeIfPresent(cloudSnapshotId, forKey: .cloudSnapshotId)
        try c.encodeIfPresent(remoteProvider, forKey: .remoteProvider)
        try c.encode(needsCloudRetrieve, forKey: .needsCloudRetrieve)
        try c.encodeIfPresent(hint, forKey: .hint)
        try c.encode(capturedAt, forKey: .capturedAt)
    }
}

public struct TieredSearchResponse: Codable, Sendable, Equatable {
    public let ok: Bool
    public let action: String
    public let query: String
    public let items: [TieredSearchItem]
    public let total: Int
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case query
        case items
        case results
        case total
        case message
        case error
    }

    public init(
        ok: Bool = true,
        action: String = "search_tiered_versions",
        query: String = "",
        items: [TieredSearchItem] = [],
        total: Int = 0,
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.action = action
        self.query = query
        self.items = items
        self.total = total
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.action = try c.decodeIfPresent(String.self, forKey: .action) ?? "search_tiered_versions"
        self.query = try c.decodeIfPresent(String.self, forKey: .query) ?? ""
        self.items = try c.decodeIfPresent([TieredSearchItem].self, forKey: .items)
            ?? (try c.decodeIfPresent([TieredSearchItem].self, forKey: .results))
            ?? []
        self.total = try c.decodeIfPresent(Int.self, forKey: .total) ?? self.items.count
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(action, forKey: .action)
        try c.encode(query, forKey: .query)
        try c.encode(items, forKey: .items)
        try c.encode(total, forKey: .total)
        try c.encode(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}


// MARK: - M7-1 可搜索模型选择器与智能复盘数据模型

public struct ModelOptionItem: Codable, Equatable, Hashable {
    public let id: String
    public let label: String
    public let tag: String
    public let source: String
    public let efforts: [String]
    public let defaultEffort: String

    public init(
        id: String,
        label: String = "",
        tag: String = "",
        source: String = "preset",
        efforts: [String] = [],
        defaultEffort: String = ""
    ) {
        self.id = id
        self.label = label.isEmpty ? id : label
        self.tag = tag
        self.source = source
        self.efforts = efforts
        self.defaultEffort = defaultEffort
    }

    enum CodingKeys: String, CodingKey {
        case id, label, tag, source, efforts
        case defaultEffort = "default_effort"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let idVal = try c.decodeIfPresent(String.self, forKey: .id) ?? ""
        self.id = idVal
        let lbl = try c.decodeIfPresent(String.self, forKey: .label) ?? ""
        self.label = lbl.isEmpty ? idVal : lbl
        self.tag = try c.decodeIfPresent(String.self, forKey: .tag) ?? ""
        self.source = try c.decodeIfPresent(String.self, forKey: .source) ?? "preset"
        self.efforts = try c.decodeIfPresent([String].self, forKey: .efforts) ?? []
        self.defaultEffort = try c.decodeIfPresent(String.self, forKey: .defaultEffort) ?? ""
    }
}

public struct ProviderPresetItem: Codable, Equatable {
    public let id: String
    public let label: String
    public let defaultModel: String
    public let defaultBaseUrl: String
    public let allowedHosts: [String]
    public let pricePer1kTokensCny: Double
    public let apiStyle: String
    public let presetModels: [ModelOptionItem]

    enum CodingKeys: String, CodingKey {
        case id, label
        case defaultModel = "default_model"
        case defaultBaseUrl = "default_base_url"
        case allowedHosts = "allowed_hosts"
        case pricePer1kTokensCny = "price_per_1k_tokens_cny"
        case apiStyle = "api_style"
        case presetModels = "preset_models"
    }

    public init(
        id: String,
        label: String,
        defaultModel: String,
        defaultBaseUrl: String,
        allowedHosts: [String] = [],
        pricePer1kTokensCny: Double = 0.004,
        apiStyle: String = "openai",
        presetModels: [ModelOptionItem] = []
    ) {
        self.id = id
        self.label = label
        self.defaultModel = defaultModel
        self.defaultBaseUrl = defaultBaseUrl
        self.allowedHosts = allowedHosts
        self.pricePer1kTokensCny = pricePer1kTokensCny
        self.apiStyle = apiStyle
        self.presetModels = presetModels
    }
}

public struct ModelPresetsResponse: Codable {
    public let ok: Bool
    public let providers: [ProviderPresetItem]
    public let ollamaPresets: [ModelOptionItem]
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok, providers, error
        case ollamaPresets = "ollama_presets"
    }

    public init(
        ok: Bool = true,
        providers: [ProviderPresetItem] = ProviderCatalog.defaultProviders,
        ollamaPresets: [ModelOptionItem] = ProviderCatalog.defaultOllamaModels,
        error: String? = nil
    ) {
        self.ok = ok
        self.providers = providers
        self.ollamaPresets = ollamaPresets
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.providers = try c.decodeIfPresent([ProviderPresetItem].self, forKey: .providers) ?? ProviderCatalog.defaultProviders
        self.ollamaPresets = try c.decodeIfPresent([ModelOptionItem].self, forKey: .ollamaPresets) ?? ProviderCatalog.defaultOllamaModels
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

public struct FetchProviderModelsResponse: Codable {
    public let ok: Bool
    public let provider: String
    public let fetchedLive: Bool
    public let latencyMs: Int
    public let models: [ModelOptionItem]
    public let liveCount: Int
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok, provider, models, message, error
        case fetchedLive = "fetched_live"
        case latencyMs = "latency_ms"
        case liveCount = "live_count"
    }

    public init(
        ok: Bool = true,
        provider: String = "deepseek",
        fetchedLive: Bool = false,
        latencyMs: Int = 0,
        models: [ModelOptionItem] = [],
        liveCount: Int = 0,
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.provider = provider
        self.fetchedLive = fetchedLive
        self.latencyMs = latencyMs
        self.models = models
        self.liveCount = liveCount
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.provider = try c.decodeIfPresent(String.self, forKey: .provider) ?? "deepseek"
        self.fetchedLive = try c.decodeIfPresent(Bool.self, forKey: .fetchedLive) ?? false
        self.latencyMs = try c.decodeIfPresent(Int.self, forKey: .latencyMs) ?? 0
        self.models = try c.decodeIfPresent([ModelOptionItem].self, forKey: .models) ?? []
        self.liveCount = try c.decodeIfPresent(Int.self, forKey: .liveCount) ?? 0
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

public enum ProviderCatalog {
    public static let defaultOllamaModels: [ModelOptionItem] = [
        ModelOptionItem(id: "qwen3:8b", label: "Qwen3 8B（推荐本机中文主力）", tag: "本地"),
        ModelOptionItem(id: "qwen3:4b", label: "Qwen3 4B（轻快低内存）", tag: "本地"),
        ModelOptionItem(id: "qwen3:14b", label: "Qwen3 14B（强理解 · 16GB 可跑）", tag: "本地"),
        ModelOptionItem(id: "qwen2.5:7b", label: "Qwen2.5 7B（稳定轻量）", tag: "本地"),
        ModelOptionItem(id: "deepseek-r1:8b", label: "DeepSeek-R1 8B（本地推理）", tag: "推理")
    ]

    public static let defaultProviders: [ProviderPresetItem] = [
        ProviderPresetItem(
            id: "deepseek",
            label: "DeepSeek（V4.1-Flash / V4-Pro）",
            defaultModel: "deepseek-flash@low",
            defaultBaseUrl: "https://api.deepseek.com/v1",
            allowedHosts: ["api.deepseek.com"],
            pricePer1kTokensCny: 0.002,
            apiStyle: "openai",
            presetModels: [
                ModelOptionItem(id: "deepseek-flash", label: "DeepSeek-V4.1-Flash（1214 · 高速多模态）", tag: "主力", efforts: ["none", "low", "high", "max"], defaultEffort: "low"),
                ModelOptionItem(id: "deepseek-v4-pro", label: "DeepSeek-V4-Pro（旗舰深度推理）", tag: "旗舰", efforts: ["none", "low", "high", "max"], defaultEffort: "low")
            ]
        ),
        ProviderPresetItem(
            id: "openai",
            label: "OpenAI（GPT-6 系列）",
            defaultModel: "gpt-6.2-sol@medium",
            defaultBaseUrl: "https://api.openai.com/v1",
            allowedHosts: ["api.openai.com"],
            pricePer1kTokensCny: 0.005,
            apiStyle: "openai",
            presetModels: [
                ModelOptionItem(id: "gpt-6.3-astra", label: "GPT-6.3 Astra（旗舰综合与复杂推理）", tag: "旗舰", efforts: ["low", "medium", "high", "xhigh", "max"], defaultEffort: "medium"),
                ModelOptionItem(id: "gpt-6.2-astra", label: "GPT-6.2 Astra（高阶工程推理）", tag: "旗舰", efforts: ["low", "medium", "high", "xhigh", "max"], defaultEffort: "medium"),
                ModelOptionItem(id: "gpt-6.2-sol", label: "GPT-6.2 Sol（主力日常均衡）", tag: "主力", efforts: ["low", "medium", "high", "xhigh", "max"], defaultEffort: "medium"),
                ModelOptionItem(id: "gpt-6.1-terra", label: "GPT-6.1 Terra（长文写作与视觉理解）", tag: "主力", efforts: ["low", "medium", "high", "xhigh"], defaultEffort: "medium"),
                ModelOptionItem(id: "gpt-6.1-sol", label: "GPT-6.1 Sol（稳定兼容）", tag: "主力", efforts: ["low", "medium", "high", "xhigh"], defaultEffort: "medium"),
                ModelOptionItem(id: "gpt-6-luna", label: "GPT-6 Luna（高速极省）", tag: "轻量", efforts: ["none", "low", "medium", "high"], defaultEffort: "medium")
            ]
        ),
        ProviderPresetItem(
            id: "gemini",
            label: "Google Gemini（Gemini 4 系列）",
            defaultModel: "gemini-4-neon@high",
            defaultBaseUrl: "https://generativelanguage.googleapis.com/v1beta/openai",
            allowedHosts: ["generativelanguage.googleapis.com"],
            pricePer1kTokensCny: 0.003,
            apiStyle: "openai",
            presetModels: [
                ModelOptionItem(id: "gemini-4-carbon", label: "Gemini 4 Carbon（旗舰最强推理）", tag: "旗舰", efforts: ["low", "medium", "high", "xhigh"], defaultEffort: "high"),
                ModelOptionItem(id: "gemini-4-neon", label: "Gemini 4 Neon（主力均衡强模型）", tag: "主力", efforts: ["low", "medium", "high", "xhigh"], defaultEffort: "high"),
                ModelOptionItem(id: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen（高速主力）", tag: "主力", efforts: ["low", "medium", "high", "xhigh"], defaultEffort: "high"),
                ModelOptionItem(id: "gemini-4-argon", label: "Gemini 4 Argon（极速轻量）", tag: "轻量", efforts: ["minimal", "low", "medium", "high"], defaultEffort: "medium"),
                ModelOptionItem(id: "gemini-3.8-flash", label: "Gemini 3.8 Flash（高性价比稳定）", tag: "轻量", efforts: ["minimal", "low", "medium", "high"], defaultEffort: "medium")
            ]
        ),
        ProviderPresetItem(
            id: "claude",
            label: "Anthropic Claude（Claude 5 系列）",
            defaultModel: "claude-sonnet-5-6@medium",
            defaultBaseUrl: "https://api.anthropic.com/v1",
            allowedHosts: ["api.anthropic.com"],
            pricePer1kTokensCny: 0.008,
            apiStyle: "anthropic",
            presetModels: [
                ModelOptionItem(id: "claude-fable-5-2", label: "Claude Fable 5.2（顶级长程推理）", tag: "旗舰", efforts: ["low", "medium", "high", "xhigh", "max"], defaultEffort: "high"),
                ModelOptionItem(id: "claude-opus-5-6", label: "Claude Opus 5.6（旗舰复盘与知识工程）", tag: "旗舰", efforts: ["low", "medium", "high", "xhigh", "max"], defaultEffort: "medium"),
                ModelOptionItem(id: "claude-sonnet-5-6", label: "Claude Sonnet 5.6（主力速度与智能均衡）", tag: "主力", efforts: ["low", "medium", "high", "xhigh", "max"], defaultEffort: "medium"),
                ModelOptionItem(id: "claude-haiku-5-5", label: "Claude Haiku 5.5（极速轻量）", tag: "轻量", efforts: ["low", "medium", "high", "xhigh", "max"], defaultEffort: "medium")
            ]
        ),
        ProviderPresetItem(
            id: "qwen",
            label: "通义千问（Qwen 4 / 3.8 · DashScope）",
            defaultModel: "qwen3.7-plus@medium",
            defaultBaseUrl: "https://dashscope.aliyuncs.com/compatible-mode/v1",
            allowedHosts: ["dashscope.aliyuncs.com"],
            pricePer1kTokensCny: 0.003,
            apiStyle: "openai",
            presetModels: [
                ModelOptionItem(id: "qwen4-max", label: "Qwen4 Max（旗舰多模态中文复盘）", tag: "旗舰", efforts: ["none", "low", "medium", "high"], defaultEffort: "medium"),
                ModelOptionItem(id: "qwen3.8-max", label: "Qwen3.8 Max（1M 上下文强推理）", tag: "旗舰", efforts: ["none", "low", "medium", "high"], defaultEffort: "medium"),
                ModelOptionItem(id: "qwen3.7-plus", label: "Qwen3.7 Plus（主力高性价比）", tag: "主力", efforts: ["none", "low", "medium", "high"], defaultEffort: "medium"),
                ModelOptionItem(id: "qwen3.8-flash", label: "Qwen3.8 Flash（极速低价）", tag: "轻量", efforts: ["none", "low", "medium", "high"], defaultEffort: "low")
            ]
        ),
        ProviderPresetItem(
            id: "openrouter",
            label: "OpenRouter（多模型聚合）",
            defaultModel: "deepseek/deepseek-v4.1-flash@low",
            defaultBaseUrl: "https://openrouter.ai/api/v1",
            allowedHosts: ["openrouter.ai"],
            pricePer1kTokensCny: 0.005,
            apiStyle: "openai",
            presetModels: [
                ModelOptionItem(id: "deepseek/deepseek-v4.1-flash", label: "DeepSeek V4.1 Flash via OpenRouter", tag: "主力", efforts: ["none", "low", "high", "max"], defaultEffort: "low"),
                ModelOptionItem(id: "deepseek/deepseek-v4-pro", label: "DeepSeek V4 Pro via OpenRouter", tag: "旗舰", efforts: ["none", "low", "high", "max"], defaultEffort: "low"),
                ModelOptionItem(id: "openai/gpt-6.3-astra", label: "GPT-6.3 Astra via OpenRouter", tag: "旗舰", efforts: ["low", "medium", "high", "xhigh", "max"], defaultEffort: "medium"),
                ModelOptionItem(id: "anthropic/claude-opus-5-6", label: "Claude Opus 5.6 via OpenRouter", tag: "旗舰", efforts: ["low", "medium", "high", "xhigh", "max"], defaultEffort: "medium"),
                ModelOptionItem(id: "google/gemini-4-neon", label: "Gemini 4 Neon via OpenRouter", tag: "主力", efforts: ["low", "medium", "high", "xhigh"], defaultEffort: "high")
            ]
        ),
        ProviderPresetItem(
            id: "siliconflow",
            label: "SiliconFlow（硅基流动）",
            defaultModel: "deepseek-ai/DeepSeek-V4.1-Flash@low",
            defaultBaseUrl: "https://api.siliconflow.cn/v1",
            allowedHosts: ["api.siliconflow.cn"],
            pricePer1kTokensCny: 0.002,
            apiStyle: "openai",
            presetModels: [
                ModelOptionItem(id: "deepseek-ai/DeepSeek-V4.1-Flash", label: "DeepSeek-V4.1-Flash（主力低价）", tag: "主力", efforts: ["none", "low", "high", "max"], defaultEffort: "low"),
                ModelOptionItem(id: "deepseek-ai/DeepSeek-V4-Pro", label: "DeepSeek-V4-Pro（旗舰推理）", tag: "旗舰", efforts: ["none", "low", "high", "max"], defaultEffort: "low"),
                ModelOptionItem(id: "Qwen/Qwen4-Max", label: "Qwen4-Max（中文旗舰）", tag: "旗舰", efforts: ["none", "low", "medium", "high"], defaultEffort: "medium"),
                ModelOptionItem(id: "zai-org/GLM-5.3-Flash", label: "GLM-5.3-Flash（极速低价）", tag: "轻量", efforts: ["none", "low", "medium", "high"], defaultEffort: "low")
            ]
        ),
        ProviderPresetItem(
            id: "zhipu",
            label: "智谱 GLM（GLM-5 系列 · BigModel）",
            defaultModel: "glm-5.3-flash@low",
            defaultBaseUrl: "https://open.bigmodel.cn/api/paas/v4",
            allowedHosts: ["open.bigmodel.cn"],
            pricePer1kTokensCny: 0.002,
            apiStyle: "openai",
            presetModels: [
                ModelOptionItem(id: "glm-5.4", label: "GLM-5.4（旗舰工程与深度推理）", tag: "旗舰", efforts: ["none", "low", "medium", "high"], defaultEffort: "medium"),
                ModelOptionItem(id: "glm-5.3", label: "GLM-5.3（主力长程工作流）", tag: "主力", efforts: ["none", "low", "medium", "high"], defaultEffort: "medium"),
                ModelOptionItem(id: "glm-5.3-flash", label: "GLM-5.3 Flash（1M 上下文极速低价）", tag: "轻量", efforts: ["none", "low", "medium", "high"], defaultEffort: "low"),
                ModelOptionItem(id: "glm-4.7-flash", label: "GLM-4.7 Flash（免费轻量档）", tag: "轻量", efforts: ["none", "low", "medium"], defaultEffort: "low")
            ]
        ),
        ProviderPresetItem(
            id: "moonshot",
            label: "Kimi（K3 系列 · Moonshot）",
            defaultModel: "kimi-k3.1-pro@medium",
            defaultBaseUrl: "https://api.moonshot.cn/v1",
            allowedHosts: ["api.moonshot.cn"],
            pricePer1kTokensCny: 0.004,
            apiStyle: "openai",
            presetModels: [
                ModelOptionItem(id: "kimi-k3.1-pro", label: "Kimi K3.1 Pro（1M 旗舰深度复盘）", tag: "旗舰", efforts: ["low", "medium", "high"], defaultEffort: "medium"),
                ModelOptionItem(id: "kimi-k3.1-pro-highspeed", label: "Kimi K3.1 Pro Highspeed（高速旗舰）", tag: "主力", efforts: ["low", "medium", "high"], defaultEffort: "medium"),
                ModelOptionItem(id: "kimi-k3.2-flash", label: "Kimi K3.2 Flash（高吞吐轻量）", tag: "轻量", efforts: ["none", "low", "medium"], defaultEffort: "low"),
                ModelOptionItem(id: "kimi-k3", label: "Kimi K3（通用多模态）", tag: "主力", efforts: ["low", "medium", "high"], defaultEffort: "medium")
            ]
        ),
        ProviderPresetItem(
            id: "custom",
            label: "自定义 OpenAI 兼容 API",
            defaultModel: "custom-model",
            defaultBaseUrl: "http://127.0.0.1:8000/v1",
            allowedHosts: [],
            pricePer1kTokensCny: 0.004,
            apiStyle: "openai",
            presetModels: [
                ModelOptionItem(id: "custom-model", label: "自定义模型（可手动输入任意 Model ID）", tag: "自定义")
            ]
        )
    ]

    public static func preset(for id: String) -> ProviderPresetItem {
        let low = id.lowercased()
        return defaultProviders.first(where: { $0.id == low }) ?? defaultProviders[0]
    }
}

public struct ReviewEvidenceItem: Codable, Equatable {
    public let evidenceId: String
    public let refCode: String
    public let uid: String
    public let kind: String
    public let project: String
    public let source: String
    public let title: String
    public let snippet: String
    public let fullText: String
    public let timestamp: String
    public let displayTime: String
    public let sourceFile: String?
    public let versionId: String?
    public let versionCount: Int
    public let verified: Bool
    public let selectedDefault: Bool

    enum CodingKeys: String, CodingKey {
        case evidenceId = "evidence_id"
        case refCode = "ref_code"
        case uid, kind, project, source, title, snippet
        case fullText = "full_text"
        case timestamp
        case displayTime = "display_time"
        case sourceFile = "source_file"
        case versionId = "version_id"
        case versionCount = "version_count"
        case verified
        case selectedDefault = "selected_default"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.evidenceId = try c.decodeIfPresent(String.self, forKey: .evidenceId) ?? ""
        self.refCode = try c.decodeIfPresent(String.self, forKey: .refCode) ?? "E1"
        self.uid = try c.decodeIfPresent(String.self, forKey: .uid) ?? ""
        self.kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "event"
        self.project = try c.decodeIfPresent(String.self, forKey: .project) ?? "未分类"
        self.source = try c.decodeIfPresent(String.self, forKey: .source) ?? "local"
        self.title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        self.snippet = try c.decodeIfPresent(String.self, forKey: .snippet) ?? ""
        self.fullText = try c.decodeIfPresent(String.self, forKey: .fullText) ?? self.snippet
        self.timestamp = try c.decodeIfPresent(String.self, forKey: .timestamp) ?? ""
        self.displayTime = try c.decodeIfPresent(String.self, forKey: .displayTime) ?? self.timestamp
        self.sourceFile = try c.decodeIfPresent(String.self, forKey: .sourceFile)
        self.versionId = try c.decodeIfPresent(String.self, forKey: .versionId)
        self.versionCount = try c.decodeIfPresent(Int.self, forKey: .versionCount) ?? 0
        self.verified = try c.decodeIfPresent(Bool.self, forKey: .verified) ?? false
        self.selectedDefault = try c.decodeIfPresent(Bool.self, forKey: .selectedDefault) ?? true
    }
}

public struct ReviewProjectGroup: Codable, Equatable {
    public let project: String
    public let eventCount: Int
    public let versionCount: Int
    public let sources: [String]
    public let latestTime: String

    enum CodingKeys: String, CodingKey {
        case project, sources
        case eventCount = "event_count"
        case versionCount = "version_count"
        case latestTime = "latest_time"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.project = try c.decodeIfPresent(String.self, forKey: .project) ?? "未分类"
        self.eventCount = try c.decodeIfPresent(Int.self, forKey: .eventCount) ?? 0
        self.versionCount = try c.decodeIfPresent(Int.self, forKey: .versionCount) ?? 0
        self.sources = try c.decodeIfPresent([String].self, forKey: .sources) ?? []
        self.latestTime = try c.decodeIfPresent(String.self, forKey: .latestTime) ?? ""
    }
}

public struct ReviewGatherResponse: Codable {
    public let ok: Bool
    public let query: String
    public let days: Int
    public let project: String?
    public let availableProjects: [String]
    public let items: [ReviewEvidenceItem]
    public let projectGroups: [ReviewProjectGroup]
    public let totalEvents: Int
    public let totalVersions: Int
    public let verifiedCount: Int
    public let localSummary: String
    public let estimatedTokens: Int
    public let estimatedCostCny: Double
    public let message: String
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok, query, days, project, items, message, error
        case availableProjects = "available_projects"
        case projectGroups = "project_groups"
        case totalEvents = "total_events"
        case totalVersions = "total_versions"
        case verifiedCount = "verified_count"
        case localSummary = "local_summary"
        case estimatedTokens = "estimated_tokens"
        case estimatedCostCny = "estimated_cost_cny"
    }

    public init(
        ok: Bool = false,
        query: String = "",
        days: Int = 30,
        project: String? = nil,
        availableProjects: [String] = [],
        items: [ReviewEvidenceItem] = [],
        projectGroups: [ReviewProjectGroup] = [],
        totalEvents: Int = 0,
        totalVersions: Int = 0,
        verifiedCount: Int = 0,
        localSummary: String = "",
        estimatedTokens: Int = 0,
        estimatedCostCny: Double = 0.0,
        message: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.query = query
        self.days = days
        self.project = project
        self.availableProjects = availableProjects
        self.items = items
        self.projectGroups = projectGroups
        self.totalEvents = totalEvents
        self.totalVersions = totalVersions
        self.verifiedCount = verifiedCount
        self.localSummary = localSummary
        self.estimatedTokens = estimatedTokens
        self.estimatedCostCny = estimatedCostCny
        self.message = message
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.query = try c.decodeIfPresent(String.self, forKey: .query) ?? ""
        self.days = try c.decodeIfPresent(Int.self, forKey: .days) ?? 30
        self.project = try c.decodeIfPresent(String.self, forKey: .project)
        self.availableProjects = try c.decodeIfPresent([String].self, forKey: .availableProjects) ?? []
        self.items = try c.decodeIfPresent([ReviewEvidenceItem].self, forKey: .items) ?? []
        self.projectGroups = try c.decodeIfPresent([ReviewProjectGroup].self, forKey: .projectGroups) ?? []
        self.totalEvents = try c.decodeIfPresent(Int.self, forKey: .totalEvents) ?? 0
        self.totalVersions = try c.decodeIfPresent(Int.self, forKey: .totalVersions) ?? 0
        self.verifiedCount = try c.decodeIfPresent(Int.self, forKey: .verifiedCount) ?? 0
        self.localSummary = try c.decodeIfPresent(String.self, forKey: .localSummary) ?? ""
        self.estimatedTokens = try c.decodeIfPresent(Int.self, forKey: .estimatedTokens) ?? 0
        self.estimatedCostCny = try c.decodeIfPresent(Double.self, forKey: .estimatedCostCny) ?? 0.0
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

public struct ReviewStreamEvent: Codable {
    public let phase: String
    public let delta: String
    public let thinkingChars: Int
    public let contentChars: Int
    public let elapsedSec: Double

    enum CodingKeys: String, CodingKey {
        case phase, delta
        case thinkingChars = "thinking_chars"
        case contentChars = "content_chars"
        case elapsedSec = "elapsed_sec"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.phase = try c.decodeIfPresent(String.self, forKey: .phase) ?? ""
        self.delta = try c.decodeIfPresent(String.self, forKey: .delta) ?? ""
        self.thinkingChars = try c.decodeIfPresent(Int.self, forKey: .thinkingChars) ?? 0
        self.contentChars = try c.decodeIfPresent(Int.self, forKey: .contentChars) ?? 0
        self.elapsedSec = try c.decodeIfPresent(Double.self, forKey: .elapsedSec) ?? 0.0
    }
}

public struct ReviewSynthesizeResponse: Codable {
    public let ok: Bool
    public let fallbackToLocal: Bool
    public let engineUsed: String
    public let providerUsed: String
    public let modelUsed: String
    public let tokens: Int
    public let costCny: Double
    public let evidenceCount: Int
    public let answerMarkdown: String
    public let thinkingText: String
    public let elapsedSec: Double
    public let message: String
    public let usage: ModelUsageStats
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case ok, tokens, message, usage, error
        case fallbackToLocal = "fallback_to_local"
        case engineUsed = "engine_used"
        case providerUsed = "provider_used"
        case modelUsed = "model_used"
        case costCny = "cost_cny"
        case evidenceCount = "evidence_count"
        case answerMarkdown = "answer_markdown"
        case thinkingText = "thinking_text"
        case elapsedSec = "elapsed_sec"
    }

    public init(
        ok: Bool = false,
        fallbackToLocal: Bool = true,
        engineUsed: String = "local_only",
        providerUsed: String = "local",
        modelUsed: String = "",
        tokens: Int = 0,
        costCny: Double = 0.0,
        evidenceCount: Int = 0,
        answerMarkdown: String = "",
        thinkingText: String = "",
        elapsedSec: Double = 0.0,
        message: String = "",
        usage: ModelUsageStats = ModelUsageStats(),
        error: String? = nil
    ) {
        self.ok = ok
        self.fallbackToLocal = fallbackToLocal
        self.engineUsed = engineUsed
        self.providerUsed = providerUsed
        self.modelUsed = modelUsed
        self.tokens = tokens
        self.costCny = costCny
        self.evidenceCount = evidenceCount
        self.answerMarkdown = answerMarkdown
        self.thinkingText = thinkingText
        self.elapsedSec = elapsedSec
        self.message = message
        self.usage = usage
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        self.fallbackToLocal = try c.decodeIfPresent(Bool.self, forKey: .fallbackToLocal) ?? false
        self.engineUsed = try c.decodeIfPresent(String.self, forKey: .engineUsed) ?? "local_only"
        self.providerUsed = try c.decodeIfPresent(String.self, forKey: .providerUsed) ?? "local"
        self.modelUsed = try c.decodeIfPresent(String.self, forKey: .modelUsed) ?? ""
        self.tokens = try c.decodeIfPresent(Int.self, forKey: .tokens) ?? 0
        self.costCny = try c.decodeIfPresent(Double.self, forKey: .costCny) ?? 0.0
        self.evidenceCount = try c.decodeIfPresent(Int.self, forKey: .evidenceCount) ?? 0
        self.answerMarkdown = try c.decodeIfPresent(String.self, forKey: .answerMarkdown) ?? ""
        self.thinkingText = try c.decodeIfPresent(String.self, forKey: .thinkingText) ?? ""
        self.elapsedSec = try c.decodeIfPresent(Double.self, forKey: .elapsedSec) ?? 0.0
        self.message = try c.decodeIfPresent(String.self, forKey: .message) ?? ""
        self.usage = try c.decodeIfPresent(ModelUsageStats.self, forKey: .usage) ?? ModelUsageStats()
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}
