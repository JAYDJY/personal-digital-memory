import Foundation

/// 跨组 JSON 协议桥接客户端（严格调用本地 python3 bridge.py，无任何前端模拟回退）：
/// - M1 兼容：python3 bridge.py --db <本地库路径> --query <中文> [--id 来源:id]
/// - M2 动作：python3 bridge.py --db <本地库路径> --action <search|import_sources|list_config|save_config|clear_records|timeline> ...
public final class PythonBridgeBackend: MemoryBackend, @unchecked Sendable {
    private let searchLock = NSLock()
    private var runningSearch: Process?
    private var cancelled = false

    func cancelSearch() {
        searchLock.lock()
        defer { searchLock.unlock() }
        cancelled = true
        if let process = runningSearch, process.isRunning { process.terminate() }
    }

    public let config: BridgeConfig
    public let timeoutSeconds: TimeInterval

    public init(config: BridgeConfig, timeoutSeconds: TimeInterval = 35.0) {
        self.config = config
        self.timeoutSeconds = timeoutSeconds
    }

    /// 首次启动时触发一次幂等初始化，确保应用可写数据目录中存在本地库（绝不覆盖已有原文文件）
    @discardableResult
    public func ensureInitialized() -> BridgeResponse {
        query(text: "", selectedId: nil)
    }

    /// 校验当前配置的数据库是否可安全执行「重建虚构演示库」：
    /// 1) 必须为默认应用数据目录下的 demo.db（严禁删除任意自定义路径数据库）
    /// 2) 若库已存在，不得包含非演示来源记录或已追踪的文件版本记录（严防误删用户真实数据）
    public func canSafelyRebuildDemoDatabase() -> (allowed: Bool, reason: String) {
        let fm = FileManager.default
        let currentPath = URL(fileURLWithPath: (config.databasePath as NSString).expandingTildeInPath).standardizedFileURL.path
        let defaultPath = URL(fileURLWithPath: (BridgeConfig.defaultDatabasePath() as NSString).expandingTildeInPath).standardizedFileURL.path
        let fileName = URL(fileURLWithPath: currentPath).lastPathComponent

        if fileName != "demo.db" || currentPath != defaultPath {
            return (
                false,
                "当前数据库为自定义路径（\(currentPath)），并非默认演示库 demo.db。为防止误删导入索引、版本记录与设置，已禁止执行「重建虚构演示库」。"
            )
        }

        if fm.fileExists(atPath: currentPath) {
            let checkCode = """
            import sqlite3, sys
            db = sys.argv[1]
            conn = sqlite3.connect(db)
            cur = conn.cursor()
            tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            real_events = 0
            if "events" in tables:
                cols = {r[1] for r in cur.execute("PRAGMA table_info(events)").fetchall()}
                if "source" in cols:
                    real_events = cur.execute(
                        "SELECT COUNT(*) FROM events WHERE LOWER(COALESCE(source,'')) NOT IN ('codex_demo','antigravity_demo','demo','codex','antigravity') OR COALESCE(source_file,'') NOT LIKE '%demo_events.jsonl'"
                    ).fetchone()[0]
            real_versions = 0
            if "file_versions" in tables:
                real_versions = cur.execute("SELECT COUNT(*) FROM file_versions").fetchone()[0]
            conn.close()
            if real_events > 0 or real_versions > 0:
                print(f"BLOCKED:{real_events}:{real_versions}")
            else:
                print("SAFE")
            """
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: config.pythonPath)
            proc.arguments = ["-B", "-c", checkCode, currentPath]
            let outPipe = Pipe()
            proc.standardOutput = outPipe
            proc.standardError = Pipe()
            if (try? proc.run()) != nil {
                proc.waitUntilExit()
                let data = outPipe.fileHandleForReading.readDataToEndOfFile()
                let output = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                if output.hasPrefix("BLOCKED:") {
                    return (
                        false,
                        "检测到当前库已包含真实导入记录或文件历史版本数据（\(currentPath)）。为防止数据丢失，已禁止执行「重建虚构演示库」。"
                    )
                }
            }
        }

        return (true, "OK")
    }

    /// 仅在安全校验通过且用户主动确认「重建虚构演示库」时调用：删除默认 demo.db 与演示 JSONL 后重新初始化
    @discardableResult
    public func rebuildDemoDatabase() -> BridgeResponse {
        let check = canSafelyRebuildDemoDatabase()
        guard check.allowed else {
            return errorResponse(check.reason)
        }
        let fm = FileManager.default
        let dbPath = (config.databasePath as NSString).expandingTildeInPath
        let dbURL = URL(fileURLWithPath: dbPath)
        let jsonlURL = config.evidenceFileURL

        try? fm.removeItem(at: dbURL)
        try? fm.removeItem(at: URL(fileURLWithPath: dbPath + "-wal"))
        try? fm.removeItem(at: URL(fileURLWithPath: dbPath + "-shm"))
        try? fm.removeItem(at: jsonlURL)

        return ensureInitialized()
    }

    // MARK: - M1 兼容查询

    public func query(text: String, selectedId: String?) -> BridgeResponse {
        var extraArgs = ["--query", text]
        if let selectedId, !selectedId.isEmpty {
            extraArgs.append(contentsOf: ["--id", selectedId])
        }
        switch runBridgeProcess(extraArgs: extraArgs) {
        case .success(let stdout, let stderr):
            return Self.parseBridgeOutput(stdout, stderrFallback: stderr)
        case .failure(let message):
            return errorResponse(message)
        }
    }

    // MARK: - M2 统一 JSON 协议

    public func search(query: String, selectedId: String?, project: String? = nil, forceAI: Bool = false, progress: ((String) -> Void)? = nil) -> BridgeResponse {
        var extraArgs = ["--action", "search", "--query", query]
        if let selectedId, !selectedId.isEmpty {
            extraArgs.append(contentsOf: ["--id", selectedId])
        }
        if let project, !project.isEmpty, project != "全部项目" {
            extraArgs.append(contentsOf: ["--project", project])
        }
        if forceAI {
            extraArgs.append(contentsOf: ["--payload", "{\"force_ai\":true}"])
        }
        switch runBridgeProcess(extraArgs: extraArgs, onStderrLine: progress) {
        case .success(let stdout, let stderr):
            return Self.parseBridgeOutput(stdout, stderrFallback: stderr)
        case .failure(let message):
            return errorResponse(message)
        }
    }

    public func listConfig() -> ConfigResponse {
        switch runBridgeProcess(extraArgs: ["--action", "list_config"]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ConfigResponse.self, from: stdout)
            } catch {
                return ConfigResponse(ok: false, error: "解析 list_config JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return ConfigResponse(ok: false, error: message)
        }
    }

    public func saveConfig(_ settings: ImportSettingsConfig) -> ConfigResponse {
        let payloadString: String
        do {
            let data = try JSONEncoder().encode(settings)
            payloadString = String(data: data, encoding: .utf8) ?? "{}"
        } catch {
            return ConfigResponse(ok: false, error: "序列化配置失败：\(error.localizedDescription)")
        }

        switch runBridgeProcess(extraArgs: ["--action", "save_config", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ConfigResponse.self, from: stdout)
            } catch {
                return ConfigResponse(ok: false, error: "解析 save_config JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return ConfigResponse(ok: false, error: message)
        }
    }

    public func previewImport() -> (ok:Bool, message:String) {
        switch runBridgeProcess(extraArgs: ["--action","preview_import"],timeoutOverride: 120) {
        case .success(let data,_):
            let obj = parseJSONObject(from: data)
            return (obj?["ok"] as? Bool ?? false, obj?["message"] as? String ?? "无法生成预览")
        case .failure(let message): return (false,message)
        }
    }

    public func countRecords(source:String) -> Int {
        if case .success(let data,_) = runBridgeProcess(extraArgs: ["--action","count_records","--payload",serializeDict(["source":source])]) {
            return parseJSONObject(from:data)?["count"] as? Int ?? -1
        }
        return -1
    }

    public func importSources() -> ImportResultResponse {
        switch runBridgeProcess(extraArgs: ["--action", "import_sources"]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ImportResultResponse.self, from: stdout)
            } catch {
                return ImportResultResponse(ok: false, message: "解析 import_sources JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return ImportResultResponse(ok: false, message: message, error: message)
        }
    }

    public func clearRecords(source: String) -> ClearRecordsResponse {
        let payloadDict = ["source": source]
        let payloadString: String
        if let data = try? JSONSerialization.data(withJSONObject: payloadDict),
           let str = String(data: data, encoding: .utf8) {
            payloadString = str
        } else {
            payloadString = "{\"source\":\"all\"}"
        }

        switch runBridgeProcess(extraArgs: ["--action", "clear_records", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ClearRecordsResponse.self, from: stdout)
            } catch {
                return ClearRecordsResponse(ok: false, message: "解析 clear_records JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return ClearRecordsResponse(ok: false, message: message, error: message)
        }
    }

    public func timeline(project: String? = nil, source: String? = nil, order: String = "desc", limit: Int = 100) -> TimelineResponse {
        var extraArgs = ["--action", "timeline", "--order", order, "--limit", String(limit)]
        if let project, !project.isEmpty, project != "全部项目" {
            extraArgs.append(contentsOf: ["--project", project])
        }
        if let source, !source.isEmpty, source != "全部来源" {
            extraArgs.append(contentsOf: ["--source", source])
        }

        switch runBridgeProcess(extraArgs: extraArgs) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(TimelineResponse.self, from: stdout)
            } catch {
                return TimelineResponse(ok: false, error: "解析 timeline JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return TimelineResponse(ok: false, error: message)
        }
    }

    // MARK: - M3 模型与预算管理 & MCP 只读共享协议

    public func getModelConfig() -> ModelConfigResponse {
        switch runBridgeProcess(extraArgs: ["--action", "get_model_config"]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ModelConfigResponse.self, from: stdout)
            } catch {
                return ModelConfigResponse(ok: false, error: "解析 get_model_config JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return ModelConfigResponse(ok: false, error: message)
        }
    }

    public func saveModelConfig(_ cfg: ModelBudgetConfig) -> ModelConfigResponse {
        let payloadString: String
        do {
            let data = try JSONEncoder().encode(cfg)
            payloadString = String(data: data, encoding: .utf8) ?? "{}"
        } catch {
            return ModelConfigResponse(ok: false, error: "序列化模型配置失败：\(error.localizedDescription)")
        }
        switch runBridgeProcess(extraArgs: ["--action", "save_model_config", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ModelConfigResponse.self, from: stdout)
            } catch {
                return ModelConfigResponse(ok: false, error: "解析 save_model_config JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return ModelConfigResponse(ok: false, error: message)
        }
    }

    public func testOllama(baseUrl: String, timeoutSec: Double = 2.0) -> OllamaTestResponse {
        let payloadObj: [String: Any] = ["base_url": baseUrl, "timeout_sec": timeoutSec]
        let payloadString = serializeDict(payloadObj)
        switch runBridgeProcess(extraArgs: ["--action", "test_ollama", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(OllamaTestResponse.self, from: stdout)
            } catch {
                return OllamaTestResponse(ok: false, message: "解析 test_ollama JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return OllamaTestResponse(ok: false, message: message, error: message)
        }
    }

    public func checkBudget(
        estimatedTokens: Int = 800,
        overrideCostCny: Double? = nil,
        recordOnAllow: Bool = false
    ) -> BudgetCheckResponse {
        var payloadObj: [String: Any] = [
            "estimated_tokens": estimatedTokens,
            "record_on_allow": recordOnAllow
        ]
        if let overrideCostCny {
            payloadObj["override_cost_cny"] = overrideCostCny
        }
        let payloadString = serializeDict(payloadObj)
        switch runBridgeProcess(extraArgs: ["--action", "check_budget", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(BudgetCheckResponse.self, from: stdout)
            } catch {
                return BudgetCheckResponse(ok: false, message: "解析 check_budget JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return BudgetCheckResponse(ok: false, message: message, error: message)
        }
    }

    public func resetUsage() -> ModelConfigResponse {
        switch runBridgeProcess(extraArgs: ["--action", "reset_usage"]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ModelConfigResponse.self, from: stdout)
            } catch {
                return ModelConfigResponse(ok: false, error: "解析 reset_usage JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return ModelConfigResponse(ok: false, error: message)
        }
    }

    public func getMCPConfig() -> MCPConfigResponse {
        switch runBridgeProcess(extraArgs: ["--action", "get_mcp_config"]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(MCPConfigResponse.self, from: stdout)
            } catch {
                return MCPConfigResponse(ok: false, error: "解析 get_mcp_config JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return MCPConfigResponse(ok: false, error: message)
        }
    }

    public func saveMCPConfig(_ cfg: MCPConfig) -> MCPConfigResponse {
        let payloadString: String
        do {
            let data = try JSONEncoder().encode(cfg)
            payloadString = String(data: data, encoding: .utf8) ?? "{}"
        } catch {
            return MCPConfigResponse(ok: false, error: "序列化 MCP 配置失败：\(error.localizedDescription)")
        }
        switch runBridgeProcess(extraArgs: ["--action", "save_mcp_config", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(MCPConfigResponse.self, from: stdout)
            } catch {
                return MCPConfigResponse(ok: false, error: "解析 save_mcp_config JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return MCPConfigResponse(ok: false, error: message)
        }
    }

    // MARK: - M4 文件历史版本、对比与安全恢复协议

    public func getWatchConfig() -> WatchConfigResponse {
        switch runBridgeProcess(extraArgs: ["--action", "get_watch_config"]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(WatchConfigResponse.self, from: stdout)
            } catch {
                return WatchConfigResponse(ok: false, error: "解析 get_watch_config JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return WatchConfigResponse(ok: false, error: message)
        }
    }

    public func saveWatchConfig(_ cfg: WatchConfig) -> WatchConfigResponse {
        let payloadString: String
        do {
            let data = try JSONEncoder().encode(cfg)
            payloadString = String(data: data, encoding: .utf8) ?? "{}"
        } catch {
            return WatchConfigResponse(ok: false, error: "序列化监听配置失败：\(error.localizedDescription)")
        }
        switch runBridgeProcess(extraArgs: ["--action", "save_watch_config", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(WatchConfigResponse.self, from: stdout)
            } catch {
                return WatchConfigResponse(ok: false, error: "解析 save_watch_config JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return WatchConfigResponse(ok: false, error: message)
        }
    }

    public func scanFileVersions(
        triggerType: String = "manual_scan",
        targetPaths: [String]? = nil,
        maxCapturePerBatch: Int = 0
    ) -> ScanFileVersionsResponse {
        var payloadObj: [String: Any] = ["trigger_type": triggerType]
        if let paths = targetPaths, !paths.isEmpty {
            payloadObj["target_paths"] = paths
        }
        if maxCapturePerBatch > 0 {
            payloadObj["max_capture_per_batch"] = maxCapturePerBatch
        }
        let payloadString = serializeDict(payloadObj)
        switch runBridgeProcess(extraArgs: ["--action", "scan_file_versions", "--payload", payloadString], timeoutOverride: 60.0) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ScanFileVersionsResponse.self, from: stdout)
            } catch {
                return ScanFileVersionsResponse(ok: false, error: "解析 scan_file_versions JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return ScanFileVersionsResponse(ok: false, error: message)
        }
    }

    public func listVersionedFiles(
        project: String? = nil,
        limit: Int = 100,
        offset: Int = 0,
        activeOnly: Bool = false
    ) -> VersionedFilesResponse {
        var extraArgs = ["--action", "list_versioned_files"]
        if let project, !project.isEmpty, project != "全部项目" {
            extraArgs.append(contentsOf: ["--project", project])
        }
        let payloadString = serializeDict([
            "limit": max(1, limit),
            "offset": max(0, offset),
            "active_only": activeOnly
        ])
        extraArgs.append(contentsOf: ["--payload", payloadString])
        switch runBridgeProcess(extraArgs: extraArgs) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(VersionedFilesResponse.self, from: stdout)
            } catch {
                return VersionedFilesResponse(ok: false, error: "解析 list_versioned_files JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return VersionedFilesResponse(ok: false, error: message)
        }
    }

    public func pruneUntrackedVersions() -> PruneUntrackedResponse {
        switch runBridgeProcess(extraArgs: ["--action", "prune_untracked_versions"]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(PruneUntrackedResponse.self, from: stdout)
            } catch {
                return PruneUntrackedResponse(ok: false, error: "解析 prune_untracked_versions JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return PruneUntrackedResponse(ok: false, error: message)
        }
    }

    public func listFileVersions(filePath: String, limit: Int = 100, offset: Int = 0) -> FileVersionsResponse {
        let payloadString = serializeDict([
            "file_path": filePath,
            "limit": max(1, limit),
            "offset": max(0, offset)
        ])
        switch runBridgeProcess(extraArgs: ["--action", "list_file_versions", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(FileVersionsResponse.self, from: stdout)
            } catch {
                return FileVersionsResponse(ok: false, filePath: filePath, error: "解析 list_file_versions JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return FileVersionsResponse(ok: false, filePath: filePath, error: message)
        }
    }

    public func previewFileVersion(versionId: String, cached: FileVersionPreviewResponse? = nil,
                                   snapshot: String? = nil) -> FileVersionPreviewResponse {
        var request = ["version_id": versionId]
        if let cached, let snapshot, !snapshot.isEmpty {
            request["cached_sha256"] = cached.sha256
            request["cached_snapshot"] = snapshot
        }
        let payloadString = serializeDict(request)
        switch runBridgeProcess(extraArgs: ["--action", "preview_file_version", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                if let cached, let response = try? JSONSerialization.jsonObject(with: stdout) as? [String: Any],
                   response["cache_valid"] as? Bool == true { return cached }
                return try decodeJSON(FileVersionPreviewResponse.self, from: stdout)
            } catch {
                return FileVersionPreviewResponse(ok: false, versionId: versionId, error: "解析 preview_file_version JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return FileVersionPreviewResponse(ok: false, versionId: versionId, error: message)
        }
    }

    public func diffFileVersions(fromVersionId: String, toVersionId: String) -> FileVersionDiffResponse {
        let payloadString = serializeDict([
            "old_version_id": fromVersionId,
            "new_version_id": toVersionId,
            "from_version_id": fromVersionId,
            "to_version_id": toVersionId,
            "version_a": fromVersionId,
            "version_b": toVersionId
        ])
        switch runBridgeProcess(extraArgs: ["--action", "diff_file_versions", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(FileVersionDiffResponse.self, from: stdout)
            } catch {
                return FileVersionDiffResponse(
                    ok: false,
                    fromVersionId: fromVersionId,
                    toVersionId: toVersionId,
                    error: "解析 diff_file_versions JSON 失败：\(error.localizedDescription)"
                )
            }
        case .failure(let message):
            return FileVersionDiffResponse(
                ok: false,
                fromVersionId: fromVersionId,
                toVersionId: toVersionId,
                error: message
            )
        }
    }

    public func restoreFileVersion(
        versionId: String,
        mode: String = "copy",
        targetPath: String? = nil
    ) -> RestoreFileVersionResponse {
        var payloadObj: [String: Any] = [
            "version_id": versionId,
            "mode": mode
        ]
        if let targetPath, !targetPath.isEmpty {
            payloadObj["target_path"] = targetPath
        }
        let payloadString = serializeDict(payloadObj)
        switch runBridgeProcess(extraArgs: ["--action", "restore_file_version", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(RestoreFileVersionResponse.self, from: stdout)
            } catch {
                return RestoreFileVersionResponse(
                    ok: false,
                    versionId: versionId,
                    mode: mode,
                    error: "解析 restore_file_version JSON 失败：\(error.localizedDescription)"
                )
            }
        case .failure(let message):
            return RestoreFileVersionResponse(
                ok: false,
                versionId: versionId,
                mode: mode,
                error: message
            )
        }
    }

    // MARK: - M5 可选云归档、电源调度、冷热分层与按需取回协议（对应 M5-C 10 动作 + M5-B 2 动作）

    public func getCloudArchiveConfig() -> CloudArchiveConfigResponse {
        switch runBridgeProcess(extraArgs: ["--action", "get_cloud_archive_config"]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(CloudArchiveConfigResponse.self, from: stdout)
            } catch {
                return CloudArchiveConfigResponse(ok: false, error: "解析 get_cloud_archive_config JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return CloudArchiveConfigResponse(ok: false, error: message)
        }
    }

    private static let cloudSaveLock = NSLock()

    public func saveCloudArchiveConfig(_ cfg: CloudArchiveConfig, policyOnly: Bool = false, preservePolicy: Bool = false) -> CloudArchiveConfigResponse {
        // Settings and the archive panel own different fields. Serialize bridge writers.
        Self.cloudSaveLock.lock()
        defer { Self.cloudSaveLock.unlock() }
        let payload: String
        do {
            let data = try JSONEncoder().encode(cfg)
            let keys: Set<String> = ["auto_verify_after_upload", "allow_unverified_release"]
            let dict = try JSONSerialization.jsonObject(with: data) as? [String: Any] ?? [:]
            payload = serializeDict(dict.filter { key, _ in
                policyOnly ? keys.contains(key) : (!preservePolicy || !keys.contains(key))
            })
        } catch {
            return CloudArchiveConfigResponse(ok: false, action: "save_cloud_archive_config", error: "序列化云归档配置失败：\(error.localizedDescription)")
        }
        switch runBridgeProcess(extraArgs: ["--action", "save_cloud_archive_config", "--payload", payload]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(CloudArchiveConfigResponse.self, from: stdout)
            } catch {
                return CloudArchiveConfigResponse(ok: false, action: "save_cloud_archive_config", error: "解析 save_cloud_archive_config JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return CloudArchiveConfigResponse(ok: false, action: "save_cloud_archive_config", error: message)
        }
    }

    public func testCloudRemote(
        provider: String? = nil,
        remoteName: String? = nil,
        remotePath: String? = nil
    ) -> TestCloudRemoteResponse {
        var payloadObj: [String: Any] = [:]
        if let provider, !provider.isEmpty { payloadObj["provider"] = provider }
        if let remoteName, !remoteName.isEmpty { payloadObj["remote_name"] = remoteName }
        if let remotePath, !remotePath.isEmpty { payloadObj["remote_path"] = remotePath }
        let payloadString = serializeDict(payloadObj)
        switch runBridgeProcess(extraArgs: ["--action", "test_cloud_remote", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(TestCloudRemoteResponse.self, from: stdout)
            } catch {
                return TestCloudRemoteResponse(ok: false, message: "解析 test_cloud_remote JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return TestCloudRemoteResponse(ok: false, message: message, error: message)
        }
    }

    public func enqueueCloudArchive(versionId: String? = nil, filePath: String? = nil) -> CloudArchiveQueueResponse {
        var payloadObj: [String: Any] = [:]
        if let versionId, !versionId.isEmpty { payloadObj["version_id"] = versionId }
        if let filePath, !filePath.isEmpty { payloadObj["file_path"] = filePath }
        let payloadString = serializeDict(payloadObj)
        switch runBridgeProcess(extraArgs: ["--action", "enqueue_cloud_archive", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(CloudArchiveQueueResponse.self, from: stdout)
            } catch {
                return CloudArchiveQueueResponse(ok: false, action: "enqueue_cloud_archive", message: "解析 enqueue_cloud_archive JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return CloudArchiveQueueResponse(ok: false, action: "enqueue_cloud_archive", message: message, error: message)
        }
    }

    public func enqueueWhitelistedVersions(online: Bool? = nil) -> (ok: Bool, enqueuedCount: Int, queuedCount: Int, message: String) {
        var payloadObj: [String: Any] = [:]
        if let online {
            payloadObj["online"] = online
        }
        let payloadString = serializeDict(payloadObj)
        switch runBridgeProcess(extraArgs: ["--action", "enqueue_whitelisted_versions", "--payload", payloadString], timeoutOverride: 30.0) {
        case .success(let stdout, _):
            if let obj = try? JSONSerialization.jsonObject(with: stdout) as? [String: Any] {
                let ok = (obj["ok"] as? Bool) ?? false
                let enq = (obj["enqueued_count"] as? Int) ?? 0
                let q = (obj["queued_count"] as? Int) ?? 0
                let msg = (obj["message"] as? String) ?? ""
                return (ok, enq, q, msg)
            }
            return (false, 0, 0, "解析批量入队结果失败")
        case .failure(let message):
            return (false, 0, 0, message)
        }
    }

    public func processCloudArchiveQueue(force: Bool = false, online: Bool? = nil, limit: Int? = nil) -> CloudArchiveQueueResponse {
        var payloadObj: [String: Any] = ["force": force]
        if let online {
            payloadObj["online"] = online
        }
        if let limit {
            payloadObj["limit"] = max(1, limit)
        }
        let payloadString = serializeDict(payloadObj)
        switch runBridgeProcess(extraArgs: ["--action", "process_cloud_archive_queue", "--payload", payloadString], timeoutOverride: 120.0) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(CloudArchiveQueueResponse.self, from: stdout)
            } catch {
                return CloudArchiveQueueResponse(ok: false, action: "process_cloud_archive_queue", message: "解析 process_cloud_archive_queue JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return CloudArchiveQueueResponse(ok: false, action: "process_cloud_archive_queue", message: message, error: message)
        }
    }

    public func listCloudArchives(
        tier: String? = nil,
        project: String? = nil,
        limit: Int = 200,
        offset: Int = 0
    ) -> CloudArchiveListResponse {
        var payloadObj: [String: Any] = [
            "limit": max(1, limit),
            "offset": max(0, offset)
        ]
        if let tier, !tier.isEmpty, tier != "all" {
            payloadObj["tier"] = tier
            payloadObj["storage_tier"] = tier
        }
        if let project, !project.isEmpty, project != "全部项目" {
            payloadObj["project"] = project
        }
        let payloadString = serializeDict(payloadObj)
        switch runBridgeProcess(extraArgs: ["--action", "list_cloud_archives", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(CloudArchiveListResponse.self, from: stdout)
            } catch {
                return CloudArchiveListResponse(ok: false, error: "解析 list_cloud_archives JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return CloudArchiveListResponse(ok: false, error: message)
        }
    }

    public func verifyCloudArchive(versionId: String, provider: String = "") -> VerifyCloudArchiveResponse {
        let payloadString = serializeDict(["version_id": versionId,"provider":provider])
        switch runBridgeProcess(extraArgs: ["--action", "verify_cloud_archive", "--payload", payloadString], timeoutOverride: 120.0) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(VerifyCloudArchiveResponse.self, from: stdout)
            } catch {
                return VerifyCloudArchiveResponse(ok: false, versionId: versionId, message: "解析 verify_cloud_archive JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return VerifyCloudArchiveResponse(ok: false, versionId: versionId, message: message, error: message)
        }
    }

    public func releaseLocalCopy(versionId: String, skipVerify: Bool = false) -> ReleaseLocalCopyResponse {
        var payload: [String: Any] = ["version_id": versionId]
        if skipVerify {
            payload["skip_verify"] = true
        }
        let payloadString = serializeDict(payload)
        switch runBridgeProcess(extraArgs: ["--action", "release_local_copy", "--payload", payloadString]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ReleaseLocalCopyResponse.self, from: stdout)
            } catch {
                return ReleaseLocalCopyResponse(ok: false, versionId: versionId, message: "解析 release_local_copy JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return ReleaseLocalCopyResponse(ok: false, versionId: versionId, message: message, error: message)
        }
    }

    public func retrieveCloudVersion(versionId: String, targetPath: String? = nil) -> RetrieveCloudVersionResponse {
        var payloadObj: [String: Any] = ["version_id": versionId]
        if let targetPath, !targetPath.isEmpty {
            payloadObj["target_path"] = targetPath
        }
        let payloadString = serializeDict(payloadObj)
        switch runBridgeProcess(extraArgs: ["--action", "retrieve_cloud_version", "--payload", payloadString], timeoutOverride: 120.0) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(RetrieveCloudVersionResponse.self, from: stdout)
            } catch {
                return RetrieveCloudVersionResponse(ok: false, versionId: versionId, message: "解析 retrieve_cloud_version JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return RetrieveCloudVersionResponse(ok: false, versionId: versionId, message: message, error: message)
        }
    }

    public func rehydrateCloudVersion(versionId: String) -> ReleaseLocalCopyResponse {
        let payloadString = serializeDict(["version_id": versionId])
        switch runBridgeProcess(extraArgs: ["--action", "rehydrate_cloud_version", "--payload", payloadString], timeoutOverride: 120.0) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ReleaseLocalCopyResponse.self, from: stdout)
            } catch {
                return ReleaseLocalCopyResponse(ok: false, versionId: versionId, message: "解析 rehydrate_cloud_version JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return ReleaseLocalCopyResponse(ok: false, versionId: versionId, message: message, error: message)
        }
    }

    public func warmupCloudProxy() {
        _ = runBridgeProcess(extraArgs: ["--action", "warmup_cloud_proxy", "--payload", "{}"], timeoutOverride: 35.0)
    }

    public func getBaiduOAuthStatus() -> BaiduOAuthActionResponse {
        switch runBridgeProcess(extraArgs: ["--action", "get_baidu_oauth_status", "--payload", "{}"], timeoutOverride: 15.0) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(BaiduOAuthActionResponse.self, from: stdout)
            } catch {
                return BaiduOAuthActionResponse(ok: false, message: "解析百度网盘授权状态失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return BaiduOAuthActionResponse(ok: false, message: message, error: message)
        }
    }

    public func authorizeBaiduNetdisk(appKey: String?, secretKey: String?) -> BaiduOAuthActionResponse {
        var dict: [String: Any] = ["timeout_seconds": 180, "open_browser": true]
        if let ak = appKey, !ak.isEmpty { dict["app_key"] = ak }
        if let sk = secretKey, !sk.isEmpty { dict["secret_key"] = sk }
        let payloadString = serializeDict(dict)
        switch runBridgeProcess(extraArgs: ["--action", "authorize_baidu_netdisk", "--payload", payloadString], timeoutOverride: 190.0) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(BaiduOAuthActionResponse.self, from: stdout)
            } catch {
                return BaiduOAuthActionResponse(ok: false, message: "解析百度网盘授权结果失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return BaiduOAuthActionResponse(ok: false, message: message, error: message)
        }
    }

    public func clearQuarkAuth() -> QuarkAuthActionResponse {
        switch runBridgeProcess(extraArgs:["--action","clear_quark_auth"]) {
        case .success(let data,_):
            return (try? decodeJSON(QuarkAuthActionResponse.self,from:data)) ?? QuarkAuthActionResponse(ok:false,message:"清除状态未知")
        case .failure(let message): return QuarkAuthActionResponse(ok:false,message:message)
        }
    }

    public func getQuarkAuthStatus() -> QuarkAuthActionResponse {
        switch runBridgeProcess(extraArgs: ["--action", "get_quark_auth_status", "--payload", "{}"], timeoutOverride: 15.0) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(QuarkAuthActionResponse.self, from: stdout)
            } catch {
                return QuarkAuthActionResponse(ok: false, message: "解析夸克网盘授权状态失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return QuarkAuthActionResponse(ok: false, message: message, error: message)
        }
    }

    public func configureQuarkNetdisk(cookie: String, verify: Bool = true) -> QuarkAuthActionResponse {
        let payloadString = serializeDict(["cookie": cookie, "verify": verify])
        switch runBridgeProcess(extraArgs: ["--action", "configure_quark_netdisk", "--payload", payloadString], timeoutOverride: 35.0) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(QuarkAuthActionResponse.self, from: stdout)
            } catch {
                return QuarkAuthActionResponse(ok: false, message: "解析夸克网盘校验结果失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return QuarkAuthActionResponse(ok: false, message: message, error: message)
        }
    }

    public func getPowerStatus() -> PowerStatusInfo {
        switch runBridgeProcess(extraArgs: ["--action", "get_power_status"]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(PowerStatusInfo.self, from: stdout)
            } catch {
                return PowerStatusInfo(ok: false, error: "解析 get_power_status JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return PowerStatusInfo(ok: false, error: message)
        }
    }

    public func getStorageTierSummary() -> StorageTierSummaryResponse {
        switch runBridgeProcess(extraArgs: ["--action", "get_storage_tier_summary"]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(StorageTierSummaryResponse.self, from: stdout)
            } catch {
                return StorageTierSummaryResponse(ok: false, error: "解析 get_storage_tier_summary JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return StorageTierSummaryResponse(ok: false, error: message)
        }
    }

    public func searchTieredVersions(
        query: String,
        tier: String? = nil,
        project: String? = nil
    ) -> TieredSearchResponse {
        var extraArgs = ["--action", "search_tiered_versions", "--query", query]
        var payloadObj: [String: Any] = ["query": query]
        if let tier, !tier.isEmpty, tier != "all" {
            payloadObj["tier"] = tier
            payloadObj["storage_tier"] = tier
        }
        if let project, !project.isEmpty, project != "全部项目" {
            extraArgs.append(contentsOf: ["--project", project])
            payloadObj["project"] = project
        }
        extraArgs.append(contentsOf: ["--payload", serializeDict(payloadObj)])
        switch runBridgeProcess(extraArgs: extraArgs) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(TieredSearchResponse.self, from: stdout)
            } catch {
                return TieredSearchResponse(ok: false, query: query, error: "解析 search_tiered_versions JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return TieredSearchResponse(ok: false, query: query, error: message)
        }
    }

    private func serializeDict(_ dict: [String: Any]) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: dict),
              let str = String(data: data, encoding: .utf8) else {
            return "{}"
        }
        return str
    }

    // MARK: - 底层进程执行

    private enum ProcessRunResult {
        case success(stdout: Data, stderr: String)
        case failure(String)
    }

    // MARK: - M7-1 可搜索模型列表拉取与智能复盘

    public func getModelPresets() -> ModelPresetsResponse {
        switch runBridgeProcess(extraArgs: ["--action", "get_model_presets"]) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ModelPresetsResponse.self, from: stdout)
            } catch {
                return ModelPresetsResponse(ok: false, error: "解析 get_model_presets JSON 失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return ModelPresetsResponse(ok: false, error: message)
        }
    }

    public func fetchProviderModels(provider: String, baseUrl: String? = nil) -> FetchProviderModelsResponse {
        var payloadObj: [String: Any] = ["provider": provider]
        if let baseUrl, !baseUrl.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            payloadObj["base_url"] = baseUrl
        }
        let payloadString: String
        if let data = try? JSONSerialization.data(withJSONObject: payloadObj),
           let str = String(data: data, encoding: .utf8) {
            payloadString = str
        } else {
            payloadString = "{}"
        }
        let keyProv = provider.lowercased() == "ollama" ? nil : provider.lowercased()
        switch runBridgeProcess(extraArgs: ["--action", "fetch_provider_models", "--payload", payloadString], timeoutOverride: 15.0, keyProvider: keyProv) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(FetchProviderModelsResponse.self, from: stdout)
            } catch {
                return FetchProviderModelsResponse(ok: false, provider: provider, message: "解析模型列表失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return FetchProviderModelsResponse(ok: false, provider: provider, message: message, error: message)
        }
    }

    public func reviewGather(
        query: String,
        days: Int = 30,
        project: String? = nil,
        limit: Int = 40,
        targetEngine: String? = nil,
        provider: String? = nil,
        model: String? = nil,
        baseUrl: String? = nil
    ) -> ReviewGatherResponse {
        var payloadObj: [String: Any] = [
            "query": query,
            "days": days,
            "limit": limit
        ]
        if let project, !project.isEmpty, project != "全部项目" {
            payloadObj["project"] = project
        }
        if let targetEngine, !targetEngine.isEmpty {
            payloadObj["target_engine"] = targetEngine
        }
        if let provider, !provider.isEmpty {
            payloadObj["provider"] = provider
        }
        if let model, !model.isEmpty {
            payloadObj["model"] = model
        }
        if let baseUrl, !baseUrl.isEmpty {
            payloadObj["base_url"] = baseUrl
        }
        let payloadString: String
        if let data = try? JSONSerialization.data(withJSONObject: payloadObj),
           let str = String(data: data, encoding: .utf8) {
            payloadString = str
        } else {
            payloadString = "{}"
        }
        switch runBridgeProcess(extraArgs: ["--action", "review_gather", "--payload", payloadString], timeoutOverride: 25.0, keyProvider: provider) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ReviewGatherResponse.self, from: stdout)
            } catch {
                return ReviewGatherResponse(ok: false, query: query, message: "解析复盘证据 JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return ReviewGatherResponse(ok: false, query: query, message: message, error: message)
        }
    }

    public struct SummarizeQuoteResponse: Decodable {
        public let ok: Bool
        public let summary: String?
        public let modelLabel: String?
        public let costCny: Double?
        public let monthlySpendCny: Double?
        public let error: String?

        enum CodingKeys: String, CodingKey {
            case ok, summary, error
            case modelLabel = "model_label"
            case costCny = "cost_cny"
            case monthlySpendCny = "monthly_spend_cny"
        }
    }

    public func summarizeQuote(
        quote: String,
        source: String?,
        project: String?,
        timestamp: String?,
        sourceFile: String?,
        provider: String,
        model: String?,
        baseUrl: String?
    ) -> SummarizeQuoteResponse {
        var payloadObj: [String: Any] = [
            "quote": quote,
            "provider": provider
        ]
        if let source, !source.isEmpty { payloadObj["source"] = source }
        if let project, !project.isEmpty { payloadObj["project"] = project }
        if let timestamp, !timestamp.isEmpty { payloadObj["timestamp"] = timestamp }
        if let sourceFile, !sourceFile.isEmpty { payloadObj["source_file"] = sourceFile }
        if let model, !model.isEmpty { payloadObj["model"] = model }
        if let baseUrl, !baseUrl.isEmpty { payloadObj["base_url"] = baseUrl }
        let payloadString: String
        if let data = try? JSONSerialization.data(withJSONObject: payloadObj),
           let str = String(data: data, encoding: .utf8) {
            payloadString = str
        } else {
            payloadString = "{}"
        }
        switch runBridgeProcess(extraArgs: ["--action", "summarize_quote", "--payload", payloadString], timeoutOverride: 40.0, keyProvider: provider) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(SummarizeQuoteResponse.self, from: stdout)
            } catch {
                return SummarizeQuoteResponse(ok: false, summary: nil, modelLabel: nil, costCny: nil, monthlySpendCny: nil, error: "解析 AI 总结结果失败：\(error.localizedDescription)")
            }
        case .failure(let message):
            return SummarizeQuoteResponse(ok: false, summary: nil, modelLabel: nil, costCny: nil, monthlySpendCny: nil, error: message)
        }
    }

    public func reviewSynthesize(
        query: String,
        selectedEvidence: [ReviewEvidenceItem],
        targetEngine: String,
        provider: String?,
        model: String?,
        baseUrl: String?,
        days: Int = 30,
        onStreamProgress: ((ReviewStreamEvent) -> Void)? = nil
    ) -> ReviewSynthesizeResponse {
        var evArray: [[String: Any]] = []
        for it in selectedEvidence {
            evArray.append([
                "evidence_id": it.evidenceId,
                "ref_code": it.refCode,
                "kind": it.kind,
                "project": it.project,
                "source": it.source,
                "display_time": it.displayTime,
                "snippet": it.snippet,
                "full_text": it.fullText,
                "verified": it.verified
            ])
        }
        var payloadObj: [String: Any] = [
            "query": query,
            "selected_evidence": evArray,
            "target_engine": targetEngine,
            "days": days,
            "stream_progress": (onStreamProgress != nil)
        ]
        if let provider, !provider.isEmpty { payloadObj["provider"] = provider }
        if let model, !model.isEmpty { payloadObj["model"] = model }
        if let baseUrl, !baseUrl.isEmpty { payloadObj["base_url"] = baseUrl }

        let payloadString: String
        if let data = try? JSONSerialization.data(withJSONObject: payloadObj),
           let str = String(data: data, encoding: .utf8) {
            payloadString = str
        } else {
            payloadString = "{}"
        }
        let keyProv: String? = (targetEngine == "cloud" || targetEngine == "auto") ? provider?.lowercased() : nil
        switch runBridgeProcess(
            extraArgs: ["--action", "review_synthesize", "--payload", payloadString],
            timeoutOverride: 100.0,
            keyProvider: keyProv,
            onStderrLine: onStreamProgress == nil ? nil : { line in
                let prefix = "__PDM_STREAM__:"
                guard line.hasPrefix(prefix) else { return }
                let jsonStr = String(line.dropFirst(prefix.count))
                if let data = jsonStr.data(using: .utf8),
                   let evt = try? JSONDecoder().decode(ReviewStreamEvent.self, from: data) {
                    onStreamProgress?(evt)
                }
            }
        ) {
        case .success(let stdout, _):
            do {
                return try decodeJSON(ReviewSynthesizeResponse.self, from: stdout)
            } catch {
                return ReviewSynthesizeResponse(ok: false, message: "解析复盘结果 JSON 失败", error: error.localizedDescription)
            }
        case .failure(let message):
            return ReviewSynthesizeResponse(ok: false, message: message, error: message)
        }
    }

    private static let previewDirectory: URL = {
        let fm = FileManager.default
        let base = fm.temporaryDirectory.appendingPathComponent("PDM-QuickLook")
        let dir = base.appendingPathComponent("\(ProcessInfo.processInfo.processIdentifier)-\(UUID().uuidString)")
        try? fm.createDirectory(at:dir,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
        for old in (try? fm.contentsOfDirectory(at:base,includingPropertiesForKeys:nil)) ?? [] {
            if let pid = Int32(old.lastPathComponent.components(separatedBy:"-")[0]), pid > 0, kill(pid,0) != 0 && errno == ESRCH {
                try? fm.removeItem(at:old)
            }
        }
        return dir
    }()

    static func discardPreview(_ path: String) {
        let folder = URL(fileURLWithPath:path).resolvingSymlinksInPath().deletingLastPathComponent()
        if folder.lastPathComponent.hasPrefix("pdm-preview-"),
           folder.deletingLastPathComponent().path == previewDirectory.resolvingSymlinksInPath().path {
            try? FileManager.default.removeItem(at:folder)
        }
    }

    static func clearPreviews() {
        let fm = FileManager.default
        for file in (try? fm.contentsOfDirectory(at:previewDirectory,includingPropertiesForKeys:nil)) ?? [] {
            try? fm.removeItem(at:file)
        }
    }

    private func runBridgeProcess(
        extraArgs: [String],
        timeoutOverride: TimeInterval? = nil,
        keyProvider: String? = nil,
        onStderrLine: ((String) -> Void)? = nil
    ) -> ProcessRunResult {
        guard !config.bridgeScriptPath.isEmpty else {
            return .failure("未找到应用内置的 bridge.py，请检查应用包完整性或在「路径配置」中指定有效路径。")
        }
        guard FileManager.default.fileExists(atPath: config.bridgeScriptPath) else {
            return .failure("找不到 bridge.py：\(config.bridgeScriptPath)")
        }

        let expandedDBPath = (config.databasePath as NSString).expandingTildeInPath
        guard !expandedDBPath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return .failure("未配置本地数据库路径（--db）。")
        }

        let process = Process()
        let bundledPython = Bundle.main.resourceURL?
            .appendingPathComponent("runtime/python/bin/python3").path
        let hasRuntime = bundledPython.map { FileManager.default.fileExists(atPath: $0) } ?? false
        if ProcessInfo.processInfo.environment["PDM_FORCE_BUNDLED"] == "1" && !hasRuntime {
            return .failure("强制内置运行时模式：应用包缺少 Python。")
        }
        let executablePath = hasRuntime ? bundledPython! : (ProcessInfo.processInfo.environment["PDM_TEST_PYTHON"] ?? "/usr/bin/python3")
        process.executableURL = URL(fileURLWithPath: executablePath)
        var args: [String] = ["-B"]
        args.append(config.bridgeScriptPath)
        args.append(contentsOf: ["--db", expandedDBPath])
        args.append(contentsOf: extraArgs)
        let payloadPipe = Pipe()
        var input: Data?
        if let index = args.firstIndex(of:"--payload"), args.indices.contains(index + 1) {
            input = Data(args[index+1].utf8)
            args[index+1] = "-"
            process.standardInput = payloadPipe
        }
        process.arguments = args

        // 保持离线、UTF-8，并禁止在签名 .app 包内写入 __pycache__
        var env = ProcessInfo.processInfo.environment
        if hasRuntime, let resources = Bundle.main.resourceURL {
            env["PDM_BUNDLED_BIN_DIR"] = resources.appendingPathComponent("bin").path
        }
        env.removeValue(forKey: "PYTHONHOME")
        env.removeValue(forKey: "PYTHONPATH")
        env["PDM_PREVIEW_DIR"] = Self.previewDirectory.path
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["LC_ALL"] = "en_US.UTF-8"
        env["LANG"] = "en_US.UTF-8"
        // 按供应商严格隔离透传会话密钥（PDM_CLOUD_API_KEY_<PROVIDER>），
        // 清理通用 PDM_CLOUD_API_KEY，彻底杜绝把 DeepSeek 的 Key 发给其他/自定义服务地址
        env.removeValue(forKey: "PDM_CLOUD_API_KEY")
        if extraArgs.contains("search") {
            // 普通本地秒搜绝不主动触碰钥匙串防弹窗；仅透传已在内存缓存的密钥，或在显式 AI 深搜（--vector / forceAI）时按需读取已存供应商密钥
            for (prov, key) in KeychainKeyStore.allCachedSessionKeys() where !key.isEmpty {
                env["PDM_CLOUD_API_KEY_\(prov.uppercased())"] = key
            }
            if extraArgs.contains("--vector") {
                for prov in ["deepseek", "openai", "anthropic", "gemini", "openrouter", "custom"] {
                    if env["PDM_CLOUD_API_KEY_\(prov.uppercased())"] == nil,
                       KeychainKeyStore.hasKey(forProvider: prov),
                       let key = KeychainKeyStore.loadKey(forProvider: prov),
                       !key.isEmpty {
                        env["PDM_CLOUD_API_KEY_\(prov.uppercased())"] = key
                    }
                }
            }
        } else if let kp = keyProvider, !kp.isEmpty {
            if let key = KeychainKeyStore.loadKey(forProvider: kp), !key.isEmpty {
                env["PDM_CLOUD_API_KEY_\(kp.uppercased())"] = key
            }
        }
        process.environment = env

        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        process.standardOutput = stdoutPipe
        process.standardError = stderrPipe

        let semaphore = DispatchSemaphore(value: 0)
        process.terminationHandler = { _ in
            semaphore.signal()
        }

        let searching = extraArgs.prefix(2).elementsEqual(["--action","search"])
        do {
            if searching {
                searchLock.lock()
                defer { searchLock.unlock() }
                if cancelled { return .failure("检索已取消") }
                runningSearch = process
                try process.run()
            } else {
                try process.run()
            }
        } catch {
            return .failure("无法启动 python3 bridge.py：\(error.localizedDescription)")
        }

        if let input {
            DispatchQueue.global().async {
                try? payloadPipe.fileHandleForWriting.write(contentsOf:input)
                try? payloadPipe.fileHandleForWriting.close()
            }
        }
        // 并发排空 stdout/stderr，避免输出超过 macOS 64 KB Pipe 缓冲区导致 wait 死锁
        var stdoutData = Data()
        var stderrData = Data()
        let readGroup = DispatchGroup()

        readGroup.enter()
        DispatchQueue.global(qos: .userInitiated).async {
            stdoutData = stdoutPipe.fileHandleForReading.readDataToEndOfFile()
            readGroup.leave()
        }

        readGroup.enter()
        DispatchQueue.global(qos: .userInitiated).async {
            if let lineHandler = onStderrLine {
                var pending = Data()
                while true {
                    let chunk = stderrPipe.fileHandleForReading.availableData
                    if chunk.isEmpty { break }
                    stderrData.append(chunk)
                    pending.append(chunk)
                    while let nlRange = pending.firstRange(of: Data([0x0A])) {
                        let lineData = pending.subdata(in: pending.startIndex..<nlRange.lowerBound)
                        pending.removeSubrange(pending.startIndex..<nlRange.upperBound)
                        if let lineStr = String(data: lineData, encoding: .utf8) {
                            lineHandler(lineStr.trimmingCharacters(in: .newlines))
                        }
                    }
                }
                if !pending.isEmpty, let tail = String(data: pending, encoding: .utf8) {
                    lineHandler(tail.trimmingCharacters(in: .newlines))
                }
            } else {
                stderrData = stderrPipe.fileHandleForReading.readDataToEndOfFile()
            }
            readGroup.leave()
        }

        let effectiveTimeout = timeoutOverride ?? timeoutSeconds
        let waitResult = semaphore.wait(timeout: .now() + effectiveTimeout)
        if waitResult == .timedOut {
            process.terminate()
            _ = readGroup.wait(timeout: .now() + 1.0)
            return .failure("调用 bridge.py 超时（超过 \(Int(effectiveTimeout)) 秒）。")
        }

        _ = readGroup.wait(timeout: .now() + 2.0)
        let stderrText = String(data: stderrData, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""

        guard process.terminationStatus == 0 else {
            let detail = stderrText.isEmpty ? "退出码 \(process.terminationStatus)" : stderrText
            return .failure("bridge.py 执行失败：\(detail)")
        }

        return .success(stdout: stdoutData, stderr: stderrText)
    }

    private func decodeJSON<T: Decodable>(_ type: T.Type, from data: Data) throws -> T {
        guard let rawString = String(data: data, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
              !rawString.isEmpty,
              let jsonData = rawString.data(using: .utf8) else {
            throw NSError(domain: "PythonBridgeBackend", code: -1, userInfo: [NSLocalizedDescriptionKey: "bridge.py stdout 为空"])
        }
        return try JSONDecoder().decode(T.self, from: jsonData)
    }

    public static func parseBridgeOutput(_ data: Data, stderrFallback: String = "") -> BridgeResponse {
        guard let rawString = String(data: data, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
              !rawString.isEmpty else {
            let extra = stderrFallback.isEmpty ? "" : "（stderr: \(stderrFallback)）"
            return BridgeResponse(
                status: "ERROR",
                ids: [],
                question: nil,
                quote: nil,
                evidenceValid: false,
                reason: "bridge.py stdout 为空\(extra)"
            )
        }

        guard let jsonData = rawString.data(using: .utf8) else {
            return BridgeResponse(
                status: "ERROR",
                ids: [],
                question: nil,
                quote: nil,
                evidenceValid: false,
                reason: "无法将 bridge.py 输出编码为 UTF-8。"
            )
        }

        do {
            let decoded = try JSONDecoder().decode(BridgeResponse.self, from: jsonData)
            let upper = decoded.status.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()

            // 安全兜底：ASK 严禁展示正文 quote，同时保留 evidenceValid 状态供提示
            if upper == "ASK" {
                return BridgeResponse(
                    status: "ASK",
                    ids: decoded.ids,
                    question: decoded.question,
                    quote: nil,
                    evidenceValid: decoded.evidenceValid,
                    reason: decoded.reason,
                    source: decoded.source,
                    project: decoded.project,
                    timestamp: decoded.timestamp,
                    candidates: decoded.candidates,
                    timeline: decoded.timeline,
                    modelMode: decoded.modelMode,
                    budgetGuard: decoded.budgetGuard
                )
            }

            // UNKNOWN 或 evidence_valid=false 一律剥离 quote，防止误展示未校验正文
            if upper == "UNKNOWN" || !decoded.evidenceValid {
                return BridgeResponse(
                    status: decoded.status,
                    ids: decoded.ids,
                    question: decoded.question,
                    quote: nil,
                    evidenceValid: false,
                    reason: decoded.reason,
                    source: decoded.source,
                    project: decoded.project,
                    timestamp: decoded.timestamp,
                    candidates: decoded.candidates,
                    timeline: decoded.timeline,
                    modelMode: decoded.modelMode,
                    budgetGuard: decoded.budgetGuard
                )
            }

            return decoded
        } catch {
            return BridgeResponse(
                status: "ERROR",
                ids: [],
                question: nil,
                quote: nil,
                evidenceValid: false,
                reason: "bridge.py 返回的不是合法的协议 JSON：\(error.localizedDescription)"
            )
        }
    }

    private func errorResponse(_ message: String) -> BridgeResponse {
        BridgeResponse(
            status: "ERROR",
            ids: [],
            question: nil,
            quote: nil,
            evidenceValid: false,
            reason: message
        )
    }

    // MARK: - M7-3 电脑全行为过程记忆桥接（浏览器同步 / 剪贴板 / 窗口活动 / 快速手记 / 工作流串联 / Chrome 扩展接收服务）

    private func parseJSONObject(from data: Data) -> [String: Any]? {
        let raw = String(data: data, encoding: .utf8) ?? ""
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        if let d = trimmed.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any] {
            return obj
        }
        if let lastLine = trimmed.split(separator: "\n").last,
           let d = String(lastLine).data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any] {
            return obj
        }
        return nil
    }

    private func parseActivityPrivacyState(from cfg: [String: Any]) -> ActivityPrivacyState {
        ActivityPrivacyState(
            browserSyncEnabled: (cfg["browser_sync_enabled"] as? Bool) ?? ((cfg["browser_sync_enabled"] as? Int ?? 0) != 0),
            clipboardEnabled: (cfg["clipboard_enabled"] as? Bool) ?? ((cfg["clipboard_enabled"] as? Int ?? 0) != 0),
            windowWatchEnabled: (cfg["window_watch_enabled"] as? Bool) ?? ((cfg["window_watch_enabled"] as? Int ?? 0) != 0),
            windowFilterMode: (cfg["window_filter_mode"] as? String) ?? "whitelist",
            allowedApps: (cfg["allowed_apps"] as? [String]) ?? [],
            excludedApps: (cfg["excluded_apps"] as? [String]) ?? [],
            receiverPort: (cfg["receiver_port"] as? Int) ?? 18766,
            lastSyncSummary: (cfg["last_sync_summary"] as? String) ?? ""
        )
    }

    public func getActivityConfig() -> (ok: Bool, state: ActivityPrivacyState, error: String?) {
        switch runBridgeProcess(extraArgs: ["--action", "get_activity_config"]) {
        case .success(let stdout, _):
            guard let obj = parseJSONObject(from: stdout) else {
                return (false, ActivityPrivacyState(), "解析 get_activity_config JSON 失败")
            }
            let ok = (obj["ok"] as? Bool) ?? false
            let cfg = (obj["config"] as? [String: Any]) ?? [:]
            return (ok, parseActivityPrivacyState(from: cfg), obj["error"] as? String)
        case .failure(let message):
            return (false, ActivityPrivacyState(), message)
        }
    }

    public func saveActivityConfig(_ state: ActivityPrivacyState) -> (ok: Bool, state: ActivityPrivacyState, error: String?) {
        let payload = serializeDict([
            "browser_sync_enabled": state.browserSyncEnabled,
            "clipboard_enabled": state.clipboardEnabled,
            "window_watch_enabled": state.windowWatchEnabled,
            "window_filter_mode": state.windowFilterMode,
            "allowed_apps": state.allowedApps,
            "excluded_apps": state.excludedApps,
            "receiver_port": state.receiverPort
        ])
        switch runBridgeProcess(extraArgs: ["--action", "save_activity_config", "--payload", payload]) {
        case .success(let stdout, _):
            guard let obj = parseJSONObject(from: stdout) else {
                return (false, state, "解析 save_activity_config JSON 失败")
            }
            let ok = (obj["ok"] as? Bool) ?? false
            let cfg = (obj["config"] as? [String: Any]) ?? [:]
            return (ok, parseActivityPrivacyState(from: cfg), obj["error"] as? String)
        case .failure(let message):
            return (false, state, message)
        }
    }

    public func recordActivityEvent(
        kind: String,
        sourceApp: String,
        title: String,
        content: String,
        url: String? = nil,
        project: String? = nil,
        durationSec: Int = 0
    ) -> (ok: Bool, eventId: String?, deduplicated: Bool, error: String?) {
        var dict: [String: Any] = [
            "kind": kind,
            "source_app": sourceApp,
            "title": title,
            "content": content,
            "duration_sec": max(0, durationSec)
        ]
        if let url, !url.isEmpty { dict["url"] = url }
        if let project, !project.isEmpty { dict["project"] = project }
        let payload = serializeDict(dict)
        switch runBridgeProcess(extraArgs: ["--action", "record_activity_event", "--payload", payload]) {
        case .success(let stdout, _):
            guard let obj = parseJSONObject(from: stdout) else {
                return (false, nil, false, "解析 record_activity_event JSON 失败")
            }
            let ok = (obj["ok"] as? Bool) ?? false
            let eid = obj["event_id"] as? String
            let dedup = (obj["deduplicated"] as? Bool) ?? false
            return (ok, eid, dedup, obj["error"] as? String)
        case .failure(let message):
            return (false, nil, false, message)
        }
    }

    public func syncBrowserHistory(days: Int = 30) -> (ok: Bool, syncedCount: Int, summary: String, error: String?) {
        let payload = serializeDict(["days": max(1, days), "max_items_per_browser": 500])
        switch runBridgeProcess(extraArgs: ["--action", "sync_browser_history", "--payload", payload], timeoutOverride: 25.0) {
        case .success(let stdout, _):
            guard let obj = parseJSONObject(from: stdout) else {
                return (false, 0, "", "解析 sync_browser_history JSON 失败")
            }
            let ok = (obj["ok"] as? Bool) ?? false
            let inserted = (obj["inserted_count"] as? Int)
                ?? (obj["synced_count"] as? Int)
                ?? (obj["total_inserted"] as? Int)
                ?? 0
            let msg = (obj["message"] as? String) ?? "本次增量同步新增 \(inserted) 条浏览器记录"
            return (ok, inserted, msg, obj["error"] as? String)
        case .failure(let message):
            return (false, 0, "", message)
        }
    }

    public func buildWorkflowSessions(days: Int = 7, kindFilter: String = "all") -> (ok: Bool, sessions: [WorkflowSessionVM], totalEvents: Int, error: String?) {
        var dict: [String: Any] = ["days": max(1, days), "gap_minutes": 30, "limit": 50]
        if !kindFilter.isEmpty && kindFilter != "all" {
            dict["kind_filter"] = kindFilter
        }
        let payload = serializeDict(dict)
        switch runBridgeProcess(extraArgs: ["--action", "build_workflow_sessions", "--payload", payload], timeoutOverride: 20.0) {
        case .success(let stdout, _):
            guard let obj = parseJSONObject(from: stdout) else {
                return (false, [], 0, "解析 build_workflow_sessions JSON 失败")
            }
            let ok = (obj["ok"] as? Bool) ?? false
            let rawSessions = (obj["sessions"] as? [[String: Any]]) ?? []
            var vms: [WorkflowSessionVM] = []
            for s in rawSessions {
                let rawItems = (s["items"] as? [[String: Any]]) ?? []
                // 性能护栏：单次首次建档可能同分钟产生上千条 file_version，优先保留手记/网页/剪贴板/AI 对话，单会话最多渲染 80 条保持 60fps 秒开
                let nonFileItems = rawItems.filter { (($0["kind"] as? String) ?? "") != "file_version" }
                let fileItems = rawItems.filter { (($0["kind"] as? String) ?? "") == "file_version" }
                let cappedRawItems = Array(nonFileItems.prefix(60)) + Array(fileItems.prefix(max(20, 80 - min(nonFileItems.count, 60))))
                let items: [WorkflowItemVM] = cappedRawItems.map { it in
                    let kind = (it["kind"] as? String) ?? "activity"
                    let eid = (it["event_id"] as? String) ?? (it["item_id"] as? String) ?? (it["id"] as? String) ?? UUID().uuidString
                    let canDel = (it["can_delete"] as? Bool) ?? (kind != "file_version" && kind != "ai_event" && kind != "ai_chat")
                    return WorkflowItemVM(
                        id: eid,
                        kind: kind,
                        sourceApp: (it["source_app"] as? String) ?? (it["source"] as? String) ?? "",
                        title: (it["title"] as? String) ?? "",
                        content: (it["content"] as? String) ?? (it["snippet"] as? String) ?? "",
                        url: it["url"] as? String,
                        project: (it["project"] as? String) ?? "未分类",
                        durationSec: (it["duration_sec"] as? Int) ?? 0,
                        occurredAt: (it["occurred_at"] as? String) ?? (it["timestamp"] as? String) ?? "",
                        canDelete: canDel
                    )
                }
                let rawCounts = (s["counts"] as? [String: Any]) ?? [:]
                var counts: [String: Int] = [:]
                for (k, v) in rawCounts {
                    if let iv = v as? Int { counts[k] = iv }
                }
                vms.append(WorkflowSessionVM(
                    sessionId: (s["session_id"] as? String) ?? UUID().uuidString,
                    startedAt: (s["started_at"] as? String) ?? "",
                    endedAt: (s["ended_at"] as? String) ?? "",
                    durationMinutes: (s["duration_minutes"] as? Int) ?? 0,
                    primaryProject: (s["primary_project"] as? String) ?? "未分类",
                    headline: (s["headline"] as? String) ?? "工作流会话",
                    counts: counts,
                    items: items
                ))
            }
            let totalEvents = (obj["total_items"] as? Int) ?? (obj["total_events"] as? Int) ?? vms.reduce(0) { $0 + $1.items.count }
            return (ok, vms, totalEvents, obj["error"] as? String)
        case .failure(let message):
            return (false, [], 0, message)
        }
    }

    public func deleteActivityEvent(eventId: String) -> (ok: Bool, error: String?) {
        let payload = serializeDict(["event_id": eventId])
        switch runBridgeProcess(extraArgs: ["--action", "delete_activity_event", "--payload", payload]) {
        case .success(let stdout, _):
            guard let obj = parseJSONObject(from: stdout) else {
                return (false, "解析 delete_activity_event JSON 失败")
            }
            return ((obj["ok"] as? Bool) ?? false, obj["error"] as? String)
        case .failure(let message):
            return (false, message)
        }
    }

    /// 随 App 启动本机 127.0.0.1:18766 Chrome 网页正文保存接收端（退出时由调用方 terminate）
    public func launchWebClipperDaemon(port: Int = 18766) -> Process? {
        let pyExec = (config.pythonPath as NSString).expandingTildeInPath
        let bridgePath = (config.bridgeScriptPath as NSString).expandingTildeInPath
        let dbPath = (config.databasePath as NSString).expandingTildeInPath
        guard FileManager.default.isExecutableFile(atPath: pyExec),
              FileManager.default.fileExists(atPath: bridgePath) else {
            return nil
        }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyExec)
        proc.arguments = [
            "-B",
            bridgePath,
            "--db", dbPath,
            "--action", "serve_web_clipper",
            "--payload", serializeDict(["port": port, "owner_pid": Int(ProcessInfo.processInfo.processIdentifier)])
        ]
        var env = ProcessInfo.processInfo.environment
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        proc.environment = env
        proc.standardOutput = Pipe()
        proc.standardError = Pipe()
        do {
            try proc.run()
            return proc
        } catch {
            return nil
        }
    }
}
