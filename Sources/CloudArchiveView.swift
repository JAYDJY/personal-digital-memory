import AppKit
import Foundation
import IOKit.ps
import Network

/// M5 原生 AppKit「云归档」视图：
/// - 顶部控制卡：总开关（默认关闭）、网盘适配器选择（Google Drive 优先 / 本机 Rclone 演练 / 夸克预留 / 百度预留）、
///   远端名称与路径、「测试远端连接」、实时电源状态徽章（IOKit 拔插电源自动刷新）、「仅插电上传 / 低电量暂停」开关
/// - 中左：采集与上传分离白名单区（明确“仅勾选项目/目录允许上传云端，未勾选绝不外传”，支持添加/移除并保存）
/// - 中右：冷热空间与离线队列区（热数据 / 双份同步 / 纯云端冷数据统计与已释放空间 + 离线队列待上传数 + 立即执行队列同步）
/// - 下方：归档版本列表与按需取回操作栏（文件名、版本号、冷热状态徽章、云端快照 ID、校验状态；校验/安全释放/按需取回）
public final class CloudArchiveView: NSView {
    private var bridgeConfig: BridgeConfig
    private var cloudConfig = CloudArchiveConfig()
    private var adapters: [CloudAdapterInfo] = CloudAdapterInfo.defaultAdapters()
    private var powerStatus = CloudArchiveView.readLocalPowerStatus()
    private var tierSummary = StorageTierSummaryResponse()
    private var archives: [CloudArchiveItem] = []
    private var queuePendingCount: Int = 0
    private var selectedVersionId: String?
    private var selectedWhitelistEntry: (kind: String, value: String)?
    private var activeTierFilter: String = "all"
    private var activeScopeFilter: String = "current"
    private var activeSearchQuery: String = ""
    private var isSearchResultMode: Bool = false
    private var isQueueSyncInFlight: Bool = false
    private var verifyingVersionIds: Set<String> = []
    private var activeBackgroundTasks: [String: String] = [:]
    private var hasWarmedCloudProxy: Bool = false
    private var isAutoVerifyingAll: Bool = false
    private var autoResumeTriggeredCount: Int = 0
    private var autoRetryAttempt: Int = 0
    private var autoRetryWorkItem: DispatchWorkItem?
    private static let autoRetryBackoffSeconds: [TimeInterval] = [2.0, 4.0, 8.0, 15.0, 30.0, 60.0]

    // 原生 IOKit 电源状态变更监听 + NWPathMonitor 网络恢复监听（事件驱动，空闲零 CPU）
    private var powerRunLoopSource: CFRunLoopSource?
    private var powerDebounceWorkItem: DispatchWorkItem?
    private var isPowerMonitoringActive: Bool = false
    private var networkMonitor: NWPathMonitor?
    private let networkMonitorQueue = DispatchQueue(label: "com.pdm.cloudarchive.nwpath", qos: .utility)
    private var lastNetworkSatisfied: Bool?
    private var isNetworkMonitoringActive: Bool = false

    // 四个主面板（严格硬约束定位，零重叠、零撑爆）
    private let topControlBox = NSBox()
    private let whitelistBox = NSBox()
    private let statsQueueBox = NSBox()
    private let archivesBox = NSBox()

    // 顶部控制卡控件
    private let enableSwitch = NSButton(checkboxWithTitle: "启用可选云归档", target: nil, action: nil)
    private let adapterPopup = NSPopUpButton()
    private let powerBadge = NSTextField(labelWithString: "")
    private let refreshButton = NSButton(title: "刷新", target: nil, action: nil)

    private let remoteNameField = NSTextField()
    private let remotePathField = NSTextField()
    private let authorizeGDriveButton = NSButton(title: "一键授权 Google Drive", target: nil, action: nil)
    private let testRemoteButton = NSButton(title: "测试远端连接", target: nil, action: nil)

    private let onlyOnACCheckbox = NSButton(checkboxWithTitle: "仅插电上传", target: nil, action: nil)
    private let pauseLowBatteryCheckbox = NSButton(checkboxWithTitle: "低电量暂停 (≤20%)", target: nil, action: nil)
    private let activeTaskBadge = NSTextField(labelWithString: "")
    private let statusBannerLabel = NSTextField(labelWithString: "")

    // 白名单区控件
    private let whitelistNoticeLabel = NSTextField(labelWithString: "仅勾选项目/目录允许上传云端，未勾选绝不外传")
    private let whitelistScrollView = NSScrollView()
    private let whitelistStack = NSStackView()
    private let addProjectButton = NSButton(title: "+ 项目…", target: nil, action: nil)
    private let addDirButton = NSButton(title: "+ 目录…", target: nil, action: nil)
    private let removeWhitelistButton = NSButton(title: "移除", target: nil, action: nil)

    // 冷热空间与离线队列区控件
    private let hotStatsLabel = NSTextField(labelWithString: "")
    private let syncedStatsLabel = NSTextField(labelWithString: "")
    private let coldStatsLabel = NSTextField(labelWithString: "")
    private let freedSpaceBadge = NSTextField(labelWithString: "")
    private let queueBadgeLabel = NSTextField(labelWithString: "")
    private let targetBaiduCheckbox = NSButton(checkboxWithTitle: "百度网盘", target: nil, action: nil)
    private let targetQuarkCheckbox = NSButton(checkboxWithTitle: "夸克网盘", target: nil, action: nil)
    private let targetGDriveCheckbox = NSButton(checkboxWithTitle: "Google Drive", target: nil, action: nil)
    private let syncQueueButton = NSButton(title: "立即执行队列同步", target: nil, action: nil)
    private let queueRefreshButton = NSButton(title: "刷新", target: nil, action: nil)

    // 归档版本列表与操作栏控件
    private let archivesCountLabel = NSTextField(labelWithString: "")
    private let tierSearchField = NSTextField()
    private let tierSearchButton = NSButton(title: "搜索", target: nil, action: nil)
    private let scopeFilterPopup = NSPopUpButton()
    private let tierFilterPopup = NSPopUpButton()
    private let archivesScrollView = NSScrollView()
    private let archivesListStack = NSStackView()
    private let selectedDetailLabel = NSTextField(labelWithString: "")
    private let verifyButton = NSButton(title: "校验云端完整性", target: nil, action: nil)
    private let releaseButton = NSButton(title: "安全释放本地热副本", target: nil, action: nil)
    private let rehydrateButton = NSButton(title: "云端同步回本地", target: nil, action: nil)
    private let retrieveButton = NSButton(title: "另存为取回…", target: nil, action: nil)

    public var onCloudArchiveMutated: (() -> Void)?

    public init(bridgeConfig: BridgeConfig) {
        self.bridgeConfig = bridgeConfig
        super.init(frame: .zero)
        setupUI()
        renderAll()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    deinit {
        stopPowerMonitoring()
    }

    public override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window != nil {
            startPowerMonitoring()
        } else {
            stopPowerMonitoring()
        }
    }

    public func updateBridgeConfig(_ newConfig: BridgeConfig) {
        self.bridgeConfig = newConfig
        reloadFromBackend()
    }

    public func reloadFromBackend(userInitiatedRefresh: Bool = false) {
        let backend = PythonBridgeBackend(config: bridgeConfig)
        let filterTier = (activeTierFilter == "all") ? nil : activeTierFilter
        let startTime = Date()
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let group = DispatchGroup()
            var cfgResp = CloudArchiveConfigResponse(ok: false, config: CloudArchiveConfig())
            var summaryResp = StorageTierSummaryResponse()
            var listResp = CloudArchiveListResponse(ok: false)

            group.enter()
            DispatchQueue.global(qos: .userInitiated).async {
                cfgResp = backend.getCloudArchiveConfig()
                group.leave()
            }
            group.enter()
            DispatchQueue.global(qos: .userInitiated).async {
                summaryResp = backend.getStorageTierSummary()
                group.leave()
            }
            group.enter()
            DispatchQueue.global(qos: .userInitiated).async {
                listResp = backend.listCloudArchives(tier: filterTier, limit: 200, offset: 0)
                group.leave()
            }
            // 原生 IOKit 电源采样耗时 <1ms，无需再起一个 Python 子进程
            let localPower = CloudArchiveView.readLocalPowerStatus()
            group.wait()
            let elapsedMs = Int(Date().timeIntervalSince(startTime) * 1000)

            DispatchQueue.main.async {
                guard let self else { return }
                var notices: [String] = []

                if cfgResp.ok {
                    self.cloudConfig = cfgResp.config
                    self.adapters = cfgResp.adapters
                    self.queuePendingCount = cfgResp.queuePendingCount
                } else if let err = cfgResp.error, !err.isEmpty {
                    notices.append("云归档配置暂不可用（\(err)）")
                }

                self.powerStatus = localPower

                if summaryResp.ok {
                    self.tierSummary = summaryResp
                }

                if listResp.ok {
                    self.archives = listResp.items
                    if listResp.queuePendingCount > 0 || !cfgResp.ok {
                        self.queuePendingCount = listResp.queuePendingCount
                    }
                }

                let visibleItems = self.filteredArchives()
                if let sel = self.selectedVersionId,
                   !visibleItems.contains(where: { $0.versionId == sel }) {
                    self.selectedVersionId = visibleItems.first?.versionId
                } else if self.selectedVersionId == nil {
                    self.selectedVersionId = visibleItems.first?.versionId
                }

                self.renderAll()
                if !notices.isEmpty {
                    self.setStatusBanner(notices.joined(separator: " · "), color: .secondaryLabelColor)
                } else if userInitiatedRefresh {
                    self.setStatusBanner(
                        "已刷新：当前显示 \(visibleItems.count) 条归档 · 待上传队列 \(self.queuePendingCount) 项（耗时 \(elapsedMs) ms）。",
                        color: .systemGreen
                    )
                } else if !self.cloudConfig.enabled {
                    self.setStatusBanner("云归档默认关闭：所有记录与文件仅保存在本机，未勾选白名单绝不外传。", color: .secondaryLabelColor)
                }
                self.scheduleAutoRetryIfNeeded()
                self.warmupProxyAndAutoVerifyIfNeeded()
            }
        }
    }

    private func warmupProxyAndAutoVerifyIfNeeded() {
        guard cloudConfig.enabled else { return }
        let backend = PythonBridgeBackend(config: bridgeConfig)
        if (cloudConfig.provider == "gdrive_rclone" || cloudConfig.provider == "baidu" || cloudConfig.provider == "quark"), !hasWarmedCloudProxy {
            hasWarmedCloudProxy = true
            DispatchQueue.global(qos: .utility).async {
                backend.warmupCloudProxy()
            }
        }

        let unverifiedItems = archives.filter {
            !$0.verified && $0.canRetrieveFromCloud && !verifyingVersionIds.contains($0.versionId)
        }
        guard !unverifiedItems.isEmpty, !isAutoVerifyingAll else { return }
        isAutoVerifyingAll = true
        for item in unverifiedItems {
            verifyingVersionIds.insert(item.versionId)
        }
        setStatusBanner("正在后台自动校验 \(unverifiedItems.count) 个未校验云端快照完整性…", color: .secondaryLabelColor)
        DispatchQueue.global(qos: .utility).async { [weak self] in
            var passed = 0
            for item in unverifiedItems {
                let resp = backend.verifyCloudArchive(versionId: item.versionId)
                if resp.ok && resp.verified {
                    passed += 1
                }
            }
            DispatchQueue.main.async {
                guard let self else { return }
                for item in unverifiedItems {
                    self.verifyingVersionIds.remove(item.versionId)
                }
                self.isAutoVerifyingAll = false
                if passed > 0 {
                    self.setStatusBanner("后台自动校验完成：\(passed) 个云端快照完整性已确认，可直接安全释放本地热副本。", color: .systemGreen)
                    self.reloadFromBackend()
                }
            }
        }
    }

    // MARK: - 实时电源监听（IOKit.ps）与网络恢复监听（NWPathMonitor）

    public func startPowerMonitoring() {
        if powerRunLoopSource == nil {
            let context = Unmanaged.passUnretained(self).toOpaque()
            let callback: IOPowerSourceCallbackType = { ctx in
                guard let ctx else { return }
                let view = Unmanaged<CloudArchiveView>.fromOpaque(ctx).takeUnretainedValue()
                DispatchQueue.main.async {
                    view.schedulePowerStatusRefresh()
                }
            }
            if let unmanagedSource = IOPSNotificationCreateRunLoopSource(callback, context) {
                let source = unmanagedSource.takeRetainedValue()
                CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
                powerRunLoopSource = source
                isPowerMonitoringActive = true
            }
        }
        startNetworkMonitoring()
    }

    public func stopPowerMonitoring() {
        powerDebounceWorkItem?.cancel()
        powerDebounceWorkItem = nil
        cancelAutoRetryTimer()
        if let source = powerRunLoopSource {
            CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .commonModes)
            powerRunLoopSource = nil
        }
        isPowerMonitoringActive = false
        stopNetworkMonitoring()
    }

    public func startNetworkMonitoring() {
        guard networkMonitor == nil else { return }
        let monitor = NWPathMonitor()
        monitor.pathUpdateHandler = { [weak self] path in
            let satisfied = (path.status == .satisfied)
            DispatchQueue.main.async {
                self?.applyNetworkStatusUpdate(isOnline: satisfied)
            }
        }
        monitor.start(queue: networkMonitorQueue)
        networkMonitor = monitor
        isNetworkMonitoringActive = true
    }

    public func stopNetworkMonitoring() {
        if let monitor = networkMonitor {
            monitor.cancel()
            networkMonitor = nil
        }
        isNetworkMonitoringActive = false
    }

    private func cancelAutoRetryTimer() {
        autoRetryWorkItem?.cancel()
        autoRetryWorkItem = nil
    }

    private func canAutoResumeQueueNow() -> Bool {
        return cloudConfig.enabled
            && queuePendingCount > 0
            && canUploadUnderPower(powerStatus, config: cloudConfig)
            && !isQueueSyncInFlight
    }

    /// 有退避的待上传队列自动重试调度：仅在已启用、有待传队列且电源满足时按 [2,4,8,15,30,60]s 退避调度；队列清零或条件不满足时立即取消，空闲零 CPU
    private func scheduleAutoRetryIfNeeded() {
        guard cloudConfig.enabled,
              queuePendingCount > 0,
              canUploadUnderPower(powerStatus, config: cloudConfig) else {
            cancelAutoRetryTimer()
            if queuePendingCount == 0 {
                autoRetryAttempt = 0
            }
            return
        }
        guard !isQueueSyncInFlight, autoRetryWorkItem == nil else { return }
        let idx = min(autoRetryAttempt, CloudArchiveView.autoRetryBackoffSeconds.count - 1)
        let delay = CloudArchiveView.autoRetryBackoffSeconds[idx]
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.autoRetryWorkItem = nil
            guard self.canAutoResumeQueueNow() else {
                self.cancelAutoRetryTimer()
                return
            }
            self.autoRetryAttempt += 1
            self.autoResumeTriggeredCount += 1
            self.triggerAutoResumeQueue(triggerLabel: "网络/远端条件恢复（退避自动续传）")
        }
        autoRetryWorkItem = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private func applyNetworkStatusUpdate(isOnline: Bool) {
        let previous = lastNetworkSatisfied
        lastNetworkSatisfied = isOnline
        if !isOnline {
            return
        }
        // 网络从离线恢复为在线时，立刻取消等待并执行自动续传（无需等下一个退避窗口）
        if previous == false && canAutoResumeQueueNow() {
            cancelAutoRetryTimer()
            autoRetryAttempt = 0
            autoResumeTriggeredCount += 1
            triggerAutoResumeQueue(triggerLabel: "检测到网络已恢复")
        } else {
            scheduleAutoRetryIfNeeded()
        }
    }

    private func schedulePowerStatusRefresh() {
        guard !isHidden else { return }
        powerDebounceWorkItem?.cancel()
        let work = DispatchWorkItem { [weak self] in
            self?.refreshPowerStatusNow()
        }
        powerDebounceWorkItem = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25, execute: work)
    }

    /// 立即刷新实时电源状态（优先走后端 get_power_status，后端未合入时平滑回退到本机 IOKit 实时采样）
    public func refreshPowerStatusNow() {
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let backendPower = backend.getPowerStatus()
            let effectivePower = backendPower.ok ? backendPower : CloudArchiveView.readLocalPowerStatus()
            DispatchQueue.main.async {
                guard let self else { return }
                self.applyPowerStatusUpdate(effectivePower)
            }
        }
    }

    private func canUploadUnderPower(_ power: PowerStatusInfo, config: CloudArchiveConfig) -> Bool {
        guard power.ok else { return false }
        if config.onlyOnACPower && !power.onACPower {
            return false
        }
        if config.pauseOnLowBattery && !power.onACPower && power.batteryPercent >= 0 && power.batteryPercent <= config.lowBatteryThreshold {
            return false
        }
        return true
    }

    private func applyPowerStatusUpdate(_ newPower: PowerStatusInfo) {
        let wasAllowed = canUploadUnderPower(self.powerStatus, config: self.cloudConfig)
        self.powerStatus = newPower
        renderPowerBadge()
        let nowAllowed = canUploadUnderPower(newPower, config: self.cloudConfig)
        // 条件恢复自动续传：当电源/电量从不可上传恢复为可上传，且已开启云归档并存在待上传队列时立即自动续传
        if !wasAllowed && nowAllowed && canAutoResumeQueueNow() {
            cancelAutoRetryTimer()
            autoRetryAttempt = 0
            autoResumeTriggeredCount += 1
            triggerAutoResumeQueue(triggerLabel: "检测到电源条件已恢复")
        } else if nowAllowed {
            scheduleAutoRetryIfNeeded()
        } else {
            cancelAutoRetryTimer()
        }
    }

    private func triggerAutoResumeQueue(triggerLabel: String = "检测到条件已恢复") {
        guard !isQueueSyncInFlight else { return }
        isQueueSyncInFlight = true
        let backend = PythonBridgeBackend(config: bridgeConfig)
        setStatusBanner("\(triggerLabel)，正在自动续传离线队列…", color: .systemBlue)
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let resp = backend.processCloudArchiveQueue(force: false)
            DispatchQueue.main.async {
                guard let self else { return }
                self.isQueueSyncInFlight = false
                if resp.ok {
                    self.queuePendingCount = resp.remainingCount
                    if resp.remainingCount == 0 {
                        self.autoRetryAttempt = 0
                        self.cancelAutoRetryTimer()
                    }
                    let msg = resp.message.isEmpty
                        ? "条件恢复自动续传完成：已上传 \(resp.processedCount) 项，剩余 \(resp.remainingCount) 项。"
                        : resp.message
                    self.setStatusBanner(msg, color: resp.deferredReason == nil ? .systemGreen : .systemOrange)
                    self.reloadFromBackend()
                    self.onCloudArchiveMutated?()
                } else {
                    self.setStatusBanner("自动续传失败：\(resp.error ?? resp.message)", color: .systemOrange)
                    self.scheduleAutoRetryIfNeeded()
                }
            }
        }
    }

    /// 使用 macOS 原生 IOKit.ps 实时采样当前插电/电池与电量百分比（不依赖外部工具，零阻塞）
    public static func readLocalPowerStatus() -> PowerStatusInfo {
        guard let blob = IOPSCopyPowerSourcesInfo()?.takeRetainedValue(),
              let list = IOPSCopyPowerSourcesList(blob)?.takeRetainedValue() as? [CFTypeRef],
              !list.isEmpty else {
            // 台式 Mac（无电池）默认按插电处理
            return PowerStatusInfo(
                ok: true,
                onACPower: true,
                batteryPercent: 100,
                charging: false,
                source: "AC Power",
                canUploadNow: true
            )
        }

        for ps in list {
            guard let desc = IOPSGetPowerSourceDescription(blob, ps)?.takeUnretainedValue() as? [String: Any] else {
                continue
            }
            let powerState = (desc[kIOPSPowerSourceStateKey as String] as? String) ?? ""
            let isAC = (powerState == kIOPSACPowerValue as String)
            let isCharging = (desc[kIOPSIsChargingKey as String] as? Bool) ?? false
            let currentCap = (desc[kIOPSCurrentCapacityKey as String] as? Int) ?? -1
            let maxCap = (desc[kIOPSMaxCapacityKey as String] as? Int) ?? 100
            let pct: Int
            if currentCap >= 0 && maxCap > 0 {
                pct = min(100, max(0, Int(round(Double(currentCap) * 100.0 / Double(maxCap)))))
            } else {
                pct = currentCap
            }
            return PowerStatusInfo(
                ok: true,
                onACPower: isAC,
                batteryPercent: pct,
                charging: isCharging,
                source: isAC ? "AC Power" : "Battery Power",
                canUploadNow: isAC
            )
        }

        return PowerStatusInfo(
            ok: true,
            onACPower: true,
            batteryPercent: 100,
            charging: false,
            source: "AC Power",
            canUploadNow: true
        )
    }

    // MARK: - 自动化测试注入与断言接口

    public func renderForTesting(
        config: CloudArchiveConfig,
        power: PowerStatusInfo,
        summary: StorageTierSummaryResponse,
        archives: [CloudArchiveItem],
        queuePendingCount: Int = 0,
        selectedVersionId: String? = nil,
        adapters: [CloudAdapterInfo]? = nil
    ) {
        self.cloudConfig = config
        self.powerStatus = power
        self.tierSummary = summary
        self.archives = archives
        self.queuePendingCount = queuePendingCount
        self.selectedVersionId = selectedVersionId ?? archives.first?.versionId
        if let adapters, !adapters.isEmpty {
            self.adapters = adapters
        }
        renderAll()
        layoutSubtreeIfNeeded()
    }

    /// 供自动化测试验证：停留本页时收到电源变化事件，徽章实时自动更新而无需手动点刷新
    public func handlePowerSourceDidChangeForTesting(newPower: PowerStatusInfo) {
        applyPowerStatusUpdate(newPower)
        layoutSubtreeIfNeeded()
    }

    /// 供自动化测试验证：持续插电下收到 NWPathMonitor 网络离线/恢复事件，走正式网络恢复自动续传路径
    public func handleNetworkAvailabilityDidChangeForTesting(isOnline: Bool) {
        applyNetworkStatusUpdate(isOnline: isOnline)
    }

    public var isPowerMonitorRegistered: Bool { isPowerMonitoringActive }
    public var isNetworkMonitorRegistered: Bool { isNetworkMonitoringActive }
    public var isCloudArchiveEnabled: Bool { enableSwitch.state == .on }
    public var whitelistNoticeText: String { whitelistNoticeLabel.stringValue }
    public var powerBadgeText: String { powerBadge.stringValue }
    public var queueCountText: String { queueBadgeLabel.stringValue }
    public var statusBannerText: String { statusBannerLabel.stringValue }
    public var autoResumeCount: Int { autoResumeTriggeredCount }
    public var currentArchivesSnapshot: [CloudArchiveItem] { archives }
    public var currentQueuePendingCount: Int { queuePendingCount }
    public var tierSummaryText: String {
        "\(hotStatsLabel.stringValue) | \(syncedStatsLabel.stringValue) | \(coldStatsLabel.stringValue) | \(freedSpaceBadge.stringValue)"
    }
    public var isVerifyActionEnabled: Bool { verifyButton.isEnabled }
    public var isReleaseActionEnabled: Bool { releaseButton.isEnabled }
    public var isRetrieveActionEnabled: Bool { retrieveButton.isEnabled }
    public var renderedArchiveCount: Int { archivesListStack.arrangedSubviews.count }

    /// 精确检查：
    /// 1) 整个视图 bounds 不得超出 visibleRect（防止撑宽窗口导致右侧被裁切）；
    /// 2) 四个主面板之间零重叠且全部完整落在 visibleRect 内。
    public func hasSubpaneOverlapOrOverflow() -> Bool {
        layoutSubtreeIfNeeded()
        let vis = visibleRect
        let hasVisibleWindowRect = (vis.width > 1 && vis.height > 1)
        if hasVisibleWindowRect {
            if bounds.width > vis.width + 0.5 || bounds.height > vis.height + 0.5 {
                return true
            }
        }
        let checkRect = (hasVisibleWindowRect ? vis : bounds).insetBy(dx: -1.0, dy: -1.0)
        let panes = [topControlBox, whitelistBox, statsQueueBox, archivesBox]
        for pane in panes {
            let f = pane.frame
            if f.width <= 1 || f.height <= 1 {
                return true
            }
            if !checkRect.contains(f) {
                return true
            }
        }
        for i in 0..<panes.count {
            for j in (i + 1)..<panes.count {
                let inter = panes[i].frame.intersection(panes[j].frame)
                if !inter.isNull && inter.width > 0.5 && inter.height > 0.5 {
                    return true
                }
            }
        }
        return false
    }

    /// 按 `visibleRect.contains(control.convert(control.bounds, to: self))` 严格校验所有关键操作控件完整可见，返回被裁切的控件名称列表（为空即全部完整可见）
    public func clippedKeyControlNames() -> [String] {
        layoutSubtreeIfNeeded()
        let vis = (visibleRect.width > 1 && visibleRect.height > 1) ? visibleRect : bounds
        let safeVis = vis.insetBy(dx: -0.5, dy: -0.5)
        let controls: [(String, NSView)] = [
            ("启用可选云归档", enableSwitch),
            ("网盘适配器", adapterPopup),
            ("电源徽章", powerBadge),
            ("刷新", refreshButton),
            ("测试远端连接", testRemoteButton),
            ("一键授权 Google Drive", authorizeGDriveButton),
            ("立即执行队列同步", syncQueueButton),
            ("冷热搜索框", tierSearchField),
            ("冷热搜索", tierSearchButton),
            ("分层筛选", tierFilterPopup),
            ("校验云端完整性", verifyButton),
            ("安全释放本地热副本", releaseButton),
            ("从云端按需取回…", retrieveButton)
        ]
        var clipped: [String] = []
        for (name, view) in controls {
            let rectInSelf = view.convert(view.bounds, to: self)
            if rectInSelf.width <= 1 || rectInSelf.height <= 1 || !safeVis.contains(rectInSelf) {
                clipped.append("\(name)(\(Int(rectInSelf.minX))..\(Int(rectInSelf.maxX)) vs vis 0..\(Int(vis.maxX)))")
            }
        }
        return clipped
    }

    // MARK: - UI 构建（严格硬 NSLayoutConstraint）

    private func setupUI() {
        translatesAutoresizingMaskIntoConstraints = false
        wantsLayer = true
        layer?.masksToBounds = true

        setupTopControlCard()
        setupWhitelistBox()
        setupStatsQueueBox()
        setupArchivesBox()

        addSubview(topControlBox)
        addSubview(whitelistBox)
        addSubview(statsQueueBox)
        addSubview(archivesBox)

        NSLayoutConstraint.activate([
            // 1. 顶部控制卡
            topControlBox.topAnchor.constraint(equalTo: topAnchor),
            topControlBox.leadingAnchor.constraint(equalTo: leadingAnchor),
            topControlBox.trailingAnchor.constraint(equalTo: trailingAnchor),

            // 2. 中左：采集与上传分离白名单区（固定舒适高度 160pt，均分 50% 宽度）
            whitelistBox.topAnchor.constraint(equalTo: topControlBox.bottomAnchor, constant: 8),
            whitelistBox.leadingAnchor.constraint(equalTo: leadingAnchor),
            whitelistBox.widthAnchor.constraint(equalTo: widthAnchor, multiplier: 0.50, constant: -5),
            whitelistBox.heightAnchor.constraint(equalToConstant: 160),

            // 3. 中右：冷热空间与离线队列区（与左栏等高 160pt）
            statsQueueBox.topAnchor.constraint(equalTo: topControlBox.bottomAnchor, constant: 8),
            statsQueueBox.leadingAnchor.constraint(equalTo: whitelistBox.trailingAnchor, constant: 10),
            statsQueueBox.trailingAnchor.constraint(equalTo: trailingAnchor),
            statsQueueBox.heightAnchor.constraint(equalToConstant: 160),

            // 4. 下方：归档版本列表与按需取回操作栏（弹性填充剩余高度）
            archivesBox.topAnchor.constraint(equalTo: whitelistBox.bottomAnchor, constant: 8),
            archivesBox.leadingAnchor.constraint(equalTo: leadingAnchor),
            archivesBox.trailingAnchor.constraint(equalTo: trailingAnchor),
            archivesBox.bottomAnchor.constraint(equalTo: bottomAnchor),
            archivesBox.heightAnchor.constraint(greaterThanOrEqualToConstant: 150)
        ])
    }

    private func setupTopControlCard() {
        configureCardBox(topControlBox, fillColor: NSColor.controlBackgroundColor)
        topControlBox.contentViewMargins = NSSize(width: 10, height: 7)

        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 6
        stack.translatesAutoresizingMaskIntoConstraints = false
        embedView(stack, in: topControlBox)

        // Row 1: 总开关 + 适配器选择 + 实时电源徽章 + 刷新
        let row1 = NSStackView()
        row1.orientation = .horizontal
        row1.alignment = .centerY
        row1.spacing = 6

        enableSwitch.font = NSFont.systemFont(ofSize: 12, weight: .semibold)
        enableSwitch.state = .off
        enableSwitch.target = self
        enableSwitch.action = #selector(handleEnableSwitchChanged)
        enableSwitch.setContentHuggingPriority(.required, for: .horizontal)
        enableSwitch.setContentCompressionResistancePriority(.required, for: .horizontal)

        let adapterTitle = NSTextField(labelWithString: "网盘适配器：")
        adapterTitle.font = NSFont.systemFont(ofSize: 11, weight: .medium)
        adapterTitle.textColor = .secondaryLabelColor
        adapterTitle.setContentHuggingPriority(.required, for: .horizontal)
        adapterTitle.setContentCompressionResistancePriority(.required, for: .horizontal)

        adapterPopup.controlSize = .small
        adapterPopup.lineBreakMode = .byTruncatingTail
        adapterPopup.target = self
        adapterPopup.action = #selector(handleAdapterChanged)
        adapterPopup.setContentHuggingPriority(.defaultLow, for: .horizontal)
        adapterPopup.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)
        adapterPopup.widthAnchor.constraint(greaterThanOrEqualToConstant: 120).isActive = true

        powerBadge.font = NSFont.systemFont(ofSize: 11, weight: .semibold)
        powerBadge.alignment = .center
        powerBadge.wantsLayer = true
        powerBadge.layer?.cornerRadius = 5
        powerBadge.layer?.masksToBounds = true
        powerBadge.setContentHuggingPriority(.required, for: .horizontal)
        powerBadge.setContentCompressionResistancePriority(.required, for: .horizontal)

        refreshButton.bezelStyle = .rounded
        refreshButton.controlSize = .small
        refreshButton.target = self
        refreshButton.action = #selector(handleRefreshClicked)
        refreshButton.setContentCompressionResistancePriority(.required, for: .horizontal)

        row1.addArrangedSubview(enableSwitch)
        row1.addArrangedSubview(adapterTitle)
        row1.addArrangedSubview(adapterPopup)
        row1.addArrangedSubview(powerBadge)
        row1.addArrangedSubview(refreshButton)

        // Row 2: 远端名称 + 远端路径 + 测试远端连接 + 保存配置
        let row2 = NSStackView()
        row2.orientation = .horizontal
        row2.alignment = .centerY
        row2.spacing = 6

        let nameLabel = NSTextField(labelWithString: "远端名称：")
        nameLabel.font = NSFont.systemFont(ofSize: 11, weight: .medium)
        nameLabel.textColor = .secondaryLabelColor
        nameLabel.setContentHuggingPriority(.required, for: .horizontal)
        nameLabel.setContentCompressionResistancePriority(.required, for: .horizontal)

        remoteNameField.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        remoteNameField.bezelStyle = .roundedBezel
        remoteNameField.placeholderString = "gdrive"
        remoteNameField.usesSingleLineMode = true
        remoteNameField.cell?.isScrollable = true
        remoteNameField.cell?.wraps = false
        remoteNameField.target = self
        remoteNameField.action = #selector(handleConfigFieldEdited)
        remoteNameField.widthAnchor.constraint(equalToConstant: 78).isActive = true

        let pathLabel = NSTextField(labelWithString: "远端路径：")
        pathLabel.font = NSFont.systemFont(ofSize: 11, weight: .medium)
        pathLabel.textColor = .secondaryLabelColor
        pathLabel.setContentHuggingPriority(.required, for: .horizontal)
        pathLabel.setContentCompressionResistancePriority(.required, for: .horizontal)

        remotePathField.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        remotePathField.bezelStyle = .roundedBezel
        remotePathField.placeholderString = "PersonalDigitalMemory/restic_repo"
        remotePathField.usesSingleLineMode = true
        remotePathField.cell?.isScrollable = true
        remotePathField.cell?.wraps = false
        remotePathField.setContentHuggingPriority(.defaultLow, for: .horizontal)
        remotePathField.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)
        remotePathField.target = self
        remotePathField.action = #selector(handleConfigFieldEdited)
        remotePathField.widthAnchor.constraint(greaterThanOrEqualToConstant: 80).isActive = true

        authorizeGDriveButton.bezelStyle = .rounded
        authorizeGDriveButton.controlSize = .small
        authorizeGDriveButton.target = self
        authorizeGDriveButton.action = #selector(handleAuthorizeGDriveClicked)
        authorizeGDriveButton.setContentCompressionResistancePriority(.required, for: .horizontal)

        testRemoteButton.bezelStyle = .rounded
        testRemoteButton.controlSize = .small
        testRemoteButton.target = self
        testRemoteButton.action = #selector(handleTestRemoteClicked)
        testRemoteButton.setContentCompressionResistancePriority(.required, for: .horizontal)

        row2.addArrangedSubview(nameLabel)
        row2.addArrangedSubview(remoteNameField)
        row2.addArrangedSubview(pathLabel)
        row2.addArrangedSubview(remotePathField)
        row2.addArrangedSubview(authorizeGDriveButton)
        row2.addArrangedSubview(testRemoteButton)

        // Row 3: 电源调度开关 + 状态反馈条
        let row3 = NSStackView()
        row3.orientation = .horizontal
        row3.alignment = .centerY
        row3.spacing = 8

        onlyOnACCheckbox.controlSize = .small
        onlyOnACCheckbox.font = NSFont.systemFont(ofSize: 11)
        onlyOnACCheckbox.state = .on
        onlyOnACCheckbox.target = self
        onlyOnACCheckbox.action = #selector(handlePowerPolicyChanged)
        onlyOnACCheckbox.setContentHuggingPriority(.required, for: .horizontal)
        onlyOnACCheckbox.setContentCompressionResistancePriority(.required, for: .horizontal)

        pauseLowBatteryCheckbox.controlSize = .small
        pauseLowBatteryCheckbox.font = NSFont.systemFont(ofSize: 11)
        pauseLowBatteryCheckbox.state = .on
        pauseLowBatteryCheckbox.target = self
        pauseLowBatteryCheckbox.action = #selector(handlePowerPolicyChanged)
        pauseLowBatteryCheckbox.setContentHuggingPriority(.required, for: .horizontal)
        pauseLowBatteryCheckbox.setContentCompressionResistancePriority(.required, for: .horizontal)

        activeTaskBadge.font = NSFont.systemFont(ofSize: 10.5, weight: .semibold)
        activeTaskBadge.alignment = .center
        activeTaskBadge.wantsLayer = true
        activeTaskBadge.layer?.cornerRadius = 5
        activeTaskBadge.layer?.masksToBounds = true
        activeTaskBadge.backgroundColor = NSColor.systemBlue.withAlphaComponent(0.14)
        activeTaskBadge.textColor = .systemBlue
        activeTaskBadge.isHidden = true
        activeTaskBadge.setContentHuggingPriority(.required, for: .horizontal)
        activeTaskBadge.setContentCompressionResistancePriority(.required, for: .horizontal)

        statusBannerLabel.font = NSFont.systemFont(ofSize: 11)
        statusBannerLabel.textColor = .secondaryLabelColor
        statusBannerLabel.usesSingleLineMode = true
        statusBannerLabel.lineBreakMode = .byTruncatingMiddle
        statusBannerLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)
        statusBannerLabel.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)

        row3.addArrangedSubview(onlyOnACCheckbox)
        row3.addArrangedSubview(pauseLowBatteryCheckbox)
        row3.addArrangedSubview(activeTaskBadge)
        row3.addArrangedSubview(statusBannerLabel)

        stack.addArrangedSubview(row1)
        stack.addArrangedSubview(row2)
        stack.addArrangedSubview(row3)

        row1.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        row2.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        row3.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
    }

    private func setupWhitelistBox() {
        configureCardBox(whitelistBox, fillColor: NSColor.windowBackgroundColor)
        whitelistBox.contentViewMargins = NSSize(width: 9, height: 7)

        let container = NSView()
        container.translatesAutoresizingMaskIntoConstraints = false
        embedView(container, in: whitelistBox)

        let titleLabel = NSTextField(labelWithString: "采集与上传分离白名单")
        titleLabel.font = NSFont.systemFont(ofSize: 12, weight: .semibold)
        titleLabel.translatesAutoresizingMaskIntoConstraints = false

        whitelistNoticeLabel.font = NSFont.systemFont(ofSize: 11, weight: .medium)
        whitelistNoticeLabel.textColor = .systemOrange
        whitelistNoticeLabel.usesSingleLineMode = true
        whitelistNoticeLabel.lineBreakMode = .byTruncatingTail
        whitelistNoticeLabel.translatesAutoresizingMaskIntoConstraints = false
        whitelistNoticeLabel.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)

        whitelistScrollView.hasVerticalScroller = true
        whitelistScrollView.borderType = .bezelBorder
        whitelistScrollView.translatesAutoresizingMaskIntoConstraints = false

        let docView = CloudArchiveFlippedView()
        docView.translatesAutoresizingMaskIntoConstraints = false
        whitelistScrollView.documentView = docView

        whitelistStack.orientation = .vertical
        whitelistStack.alignment = .leading
        whitelistStack.spacing = 4
        whitelistStack.translatesAutoresizingMaskIntoConstraints = false
        docView.addSubview(whitelistStack)

        NSLayoutConstraint.activate([
            docView.widthAnchor.constraint(equalTo: whitelistScrollView.contentView.widthAnchor),
            whitelistStack.topAnchor.constraint(equalTo: docView.topAnchor, constant: 4),
            whitelistStack.leadingAnchor.constraint(equalTo: docView.leadingAnchor, constant: 6),
            whitelistStack.trailingAnchor.constraint(equalTo: docView.trailingAnchor, constant: -10),
            whitelistStack.bottomAnchor.constraint(equalTo: docView.bottomAnchor, constant: -4)
        ])

        let actionsRow = NSStackView()
        actionsRow.orientation = .horizontal
        actionsRow.alignment = .centerY
        actionsRow.spacing = 4
        actionsRow.translatesAutoresizingMaskIntoConstraints = false

        for btn in [addProjectButton, addDirButton, removeWhitelistButton] {
            btn.bezelStyle = .rounded
            btn.controlSize = .small
            btn.setContentCompressionResistancePriority(.required, for: .horizontal)
        }
        addProjectButton.target = self
        addProjectButton.action = #selector(handleAddProjectWhitelist)
        addDirButton.target = self
        addDirButton.action = #selector(handleAddDirWhitelist)
        removeWhitelistButton.target = self
        removeWhitelistButton.action = #selector(handleRemoveWhitelist)

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        actionsRow.addArrangedSubview(addProjectButton)
        actionsRow.addArrangedSubview(addDirButton)
        actionsRow.addArrangedSubview(removeWhitelistButton)
        actionsRow.addArrangedSubview(spacer)

        container.addSubview(titleLabel)
        container.addSubview(whitelistNoticeLabel)
        container.addSubview(whitelistScrollView)
        container.addSubview(actionsRow)

        NSLayoutConstraint.activate([
            titleLabel.topAnchor.constraint(equalTo: container.topAnchor),
            titleLabel.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            titleLabel.trailingAnchor.constraint(equalTo: container.trailingAnchor),

            whitelistNoticeLabel.topAnchor.constraint(equalTo: titleLabel.bottomAnchor, constant: 2),
            whitelistNoticeLabel.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            whitelistNoticeLabel.trailingAnchor.constraint(equalTo: container.trailingAnchor),

            whitelistScrollView.topAnchor.constraint(equalTo: whitelistNoticeLabel.bottomAnchor, constant: 5),
            whitelistScrollView.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            whitelistScrollView.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            whitelistScrollView.bottomAnchor.constraint(equalTo: actionsRow.topAnchor, constant: -5),

            actionsRow.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            actionsRow.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            actionsRow.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            actionsRow.heightAnchor.constraint(equalToConstant: 24)
        ])
    }

    private func setupStatsQueueBox() {
        configureCardBox(statsQueueBox, fillColor: NSColor.windowBackgroundColor)
        statsQueueBox.contentViewMargins = NSSize(width: 9, height: 7)

        let container = NSView()
        container.translatesAutoresizingMaskIntoConstraints = false
        embedView(container, in: statsQueueBox)

        let headerRow = NSStackView()
        headerRow.orientation = .horizontal
        headerRow.alignment = .centerY
        headerRow.spacing = 6
        headerRow.translatesAutoresizingMaskIntoConstraints = false

        let titleLabel = NSTextField(labelWithString: "冷热空间与离线队列")
        titleLabel.font = NSFont.systemFont(ofSize: 12, weight: .semibold)
        titleLabel.setContentCompressionResistancePriority(.required, for: .horizontal)

        freedSpaceBadge.font = NSFont.systemFont(ofSize: 10.5, weight: .semibold)
        freedSpaceBadge.alignment = .center
        freedSpaceBadge.wantsLayer = true
        freedSpaceBadge.layer?.cornerRadius = 5
        freedSpaceBadge.layer?.masksToBounds = true
        freedSpaceBadge.usesSingleLineMode = true
        freedSpaceBadge.lineBreakMode = .byTruncatingTail
        freedSpaceBadge.backgroundColor = NSColor.systemGreen.withAlphaComponent(0.14)
        freedSpaceBadge.textColor = .systemGreen
        freedSpaceBadge.setContentHuggingPriority(.required, for: .horizontal)
        freedSpaceBadge.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        headerRow.addArrangedSubview(titleLabel)
        headerRow.addArrangedSubview(spacer)
        headerRow.addArrangedSubview(freedSpaceBadge)

        let statsStack = NSStackView()
        statsStack.orientation = .vertical
        statsStack.alignment = .leading
        statsStack.spacing = 4
        statsStack.translatesAutoresizingMaskIntoConstraints = false

        for lbl in [hotStatsLabel, syncedStatsLabel, coldStatsLabel] {
            lbl.font = NSFont.systemFont(ofSize: 11)
            lbl.usesSingleLineMode = true
            lbl.lineBreakMode = .byTruncatingTail
            lbl.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)
            statsStack.addArrangedSubview(lbl)
            lbl.widthAnchor.constraint(equalTo: statsStack.widthAnchor).isActive = true
        }

        let divider = NSBox()
        divider.boxType = .separator
        divider.translatesAutoresizingMaskIntoConstraints = false

        let targetRow = NSStackView()
        targetRow.orientation = .horizontal
        targetRow.alignment = .centerY
        targetRow.spacing = 8
        targetRow.translatesAutoresizingMaskIntoConstraints = false

        let targetLabel = NSTextField(labelWithString: "同步目标：")
        targetLabel.font = NSFont.systemFont(ofSize: 11, weight: .medium)
        targetLabel.textColor = .secondaryLabelColor
        targetLabel.setContentHuggingPriority(.required, for: .horizontal)

        for cb in [targetBaiduCheckbox, targetQuarkCheckbox, targetGDriveCheckbox] {
            cb.controlSize = .small
            cb.font = NSFont.systemFont(ofSize: 11)
            cb.target = self
            cb.action = #selector(handleSyncTargetsChanged)
            cb.setContentHuggingPriority(.required, for: .horizontal)
        }

        targetRow.addArrangedSubview(targetLabel)
        targetRow.addArrangedSubview(targetBaiduCheckbox)
        targetRow.addArrangedSubview(targetQuarkCheckbox)
        targetRow.addArrangedSubview(targetGDriveCheckbox)

        let queueRow = NSStackView()
        queueRow.orientation = .horizontal
        queueRow.alignment = .centerY
        queueRow.spacing = 6
        queueRow.translatesAutoresizingMaskIntoConstraints = false

        queueBadgeLabel.font = NSFont.systemFont(ofSize: 11, weight: .medium)
        queueBadgeLabel.usesSingleLineMode = true
        queueBadgeLabel.lineBreakMode = .byTruncatingTail
        queueBadgeLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)
        queueBadgeLabel.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)

        syncQueueButton.bezelStyle = .rounded
        syncQueueButton.controlSize = .small
        syncQueueButton.contentTintColor = .controlAccentColor
        syncQueueButton.target = self
        syncQueueButton.action = #selector(handleSyncQueueClicked)
        syncQueueButton.setContentCompressionResistancePriority(.required, for: .horizontal)

        queueRefreshButton.bezelStyle = .rounded
        queueRefreshButton.controlSize = .small
        queueRefreshButton.target = self
        queueRefreshButton.action = #selector(handleRefreshClicked)
        queueRefreshButton.setContentCompressionResistancePriority(.required, for: .horizontal)

        queueRow.addArrangedSubview(queueBadgeLabel)
        queueRow.addArrangedSubview(syncQueueButton)
        queueRow.addArrangedSubview(queueRefreshButton)

        container.addSubview(headerRow)
        container.addSubview(statsStack)
        container.addSubview(divider)
        container.addSubview(targetRow)
        container.addSubview(queueRow)

        NSLayoutConstraint.activate([
            headerRow.topAnchor.constraint(equalTo: container.topAnchor),
            headerRow.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            headerRow.trailingAnchor.constraint(equalTo: container.trailingAnchor),

            statsStack.topAnchor.constraint(equalTo: headerRow.bottomAnchor, constant: 4),
            statsStack.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            statsStack.trailingAnchor.constraint(equalTo: container.trailingAnchor),

            divider.topAnchor.constraint(equalTo: statsStack.bottomAnchor, constant: 5),
            divider.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            divider.trailingAnchor.constraint(equalTo: container.trailingAnchor),

            targetRow.topAnchor.constraint(equalTo: divider.bottomAnchor, constant: 5),
            targetRow.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            targetRow.trailingAnchor.constraint(equalTo: container.trailingAnchor),

            queueRow.topAnchor.constraint(equalTo: targetRow.bottomAnchor, constant: 5),
            queueRow.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            queueRow.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            queueRow.bottomAnchor.constraint(lessThanOrEqualTo: container.bottomAnchor)
        ])
    }

    private func setupArchivesBox() {
        configureCardBox(archivesBox, fillColor: NSColor.windowBackgroundColor)
        archivesBox.contentViewMargins = NSSize(width: 9, height: 7)

        let container = NSView()
        container.translatesAutoresizingMaskIntoConstraints = false
        embedView(container, in: archivesBox)

        // Header row
        let headerRow = NSStackView()
        headerRow.orientation = .horizontal
        headerRow.alignment = .centerY
        headerRow.spacing = 5
        headerRow.translatesAutoresizingMaskIntoConstraints = false

        let titleLabel = NSTextField(labelWithString: "已归档版本")
        titleLabel.font = NSFont.systemFont(ofSize: 12, weight: .semibold)
        titleLabel.setContentHuggingPriority(.required, for: .horizontal)
        titleLabel.setContentCompressionResistancePriority(.required, for: .horizontal)

        archivesCountLabel.font = NSFont.systemFont(ofSize: 11)
        archivesCountLabel.textColor = .secondaryLabelColor
        archivesCountLabel.usesSingleLineMode = true
        archivesCountLabel.lineBreakMode = .byTruncatingTail
        archivesCountLabel.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)

        tierSearchField.font = NSFont.systemFont(ofSize: 11)
        tierSearchField.bezelStyle = .roundedBezel
        tierSearchField.placeholderString = "搜冷/热版本…"
        tierSearchField.usesSingleLineMode = true
        tierSearchField.cell?.isScrollable = true
        tierSearchField.cell?.wraps = false
        tierSearchField.target = self
        tierSearchField.action = #selector(handleTierSearchTriggered)
        tierSearchField.setContentHuggingPriority(.defaultLow, for: .horizontal)
        tierSearchField.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)
        tierSearchField.widthAnchor.constraint(greaterThanOrEqualToConstant: 72).isActive = true

        tierSearchButton.bezelStyle = .rounded
        tierSearchButton.controlSize = .small
        tierSearchButton.target = self
        tierSearchButton.action = #selector(handleTierSearchTriggered)
        tierSearchButton.setContentHuggingPriority(.required, for: .horizontal)
        tierSearchButton.setContentCompressionResistancePriority(.required, for: .horizontal)

        scopeFilterPopup.controlSize = .small
        scopeFilterPopup.addItems(withTitles: ["当前开启归档文件", "全部归档文件版本"])
        scopeFilterPopup.target = self
        scopeFilterPopup.action = #selector(handleScopeFilterChanged)
        scopeFilterPopup.setContentHuggingPriority(.required, for: .horizontal)
        scopeFilterPopup.setContentCompressionResistancePriority(.required, for: .horizontal)

        let filterLabel = NSTextField(labelWithString: "分层：")
        filterLabel.font = NSFont.systemFont(ofSize: 11)
        filterLabel.textColor = .secondaryLabelColor
        filterLabel.setContentHuggingPriority(.required, for: .horizontal)
        filterLabel.setContentCompressionResistancePriority(.required, for: .horizontal)

        tierFilterPopup.controlSize = .small
        tierFilterPopup.addItems(withTitles: ["全部", "热数据(本地)", "双份同步", "纯云端冷数据"])
        tierFilterPopup.target = self
        tierFilterPopup.action = #selector(handleTierFilterChanged)
        tierFilterPopup.setContentHuggingPriority(.required, for: .horizontal)
        tierFilterPopup.setContentCompressionResistancePriority(.required, for: .horizontal)

        headerRow.addArrangedSubview(titleLabel)
        headerRow.addArrangedSubview(archivesCountLabel)
        headerRow.addArrangedSubview(tierSearchField)
        headerRow.addArrangedSubview(tierSearchButton)
        headerRow.addArrangedSubview(scopeFilterPopup)
        headerRow.addArrangedSubview(filterLabel)
        headerRow.addArrangedSubview(tierFilterPopup)

        // Scrollable archive list
        archivesScrollView.hasVerticalScroller = true
        archivesScrollView.borderType = .bezelBorder
        archivesScrollView.translatesAutoresizingMaskIntoConstraints = false

        let docView = CloudArchiveFlippedView()
        docView.translatesAutoresizingMaskIntoConstraints = false
        archivesScrollView.documentView = docView

        archivesListStack.orientation = .vertical
        archivesListStack.alignment = .leading
        archivesListStack.spacing = 5
        archivesListStack.translatesAutoresizingMaskIntoConstraints = false
        docView.addSubview(archivesListStack)

        NSLayoutConstraint.activate([
            docView.widthAnchor.constraint(equalTo: archivesScrollView.contentView.widthAnchor),
            archivesListStack.topAnchor.constraint(equalTo: docView.topAnchor, constant: 6),
            archivesListStack.leadingAnchor.constraint(equalTo: docView.leadingAnchor, constant: 6),
            archivesListStack.trailingAnchor.constraint(equalTo: docView.trailingAnchor, constant: -12),
            archivesListStack.bottomAnchor.constraint(equalTo: docView.bottomAnchor, constant: -6)
        ])

        // Bottom action bar
        let bottomRow = NSStackView()
        bottomRow.orientation = .horizontal
        bottomRow.alignment = .centerY
        bottomRow.spacing = 6
        bottomRow.translatesAutoresizingMaskIntoConstraints = false

        selectedDetailLabel.font = NSFont.systemFont(ofSize: 11)
        selectedDetailLabel.textColor = .secondaryLabelColor
        selectedDetailLabel.usesSingleLineMode = true
        selectedDetailLabel.lineBreakMode = .byTruncatingMiddle
        selectedDetailLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)
        selectedDetailLabel.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)

        for btn in [verifyButton, releaseButton, rehydrateButton, retrieveButton] {
            btn.bezelStyle = .rounded
            btn.controlSize = .small
            btn.setContentCompressionResistancePriority(.required, for: .horizontal)
        }
        verifyButton.target = self
        verifyButton.action = #selector(handleVerifyArchiveClicked)
        releaseButton.target = self
        releaseButton.action = #selector(handleReleaseLocalCopyClicked)
        rehydrateButton.target = self
        rehydrateButton.action = #selector(handleRehydrateToLocalClicked)
        retrieveButton.target = self
        retrieveButton.action = #selector(handleRetrieveCloudVersionClicked)
        retrieveButton.contentTintColor = .controlAccentColor

        bottomRow.addArrangedSubview(selectedDetailLabel)
        bottomRow.addArrangedSubview(releaseButton)
        bottomRow.addArrangedSubview(rehydrateButton)
        bottomRow.addArrangedSubview(retrieveButton)

        container.addSubview(headerRow)
        container.addSubview(archivesScrollView)
        container.addSubview(bottomRow)

        NSLayoutConstraint.activate([
            headerRow.topAnchor.constraint(equalTo: container.topAnchor),
            headerRow.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            headerRow.trailingAnchor.constraint(equalTo: container.trailingAnchor),

            archivesScrollView.topAnchor.constraint(equalTo: headerRow.bottomAnchor, constant: 6),
            archivesScrollView.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            archivesScrollView.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            archivesScrollView.bottomAnchor.constraint(equalTo: bottomRow.topAnchor, constant: -6),

            bottomRow.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            bottomRow.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            bottomRow.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            bottomRow.heightAnchor.constraint(equalToConstant: 24)
        ])
    }

    // MARK: - 渲染逻辑

    private func renderAll() {
        renderTopControl()
        renderWhitelist()
        renderStatsAndQueue()
        renderArchivesList()
        renderActionBar()
    }

    private func renderTopControl() {
        enableSwitch.state = cloudConfig.enabled ? .on : .off

        adapterPopup.removeAllItems()
        let effectiveAdapters = adapters.isEmpty ? CloudAdapterInfo.defaultAdapters() : adapters
        var selectedIdx = 0
        for (idx, item) in effectiveAdapters.enumerated() {
            adapterPopup.addItem(withTitle: item.name)
            if item.id == cloudConfig.provider {
                selectedIdx = idx
            }
        }
        if adapterPopup.numberOfItems > 0 {
            adapterPopup.selectItem(at: selectedIdx)
        }

        remoteNameField.stringValue = cloudConfig.remoteName
        remotePathField.stringValue = cloudConfig.remotePath
        onlyOnACCheckbox.state = cloudConfig.onlyOnACPower ? .on : .off
        pauseLowBatteryCheckbox.state = cloudConfig.pauseOnLowBattery ? .on : .off

        if cloudConfig.provider == "baidu" {
            authorizeGDriveButton.title = "一键授权百度网盘"
            authorizeGDriveButton.isEnabled = true
        } else if cloudConfig.provider == "quark" {
            authorizeGDriveButton.title = "配置夸克 Cookie"
            authorizeGDriveButton.isEnabled = true
        } else if cloudConfig.provider == "gdrive_rclone" {
            authorizeGDriveButton.title = "一键授权 Google Drive"
            authorizeGDriveButton.isEnabled = true
        } else {
            authorizeGDriveButton.title = "一键授权网盘"
            authorizeGDriveButton.isEnabled = false
        }

        renderPowerBadge()
    }

    private func renderPowerBadge() {
        let badgeText = "  \(powerStatus.displayBadgeText)  "
        powerBadge.stringValue = badgeText
        if !powerStatus.ok {
            powerBadge.backgroundColor = NSColor.systemGray.withAlphaComponent(0.18)
            powerBadge.textColor = .secondaryLabelColor
        } else if powerStatus.onACPower {
            powerBadge.backgroundColor = NSColor.systemGreen.withAlphaComponent(0.16)
            powerBadge.textColor = .systemGreen
        } else if powerStatus.batteryPercent >= 0 && powerStatus.batteryPercent <= cloudConfig.lowBatteryThreshold {
            powerBadge.backgroundColor = NSColor.systemRed.withAlphaComponent(0.16)
            powerBadge.textColor = .systemRed
        } else {
            powerBadge.backgroundColor = NSColor.systemOrange.withAlphaComponent(0.16)
            powerBadge.textColor = .systemOrange
        }
    }

    private func renderWhitelist() {
        clearStack(whitelistStack)
        let entries: [(kind: String, value: String)] =
            cloudConfig.allowedUploadProjects.map { ("project", $0) } +
            cloudConfig.allowedUploadDirs.map { ("dir", $0) }

        if entries.isEmpty {
            let emptyLabel = NSTextField(labelWithString: "白名单为空（0 项目 / 0 目录）— 绝不外传")
            emptyLabel.font = NSFont.systemFont(ofSize: 11)
            emptyLabel.textColor = .secondaryLabelColor
            emptyLabel.usesSingleLineMode = true
            emptyLabel.lineBreakMode = .byTruncatingTail
            emptyLabel.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)
            whitelistStack.addArrangedSubview(emptyLabel)
            emptyLabel.widthAnchor.constraint(equalTo: whitelistStack.widthAnchor).isActive = true
            removeWhitelistButton.isEnabled = false
            return
        }

        for entry in entries {
            let tag = entry.kind == "project" ? "[项目]" : "[目录]"
            let title = "\(tag) \(entry.value)"
            let btn = NSButton(title: title, target: self, action: #selector(handleWhitelistItemSelected(_:)))
            btn.bezelStyle = .rounded
            btn.controlSize = .small
            btn.alignment = .left
            btn.lineBreakMode = .byTruncatingMiddle
            btn.identifier = NSUserInterfaceItemIdentifier("\(entry.kind)::\(entry.value)")
            btn.toolTip = title
            btn.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)
            let isSelected = (selectedWhitelistEntry?.kind == entry.kind && selectedWhitelistEntry?.value == entry.value)
            btn.contentTintColor = isSelected ? .controlAccentColor : nil
            whitelistStack.addArrangedSubview(btn)
            btn.widthAnchor.constraint(equalTo: whitelistStack.widthAnchor).isActive = true
        }
        removeWhitelistButton.isEnabled = (selectedWhitelistEntry != nil)
    }

    private func renderStatsAndQueue() {
        hotStatsLabel.stringValue = "热数据(仅本地)：\(tierSummary.hotLocal.files) 文件 / \(tierSummary.hotLocal.versions) 版（\(CloudArchiveItem.formatBytes(tierSummary.hotLocal.bytes))）"
        syncedStatsLabel.stringValue = "双份同步(本地+云端)：\(tierSummary.syncedBoth.files) 文件 / \(tierSummary.syncedBoth.versions) 版（\(CloudArchiveItem.formatBytes(tierSummary.syncedBoth.bytes))）"
        coldStatsLabel.stringValue = "纯云端冷数据：\(tierSummary.coldCloud.files) 文件 / \(tierSummary.coldCloud.versions) 版（\(CloudArchiveItem.formatBytes(tierSummary.coldCloud.bytes))）"
        freedSpaceBadge.stringValue = "  已释放：\(CloudArchiveItem.formatBytes(tierSummary.freedBytes))  "

        queueBadgeLabel.stringValue = "离线待上传队列：\(queuePendingCount) 项"
        queueBadgeLabel.textColor = queuePendingCount > 0 ? .systemOrange : .secondaryLabelColor

        let effectiveTargets = cloudConfig.syncTargets.isEmpty ? [cloudConfig.provider] : cloudConfig.syncTargets
        targetBaiduCheckbox.state = effectiveTargets.contains("baidu") ? .on : .off
        targetQuarkCheckbox.state = effectiveTargets.contains("quark") ? .on : .off
        targetGDriveCheckbox.state = effectiveTargets.contains("gdrive_rclone") ? .on : .off
    }

    private func renderArchivesList() {
        clearStack(archivesListStack)
        let filtered = filteredArchives()
        archivesCountLabel.stringValue = "共 \(filtered.count) 条版本记录"

        if filtered.isEmpty {
            let emptyLabel = NSTextField(labelWithString: "暂无已归档版本（启用云归档并配置白名单后，队列同步完成将在此展示）")
            emptyLabel.font = NSFont.systemFont(ofSize: 11.5)
            emptyLabel.textColor = .secondaryLabelColor
            emptyLabel.usesSingleLineMode = true
            emptyLabel.lineBreakMode = .byTruncatingTail
            emptyLabel.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)
            archivesListStack.addArrangedSubview(emptyLabel)
            emptyLabel.widthAnchor.constraint(equalTo: archivesListStack.widthAnchor).isActive = true
            return
        }

        for item in filtered {
            let rowBtn = makeArchiveRowButton(item: item)
            archivesListStack.addArrangedSubview(rowBtn)
            rowBtn.widthAnchor.constraint(equalTo: archivesListStack.widthAnchor).isActive = true
        }
    }

    private func makeArchiveRowButton(item: CloudArchiveItem) -> NSButton {
        let verifyTag = item.verified ? "已校验" : "未校验"
        let snapText = item.shortSnapshotId
        let provs = item.remoteProviders.isEmpty ? [item.remoteProvider] : item.remoteProviders
        let providerLabel: String
        if provs.count > 1 {
            let shortNames = provs.map { p -> String in
                switch p {
                case "baidu": return "百度"
                case "quark": return "夸克"
                case "gdrive_rclone": return "GDrive"
                case "local_rclone": return "本机"
                default: return p
                }
            }
            providerLabel = shortNames.joined(separator: " + ")
        } else {
            switch provs.first ?? item.remoteProvider {
            case "baidu": providerLabel = "百度网盘"
            case "quark": providerLabel = "夸克网盘"
            case "gdrive_rclone": providerLabel = "Google Drive"
            case "local_rclone": providerLabel = "本机Rclone"
            default: providerLabel = provs.joined(separator: "+")
            }
        }
        let title = "\(item.fileName) · V\(item.versionNumber) · [\(providerLabel)] · [\(item.displayTierLabel)] · 快照 \(snapText) · \(verifyTag) · \(item.formattedSize)"
        let btn = NSButton(title: title, target: self, action: #selector(handleArchiveRowClicked(_:)))
        btn.identifier = NSUserInterfaceItemIdentifier(item.versionId)
        btn.bezelStyle = .rounded
        btn.controlSize = .small
        btn.alignment = .left
        btn.lineBreakMode = .byTruncatingMiddle
        btn.font = NSFont.systemFont(ofSize: 11.5)
        btn.toolTip = "\(item.filePath)\n项目：\(item.project)\n分层：\(item.displayTierLabel)\n云端快照：\(item.cloudSnapshotId ?? "-")\n校验状态：\(verifyTag)"
        btn.setContentCompressionResistancePriority(.fittingSizeCompression, for: .horizontal)
        btn.heightAnchor.constraint(greaterThanOrEqualToConstant: 26).isActive = true

        if item.versionId == selectedVersionId {
            btn.contentTintColor = .controlAccentColor
        } else if item.storageTier == "cold_cloud" {
            btn.contentTintColor = .systemBlue
        } else if !item.verified && item.cloudSnapshotId != nil {
            btn.contentTintColor = .systemOrange
        }
        return btn
    }

    private func renderActionBar() {
        guard let selected = selectedArchiveItem() else {
            selectedDetailLabel.stringValue = "请选择归档版本以校验、释放或同步取回"
            verifyButton.isEnabled = false
            releaseButton.isEnabled = false
            rehydrateButton.isEnabled = false
            retrieveButton.isEnabled = false
            return
        }

        let verifyDesc = selected.verified ? "已通过校验" : "未校验(禁止释放)"
        selectedDetailLabel.stringValue = "已选：\(selected.fileName) V\(selected.versionNumber) · \(verifyDesc)"
        verifyButton.isEnabled = selected.canRetrieveFromCloud
        // 硬规则：未校验坚决禁用「安全释放本地热副本」
        releaseButton.isEnabled = selected.canSafelyReleaseLocalCopy
        rehydrateButton.isEnabled = (selected.storageTier == "cold_cloud" && selected.canRetrieveFromCloud)
        retrieveButton.isEnabled = selected.canRetrieveFromCloud
    }

    private func filteredArchives() -> [CloudArchiveItem] {
        var result = archives
        if activeScopeFilter == "current" {
            let dirs = cloudConfig.allowedUploadDirs.map { $0.hasSuffix("/") ? $0 : ($0 + "/") }
            let exactDirs = Set(cloudConfig.allowedUploadDirs)
            let projects = Set(cloudConfig.allowedUploadProjects)
            if !dirs.isEmpty || !projects.isEmpty {
                result = result.filter { item in
                    if projects.contains(item.project) { return true }
                    if exactDirs.contains(item.filePath) { return true }
                    return dirs.contains { item.filePath.hasPrefix($0) }
                }
            }
        }
        if activeTierFilter != "all" {
            result = result.filter { $0.storageTier == activeTierFilter }
        }
        return result
    }

    @objc private func handleScopeFilterChanged() {
        activeScopeFilter = (scopeFilterPopup.indexOfSelectedItem == 0) ? "current" : "all"
        if let sel = selectedVersionId,
           !filteredArchives().contains(where: { $0.versionId == sel }) {
            selectedVersionId = filteredArchives().first?.versionId
        }
        renderArchivesList()
        renderActionBar()
    }

    private func selectedArchiveItem() -> CloudArchiveItem? {
        guard let selectedVersionId else { return nil }
        return archives.first(where: { $0.versionId == selectedVersionId })
    }

    private func collectConfigFromUI() -> CloudArchiveConfig {
        let effectiveAdapters = adapters.isEmpty ? CloudAdapterInfo.defaultAdapters() : adapters
        let idx = max(0, adapterPopup.indexOfSelectedItem)
        let providerId = idx < effectiveAdapters.count ? effectiveAdapters[idx].id : "gdrive_rclone"
        var cfg = cloudConfig
        cfg.enabled = (enableSwitch.state == .on)
        cfg.provider = providerId
        cfg.remoteName = remoteNameField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        cfg.remotePath = remotePathField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        cfg.onlyOnACPower = (onlyOnACCheckbox.state == .on)
        cfg.pauseOnLowBattery = (pauseLowBatteryCheckbox.state == .on)
        var targets: [String] = []
        if targetBaiduCheckbox.state == .on { targets.append("baidu") }
        if targetQuarkCheckbox.state == .on { targets.append("quark") }
        if targetGDriveCheckbox.state == .on { targets.append("gdrive_rclone") }
        cfg.syncTargets = targets
        return cfg
    }

    @objc private func handleSyncTargetsChanged() {
        var targets: [String] = []
        if targetBaiduCheckbox.state == .on { targets.append("baidu") }
        if targetQuarkCheckbox.state == .on { targets.append("quark") }
        if targetGDriveCheckbox.state == .on { targets.append("gdrive_rclone") }
        if targets.isEmpty {
            // 至少保留当前主网盘勾选
            if cloudConfig.provider == "gdrive_rclone" {
                targetGDriveCheckbox.state = .on
                targets = ["gdrive_rclone"]
            } else if cloudConfig.provider == "quark" {
                targetQuarkCheckbox.state = .on
                targets = ["quark"]
            } else {
                targetBaiduCheckbox.state = .on
                targets = ["baidu"]
            }
        }
        cloudConfig.syncTargets = targets
        let names = targets.map { t -> String in
            switch t {
            case "baidu": return "百度网盘"
            case "quark": return "夸克网盘"
            case "gdrive_rclone": return "Google Drive"
            default: return t
            }
        }
        let hint = targets.count >= 2
            ? "已开启多云冗余同步（\(names.joined(separator: " + "))），点「立即执行队列同步」将自动补齐多份加密备份。"
            : "已将同步目标设为「\(names.first ?? "百度网盘")」并自动保存。"
        autoSaveConfig(successHint: hint)
    }

    private func setStatusBanner(_ text: String, color: NSColor) {
        statusBannerLabel.stringValue = text
        statusBannerLabel.textColor = color
    }

    private func beginBackgroundTask(key: String, label: String) {
        activeBackgroundTasks[key] = label
        renderActiveTaskBadge()
    }

    private func endBackgroundTask(key: String) {
        activeBackgroundTasks.removeValue(forKey: key)
        renderActiveTaskBadge()
    }

    private func renderActiveTaskBadge() {
        if activeBackgroundTasks.isEmpty {
            activeTaskBadge.isHidden = true
            activeTaskBadge.stringValue = ""
            return
        }
        let labels = activeBackgroundTasks.keys.sorted().compactMap { activeBackgroundTasks[$0] }
        let summary = labels.count == 1 ? labels[0] : "\(labels[0]) 等 \(labels.count) 项"
        activeTaskBadge.stringValue = "  ⏳ \(summary)  "
        activeTaskBadge.isHidden = false
    }

    // MARK: - 交互事件

    @objc private func handleEnableSwitchChanged() {
        cloudConfig.enabled = (enableSwitch.state == .on)
        autoSaveConfig(successHint: cloudConfig.enabled
            ? "已启用云归档并自动保存（未入白名单数据绝不外传）。"
            : "已关闭云归档并自动保存。")
    }

    @objc private func handlePowerPolicyChanged() {
        autoSaveConfig(successHint: "电源调度策略已自动保存。")
    }

    @objc private func handleConfigFieldEdited() {
        autoSaveConfig(successHint: "远端配置已自动保存。")
    }

    @objc private func handleAdapterChanged() {
        let effectiveAdapters = adapters.isEmpty ? CloudAdapterInfo.defaultAdapters() : adapters
        let idx = max(0, adapterPopup.indexOfSelectedItem)
        guard idx < effectiveAdapters.count else { return }
        let selected = effectiveAdapters[idx]
        cloudConfig.provider = selected.id
        hasWarmedCloudProxy = false
        if selected.id == "baidu" {
            let curName = remoteNameField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if curName.isEmpty || curName == "gdrive" || curName == "local_archive" || curName == "quark" {
                cloudConfig.remoteName = "baidu"
                remoteNameField.stringValue = "baidu"
            }
            let curPath = remotePathField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if curPath.isEmpty || curPath == "PersonalDigitalMemory/restic_repo" || curPath == "/PersonalDigitalMemory/restic_repo" {
                cloudConfig.remotePath = "/apps/个人数字记忆/restic_repo"
                remotePathField.stringValue = "/apps/个人数字记忆/restic_repo"
            }
        } else if selected.id == "quark" {
            let curName = remoteNameField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if curName.isEmpty || curName == "gdrive" || curName == "baidu" || curName == "local_archive" {
                cloudConfig.remoteName = "quark"
                remoteNameField.stringValue = "quark"
            }
            let curPath = remotePathField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if curPath.isEmpty || curPath.hasPrefix("/apps/") || curPath == "PersonalDigitalMemory/restic_repo" {
                cloudConfig.remotePath = "/PersonalDigitalMemory/restic_repo"
                remotePathField.stringValue = "/PersonalDigitalMemory/restic_repo"
            }
        } else if selected.id == "gdrive_rclone" {
            let curName = remoteNameField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if curName.isEmpty || curName == "baidu" || curName == "quark" {
                cloudConfig.remoteName = "gdrive"
                remoteNameField.stringValue = "gdrive"
            }
            let curPath = remotePathField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if curPath.isEmpty || curPath.hasPrefix("/apps/") || curPath == "/PersonalDigitalMemory/restic_repo" {
                cloudConfig.remotePath = "PersonalDigitalMemory/restic_repo"
                remotePathField.stringValue = "PersonalDigitalMemory/restic_repo"
            }
        }
        renderTopControl()
        if !selected.supported {
            autoSaveConfig(successHint: "「\(selected.name)」为架构预留适配器，当前可使用百度网盘、Google Drive 或本机 Rclone 演练仓库。")
        } else {
            autoSaveConfig(successHint: "已切换至「\(selected.name)」并自动保存。")
        }
    }

    @objc private func handleRefreshClicked() {
        setStatusBanner("正在极速刷新云归档状态、队列与冷热统计…", color: .secondaryLabelColor)
        reloadFromBackend(userInitiatedRefresh: true)
    }

    private func autoSaveConfig(successHint: String? = nil) {
        let cfg = collectConfigFromUI()
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.saveCloudArchiveConfig(cfg)
            DispatchQueue.main.async {
                guard let self else { return }
                if resp.ok {
                    self.cloudConfig = resp.config
                    self.renderAll()
                    self.setStatusBanner(successHint ?? (resp.message.isEmpty ? "配置与白名单已自动保存。" : resp.message), color: .systemGreen)
                    self.onCloudArchiveMutated?()
                } else {
                    self.setStatusBanner("自动保存失败：\(resp.error ?? "后端未返回有效结果")", color: .systemRed)
                }
            }
        }
    }

    @objc private func handleAuthorizeGDriveClicked() {
        let curProvider = collectConfigFromUI().provider
        if curProvider == "baidu" {
            handleAuthorizeBaiduClicked()
            return
        }
        if curProvider == "quark" {
            handleConfigureQuarkClicked()
            return
        }
        let remoteName = remoteNameField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? "gdrive"
            : remoteNameField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)

        let alert = NSAlert()
        alert.messageText = "一键授权 Google Drive（\(remoteName)）"
        alert.informativeText = """
        点击「打开浏览器授权」后，将自动调用本机 Rclone 打开系统浏览器，以最小权限（drive.file）授权 Google Drive。

        💡 提示：如果浏览器出现 Google 错误 403（rate_limit_exceeded），说明 Rclone 公共应用当前全球限流。你可以在下方填入自己在 Google Cloud Console 免费创建的 OAuth Client ID 和 Client Secret（桌面应用类型），即可独享额度、100% 绕过限流；平时留空即可直接授权。
        """
        alert.addButton(withTitle: "打开浏览器授权")
        alert.addButton(withTitle: "取消")

        let accessory = NSView(frame: NSRect(x: 0, y: 0, width: 380, height: 64))
        let idField = NSTextField(frame: NSRect(x: 0, y: 36, width: 380, height: 24))
        idField.placeholderString = "可选：自定义 Google OAuth Client ID（遇到 403 限流时填写）"
        let secretField = NSSecureTextField(frame: NSRect(x: 0, y: 4, width: 380, height: 24))
        secretField.placeholderString = "可选：自定义 Google OAuth Client Secret"
        accessory.addSubview(idField)
        accessory.addSubview(secretField)
        alert.accessoryView = accessory

        guard alert.runModal() == .alertFirstButtonReturn else { return }

        let clientId = idField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let clientSecret = secretField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)

        let rcloneCandidates = [
            Bundle.main.resourceURL?.appendingPathComponent("bin/rclone").path ?? "",
            (NSHomeDirectory() as NSString).appendingPathComponent("Desktop/毕设/备份实验/bin/rclone"),
            "/opt/homebrew/bin/rclone",
            "/usr/local/bin/rclone"
        ]
        let rcloneBin = rcloneCandidates.first { FileManager.default.isExecutableFile(atPath: $0) } ?? "/usr/bin/env"

        authorizeGDriveButton.isEnabled = false
        setStatusBanner("正在拉起浏览器进行 Google Drive 授权（\(remoteName)），请在浏览器中完成登录…", color: .systemBlue)

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            func runRclone(_ subArgs: [String], timeoutSec: TimeInterval) -> (Int32, String, String) {
                let proc = Process()
                proc.executableURL = URL(fileURLWithPath: rcloneBin)
                var args: [String] = []
                if rcloneBin == "/usr/bin/env" {
                    args.append("rclone")
                }
                args.append(contentsOf: subArgs)
                proc.arguments = args

                let outPipe = Pipe()
                let errPipe = Pipe()
                proc.standardOutput = outPipe
                proc.standardError = errPipe

                var outData = Data()
                var errData = Data()
                let g = DispatchGroup()
                let sem = DispatchSemaphore(value: 0)
                proc.terminationHandler = { _ in sem.signal() }

                do {
                    try proc.run()
                } catch {
                    return (-1, "", error.localizedDescription)
                }

                g.enter()
                DispatchQueue.global().async {
                    outData = outPipe.fileHandleForReading.readDataToEndOfFile()
                    g.leave()
                }
                g.enter()
                DispatchQueue.global().async {
                    errData = errPipe.fileHandleForReading.readDataToEndOfFile()
                    g.leave()
                }

                if sem.wait(timeout: .now() + timeoutSec) == .timedOut {
                    proc.terminate()
                    _ = g.wait(timeout: .now() + 1.0)
                    return (-2, "", "timeout")
                }
                _ = g.wait(timeout: .now() + 2.0)
                let outStr = String(data: outData, encoding: .utf8) ?? ""
                let errStr = String(data: errData, encoding: .utf8) ?? ""
                return (proc.terminationStatus, outStr, errStr)
            }

            // 启动前先清理可能残留占着 53682 回调端口的旧 rclone authorize 进程
            let cleanProc = Process()
            cleanProc.executableURL = URL(fileURLWithPath: "/usr/bin/pkill")
            cleanProc.arguments = ["-f", "rclone authorize"]
            try? cleanProc.run()
            cleanProc.waitUntilExit()

            // 第一步：调用官方标准 rclone authorize drive [client_id client_secret] 弹浏览器拿 OAuth Token
            var authArgs = ["authorize", "drive"]
            if !clientId.isEmpty && !clientSecret.isEmpty {
                authArgs.append(contentsOf: [clientId, clientSecret])
            }
            let (authCode, authOut, authErr) = runRclone(authArgs, timeoutSec: 180.0)
            if authCode == -2 {
                DispatchQueue.main.async {
                    self?.authorizeGDriveButton.isEnabled = true
                    self?.setStatusBanner("Google Drive 浏览器授权超时（超过 3 分钟未完成），可重新点击授权。", color: .systemOrange)
                }
                return
            }

            // 兼容提取明文 JSON（{"access_token":...}）或 Paste 区块中的 Token
            let combined = authOut + "\n" + authErr
            var tokenJson = ""
            if let startRange = combined.range(of: "{\"access_token\":"),
               let endIdx = combined[startRange.lowerBound...].firstIndex(of: "}") {
                tokenJson = String(combined[startRange.lowerBound...endIdx])
            } else if let s = combined.range(of: "--->"),
                      let e = combined.range(of: "<---End paste", range: s.upperBound..<combined.endIndex) {
                let rawBlock = combined[s.upperBound..<e.lowerBound].trimmingCharacters(in: .whitespacesAndNewlines)
                if rawBlock.hasPrefix("{") {
                    tokenJson = rawBlock
                } else if let decoded = Data(base64Encoded: rawBlock),
                          let decodedStr = String(data: decoded, encoding: .utf8),
                          decodedStr.contains("access_token") {
                    tokenJson = decodedStr.trimmingCharacters(in: .whitespacesAndNewlines)
                }
            }

            guard authCode == 0, !tokenJson.isEmpty else {
                let detail = (authErr.isEmpty ? authOut : authErr).trimmingCharacters(in: .whitespacesAndNewlines)
                DispatchQueue.main.async {
                    self?.authorizeGDriveButton.isEnabled = true
                    let hint = detail.contains("rate_limit") || detail.contains("403")
                        ? "遇到 Google 403 限流：请重新点击「一键授权 Google Drive」并填入自建 OAuth Client ID/Secret。"
                        : "授权未完成：\(detail.isEmpty ? "未获取到 OAuth Token" : String(detail.prefix(160)))"
                    self?.setStatusBanner(hint, color: .systemOrange)
                }
                return
            }

            // 第二步：完全非交互写入 rclone.conf（包含 token、scope、client_id、client_secret）
            var createArgs = [
                "config", "create", remoteName, "drive",
                "scope", "drive.file",
                "token", tokenJson,
                "--non-interactive"
            ]
            if !clientId.isEmpty {
                createArgs.append(contentsOf: ["client_id", clientId])
            }
            if !clientSecret.isEmpty {
                createArgs.append(contentsOf: ["client_secret", clientSecret])
            }
            let (createCode, createOut, createErr) = runRclone(createArgs, timeoutSec: 20.0)

            DispatchQueue.main.async {
                guard let self else { return }
                self.authorizeGDriveButton.isEnabled = true
                if createCode == 0 {
                    if let idx = self.adapters.firstIndex(where: { $0.id == "gdrive_rclone" }) {
                        self.adapterPopup.selectItem(at: idx)
                    }
                    self.remoteNameField.stringValue = remoteName
                    self.setStatusBanner("Google Drive（\(remoteName)）授权与 Token 写入成功！正在自动验证真实连通性…", color: .systemGreen)
                    self.handleTestRemoteClicked()
                } else {
                    let detail = (createErr.isEmpty ? createOut : createErr).trimmingCharacters(in: .whitespacesAndNewlines)
                    self.setStatusBanner("写入 Rclone 配置失败：\(String(detail.prefix(160)))", color: .systemRed)
                }
            }
        }
    }

    private func handleAuthorizeBaiduClicked() {
        let backend = PythonBridgeBackend(config: bridgeConfig)
        let status = backend.getBaiduOAuthStatus()

        let alert = NSAlert()
        alert.messageText = "一键授权百度网盘（开放平台 OAuth 2.0）"
        let credHint = status.hasAppCredentials
            ? "✅ 检测到本机已保存开放平台 AppKey（\(status.appKeyPreview)），下方留空直接点「打开浏览器授权」即可扫码登录。"
            : "请填入你在百度网盘开放平台创建的个人应用 AppKey 与 SecretKey（回调地址需配置为 http://127.0.0.1:18767/callback）。"
        alert.informativeText = """
        \(credHint)

        • 授权后仅读写专属目录 /apps/个人数字记忆，文件经 Restic 端到端加密后上传；
        • 凭据仅保存在本机 0600 独立文件，绝不写入 SQLite 或上传至第三方服务器。
        """
        alert.addButton(withTitle: "打开浏览器授权")
        alert.addButton(withTitle: "取消")

        let accessory = NSView(frame: NSRect(x: 0, y: 0, width: 380, height: 64))
        let akField = NSTextField(frame: NSRect(x: 0, y: 36, width: 380, height: 24))
        akField.placeholderString = status.hasAppCredentials
            ? "可选：更换百度开放平台 AppKey（留空沿用已保存凭证）"
            : "必填：百度网盘开放平台 AppKey"
        let skField = NSSecureTextField(frame: NSRect(x: 0, y: 4, width: 380, height: 24))
        skField.placeholderString = status.hasAppCredentials
            ? "可选：更换百度开放平台 SecretKey（留空沿用已保存凭证）"
            : "必填：百度网盘开放平台 SecretKey"
        accessory.addSubview(akField)
        accessory.addSubview(skField)
        alert.accessoryView = accessory

        guard alert.runModal() == .alertFirstButtonReturn else { return }

        let appKey = akField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let secretKey = skField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        if !status.hasAppCredentials && (appKey.isEmpty || secretKey.isEmpty) {
            setStatusBanner("请先填入百度网盘开放平台的 AppKey 和 SecretKey。", color: .systemOrange)
            return
        }

        authorizeGDriveButton.isEnabled = false
        setStatusBanner("正在打开浏览器进行百度网盘 OAuth 授权，请在浏览器中点击同意授权…", color: .systemBlue)

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.authorizeBaiduNetdisk(
                appKey: appKey.isEmpty ? nil : appKey,
                secretKey: secretKey.isEmpty ? nil : secretKey
            )
            DispatchQueue.main.async {
                guard let self else { return }
                self.authorizeGDriveButton.isEnabled = true
                if resp.ok {
                    self.setStatusBanner(resp.message.isEmpty ? "百度网盘授权成功！正在验证连通性…" : resp.message, color: .systemGreen)
                    self.handleTestRemoteClicked()
                } else {
                    let msg = resp.error ?? (resp.message.isEmpty ? "百度网盘授权未完成" : resp.message)
                    self.setStatusBanner("百度网盘授权失败：\(msg)", color: .systemRed)
                }
            }
        }
    }

    private func handleConfigureQuarkClicked() {
        let backend = PythonBridgeBackend(config: bridgeConfig)
        let status = backend.getQuarkAuthStatus()

        let alert = NSAlert()
        alert.messageText = "配置夸克网盘 Cookie（国内直连）"
        let currentHint = status.authorized
            ? "✅ 当前已配置夸克账号（\(status.nickname.isEmpty ? "已保存 Cookie" : status.nickname)），如需更换或续期可在下方粘贴新 Cookie。"
            : "在浏览器打开 pan.quark.cn 登录后，按 F12 → 网络(Network) 任选一条请求，复制请求头中的 Cookie 粘贴到下方即可。"
        alert.informativeText = """
        \(currentHint)

        • 仅读写远端目录（默认 /PersonalDigitalMemory/restic_repo），全部快照先经 Restic 端到端加密后上传；
        • Cookie 仅存于本机 0600 独立文件（quark_auth.json），绝不写入 SQLite 或上传至第三方服务器。
        """
        alert.addButton(withTitle: "保存并校验连通性")
        alert.addButton(withTitle: "打开夸克网盘网页")
        alert.addButton(withTitle: "取消")

        let accessory = NSView(frame: NSRect(x: 0, y: 0, width: 420, height: 68))
        let cookieField = NSSecureTextField(frame: NSRect(x: 0, y: 12, width: 420, height: 48))
        cookieField.placeholderString = "粘贴 pan.quark.cn 完整 Cookie（含 __pus / __puus）"
        accessory.addSubview(cookieField)
        alert.accessoryView = accessory

        let response = alert.runModal()
        if response == .alertSecondButtonReturn {
            if let url = URL(string: "https://pan.quark.cn/") {
                NSWorkspace.shared.open(url)
            }
            return
        }
        guard response == .alertFirstButtonReturn else { return }

        let cookie = cookieField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        if cookie.isEmpty {
            setStatusBanner("Cookie 不能为空，请先从浏览器复制 pan.quark.cn 的 Cookie。", color: .systemOrange)
            return
        }

        authorizeGDriveButton.isEnabled = false
        setStatusBanner("正在保存并校验夸克网盘 Cookie…", color: .systemBlue)

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.configureQuarkNetdisk(cookie: cookie, verify: true)
            DispatchQueue.main.async {
                guard let self else { return }
                self.authorizeGDriveButton.isEnabled = true
                if resp.ok {
                    self.setStatusBanner(resp.message.isEmpty ? "夸克网盘 Cookie 校验通过！" : resp.message, color: .systemGreen)
                    self.handleTestRemoteClicked()
                } else {
                    let msg = resp.error ?? (resp.message.isEmpty ? "夸克网盘 Cookie 校验失败" : resp.message)
                    self.setStatusBanner("夸克网盘授权失败：\(msg)", color: .systemRed)
                }
            }
        }
    }

    @objc private func handleTestRemoteClicked() {
        let cfg = collectConfigFromUI()
        let backend = PythonBridgeBackend(config: bridgeConfig)
        setStatusBanner("正在测试远端连接（\(cfg.provider) · \(cfg.remoteName):\(cfg.remotePath)）…", color: .secondaryLabelColor)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.testCloudRemote(
                provider: cfg.provider,
                remoteName: cfg.remoteName,
                remotePath: cfg.remotePath
            )
            DispatchQueue.main.async {
                guard let self else { return }
                if resp.ok && resp.connected {
                    self.setStatusBanner(resp.message.isEmpty ? "远端连接正常，可安全执行归档与按需取回。" : resp.message, color: .systemGreen)
                } else {
                    let msg = resp.error ?? (resp.message.isEmpty ? "远端连接测试未通过" : resp.message)
                    self.setStatusBanner("远端连接失败：\(msg)", color: .systemOrange)
                }
            }
        }
    }

    @objc private func handleAddProjectWhitelist() {
        let alert = NSAlert()
        alert.messageText = "添加允许上传的项目名称"
        alert.informativeText = "仅勾选/添加的项目允许上传云端，未添加项目绝不外传。"
        alert.addButton(withTitle: "添加")
        alert.addButton(withTitle: "取消")
        let input = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        input.placeholderString = "例如：土卫六毕设"
        alert.accessoryView = input
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let proj = input.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !proj.isEmpty else { return }
        if !cloudConfig.allowedUploadProjects.contains(proj) {
            cloudConfig.allowedUploadProjects.append(proj)
            renderWhitelist()
            autoSaveConfig(successHint: "已添加项目「\(proj)」至白名单并自动保存。")
        }
    }

    @objc private func handleAddDirWhitelist() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.prompt = "加入上传白名单"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        let dirPath = url.path
        if !cloudConfig.allowedUploadDirs.contains(dirPath) {
            cloudConfig.allowedUploadDirs.append(dirPath)
            renderWhitelist()
            autoSaveConfig(successHint: "已添加目录至上传白名单并自动保存。")
        }
    }

    @objc private func handleWhitelistItemSelected(_ sender: NSButton) {
        guard let raw = sender.identifier?.rawValue else { return }
        let parts = raw.components(separatedBy: "::")
        guard parts.count == 2 else { return }
        selectedWhitelistEntry = (parts[0], parts[1])
        renderWhitelist()
    }

    @objc private func handleRemoveWhitelist() {
        guard let sel = selectedWhitelistEntry else { return }
        if sel.kind == "project" {
            cloudConfig.allowedUploadProjects.removeAll { $0 == sel.value }
        } else {
            cloudConfig.allowedUploadDirs.removeAll { $0 == sel.value }
        }
        selectedWhitelistEntry = nil
        renderWhitelist()
        autoSaveConfig(successHint: "已从白名单移除「\(sel.value)」并自动保存。")
    }

    @objc private func handleSyncQueueClicked() {
        guard !isQueueSyncInFlight else {
            setStatusBanner("离线队列正在后台能效核同步中，请稍候片刻…", color: .systemBlue)
            return
        }
        performSyncQueueFromUI(onlineOverride: nil, completion: nil)
    }

    /// 正式队列同步主流程（按钮点击与端到端复用同一路径）：
    /// 1. 单次 SQL 事务毫秒级筛选白名单内尚未归档的版本并入队（严禁逐文件拉起子进程）；
    /// 2. 调用 process_cloud_archive_queue 按电源/网络条件在能效核执行加密上传或排队续传。
    public func performSyncQueueFromUI(
        onlineOverride: Bool? = nil,
        completion: ((Int, CloudArchiveQueueResponse) -> Void)? = nil
    ) {
        guard !isQueueSyncInFlight else { return }
        let backend = PythonBridgeBackend(config: bridgeConfig)
        isQueueSyncInFlight = true
        syncQueueButton.isEnabled = false
        syncQueueButton.title = "同步中…"
        beginBackgroundTask(key: "queue_sync", label: "队列同步中")
        setStatusBanner("正在快速筛选白名单待归档版本…", color: .secondaryLabelColor)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let enqRes = backend.enqueueWhitelistedVersions(online: onlineOverride)
            let enqueuedCount = enqRes.enqueuedCount
            let initialTotal = enqRes.queuedCount
            DispatchQueue.main.async {
                guard let self else { return }
                self.queuePendingCount = initialTotal
                self.renderStatsAndQueue()
                if initialTotal > 0 {
                    self.beginBackgroundTask(key: "queue_sync", label: "上传中(0/\(initialTotal))")
                    self.setStatusBanner("白名单筛选完成（新增 \(enqueuedCount) 项，待传 \(initialTotal) 项），正在逐项加密上传…", color: .systemBlue)
                }
            }

            // 逐项流式消费队列（limit=1），每完成 1 项立即刷新 UI 列表与进度胶囊，彻底杜绝批量超时与黑盒干等
            var totalProcessed = 0
            var totalFailed = 0
            var lastResp = CloudArchiveQueueResponse(ok: true, action: "process_cloud_archive_queue", message: "队列为空，无需上传。")
            let maxBatches = max(1, min(initialTotal + 5, 200))
            var batchIdx = 0
            while batchIdx < maxBatches {
                batchIdx += 1
                let stepResp = backend.processCloudArchiveQueue(force: false, online: onlineOverride, limit: 1)
                lastResp = stepResp
                if !stepResp.ok {
                    break
                }
                totalProcessed += stepResp.processedCount
                totalFailed += stepResp.failedCount

                let remaining = stepResp.remainingCount
                let doneNow = totalProcessed
                let deferredNow = stepResp.deferredReason
                DispatchQueue.main.async {
                    guard let self else { return }
                    self.queuePendingCount = remaining
                    if remaining > 0 && (deferredNow == nil || deferredNow!.isEmpty) {
                        let denom = max(initialTotal, doneNow + remaining)
                        self.beginBackgroundTask(key: "queue_sync", label: "上传中(\(doneNow)/\(denom))")
                        self.setStatusBanner("正在能效核加密上传：已完成 \(doneNow)/\(denom) 项，剩余 \(remaining) 项…", color: .systemBlue)
                    }
                    if stepResp.processedCount > 0 {
                        self.reloadFromBackend()
                    } else {
                        self.renderStatsAndQueue()
                    }
                }

                if remaining == 0 || (deferredNow != nil && !deferredNow!.isEmpty) || (stepResp.processedCount == 0 && stepResp.failedCount == 0) {
                    break
                }
            }

            let summaryResp = CloudArchiveQueueResponse(
                ok: lastResp.ok,
                action: lastResp.action,
                processedCount: totalProcessed,
                failedCount: totalFailed,
                remainingCount: lastResp.remainingCount,
                deferredReason: lastResp.deferredReason,
                message: lastResp.message,
                error: lastResp.error
            )
            DispatchQueue.main.async {
                guard let self else { return }
                self.isQueueSyncInFlight = false
                self.syncQueueButton.isEnabled = true
                self.syncQueueButton.title = "立即执行队列同步"
                self.endBackgroundTask(key: "queue_sync")
                if summaryResp.ok {
                    self.queuePendingCount = summaryResp.remainingCount
                    if summaryResp.remainingCount == 0 {
                        self.autoRetryAttempt = 0
                        self.cancelAutoRetryTimer()
                    }
                    let msg: String
                    if let reason = summaryResp.deferredReason, !reason.isEmpty, summaryResp.remainingCount > 0 {
                        msg = "队列已暂停（\(reason)）：新增入队 \(enqueuedCount) 项，已上传 \(summaryResp.processedCount) 项，待续传 \(summaryResp.remainingCount) 项。"
                    } else if summaryResp.failedCount > 0 {
                        msg = "队列同步完成（含失败）：新增入队 \(enqueuedCount) 项，已上传 \(summaryResp.processedCount) 项，失败 \(summaryResp.failedCount) 项，剩余 \(summaryResp.remainingCount) 项。"
                    } else if summaryResp.processedCount > 0 {
                        msg = "队列同步完成：新增入队 \(enqueuedCount) 项，已成功上传 \(summaryResp.processedCount) 项，剩余 \(summaryResp.remainingCount) 项。"
                    } else if !summaryResp.message.isEmpty {
                        msg = summaryResp.message
                    } else {
                        msg = "队列同步完成：当前全部白名单版本均已同步至目标云盘。"
                    }
                    self.setStatusBanner(msg, color: (summaryResp.deferredReason == nil && summaryResp.failedCount == 0) ? .systemGreen : .systemOrange)
                    self.reloadFromBackend()
                    self.onCloudArchiveMutated?()
                } else {
                    self.setStatusBanner("队列同步失败：\(summaryResp.error ?? summaryResp.message)", color: .systemRed)
                    self.scheduleAutoRetryIfNeeded()
                }
                completion?(enqueuedCount, summaryResp)
            }
        }
    }

    /// 正式白名单版本入队 + 队列消费引擎（单次 SQL 批量筛选，毫秒级完成）
    public static func executeWhitelistEnqueueAndSync(
        backend: PythonBridgeBackend,
        force: Bool = false,
        onlineOverride: Bool? = nil
    ) -> (enqueuedCount: Int, response: CloudArchiveQueueResponse) {
        let enqRes = backend.enqueueWhitelistedVersions(online: onlineOverride)
        let procResp = backend.processCloudArchiveQueue(force: force, online: onlineOverride)
        return (enqRes.enqueuedCount, procResp)
    }

    @objc private func handleTierSearchTriggered() {
        performTierSearchFromUI(query: tierSearchField.stringValue, completion: nil)
    }

    /// 正式冷热分层版本搜索入口（支持纯云端冷数据离线秒搜并直接选中按需取回）
    public func performTierSearchFromUI(
        query: String? = nil,
        completion: ((TieredSearchResponse?) -> Void)? = nil
    ) {
        let q = (query ?? tierSearchField.stringValue).trimmingCharacters(in: .whitespacesAndNewlines)
        tierSearchField.stringValue = q
        activeSearchQuery = q
        if q.isEmpty {
            isSearchResultMode = false
            reloadFromBackend()
            completion?(nil)
            return
        }

        let backend = PythonBridgeBackend(config: bridgeConfig)
        let filterTier = (activeTierFilter == "all") ? nil : activeTierFilter
        setStatusBanner("正在执行冷热分层检索「\(q)」…", color: .secondaryLabelColor)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let searchResp = backend.searchTieredVersions(query: q, tier: filterTier, project: nil)
            DispatchQueue.main.async {
                guard let self else { return }
                self.isSearchResultMode = true
                if searchResp.ok {
                    self.archives = searchResp.items.map { item in
                        CloudArchiveItem(
                            versionId: item.versionId,
                            filePath: item.filePath,
                            fileName: item.fileName,
                            project: item.project,
                            versionNumber: item.versionNumber,
                            storageTier: item.storageTier,
                            cloudSnapshotId: item.cloudSnapshotId,
                            remoteProvider: item.remoteProvider ?? self.cloudConfig.provider,
                            verified: item.storageTier == "cold_cloud",
                            verifiedAt: nil,
                            sha256: "",
                            sizeBytes: 0,
                            capturedAt: item.capturedAt
                        )
                    }
                    self.selectedVersionId = self.archives.first?.versionId
                    self.renderArchivesList()
                    self.renderActionBar()
                    let coldCount = searchResp.items.filter { $0.needsCloudRetrieve }.count
                    self.setStatusBanner(
                        "冷热检索命中 \(searchResp.items.count) 条（其中需云端取回 \(coldCount) 条），选中即可按需取回。",
                        color: searchResp.items.isEmpty ? .secondaryLabelColor : .systemBlue
                    )
                } else {
                    self.setStatusBanner("冷热检索失败：\(searchResp.error ?? "后端返回错误")", color: .systemRed)
                }
                completion?(searchResp)
            }
        }
    }

    @objc private func handleTierFilterChanged() {
        switch tierFilterPopup.indexOfSelectedItem {
        case 1: activeTierFilter = "hot_local"
        case 2: activeTierFilter = "synced_both"
        case 3: activeTierFilter = "cold_cloud"
        default: activeTierFilter = "all"
        }
        if isSearchResultMode && !activeSearchQuery.isEmpty {
            performTierSearchFromUI(query: activeSearchQuery, completion: nil)
        } else {
            renderArchivesList()
            renderActionBar()
        }
    }

    @objc private func handleArchiveRowClicked(_ sender: NSButton) {
        guard let vid = sender.identifier?.rawValue, !vid.isEmpty else { return }
        selectedVersionId = vid
        renderArchivesList()
        renderActionBar()
        if let item = selectedArchiveItem(),
           !item.verified,
           item.canRetrieveFromCloud,
           !verifyingVersionIds.contains(item.versionId) {
            triggerCloudVerify(for: item, automatic: true)
        }
    }

    @objc private func handleVerifyArchiveClicked() {
        guard let item = selectedArchiveItem() else { return }
        triggerCloudVerify(for: item, automatic: false)
    }

    private func triggerCloudVerify(for item: CloudArchiveItem, automatic: Bool) {
        guard !verifyingVersionIds.contains(item.versionId) else { return }
        verifyingVersionIds.insert(item.versionId)
        let backend = PythonBridgeBackend(config: bridgeConfig)
        if automatic {
            setStatusBanner("已选中 \(item.fileName) V\(item.versionNumber)，正在后台自动校验云端完整性…", color: .secondaryLabelColor)
        } else {
            setStatusBanner("正在校验云端快照完整性（\(item.fileName) V\(item.versionNumber)）…", color: .secondaryLabelColor)
        }
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.verifyCloudArchive(versionId: item.versionId)
            DispatchQueue.main.async {
                guard let self else { return }
                self.verifyingVersionIds.remove(item.versionId)
                if resp.ok && resp.verified {
                    self.setStatusBanner(
                        resp.message.isEmpty ? "云端完整性校验通过，现在可安全释放本地热副本。" : resp.message,
                        color: .systemGreen
                    )
                    self.reloadFromBackend()
                } else {
                    self.setStatusBanner("云端完整性校验未通过：\(resp.error ?? resp.message)", color: .systemRed)
                }
            }
        }
    }

    @objc private func handleReleaseLocalCopyClicked() {
        guard let item = selectedArchiveItem(), item.canSafelyReleaseLocalCopy else {
            setStatusBanner("未通过云端完整性校验，系统禁止释放本地热副本。", color: .systemRed)
            return
        }
        let alert = NSAlert()
        alert.messageText = "安全释放本地热副本？"
        alert.informativeText = "文件「\(item.fileName)」V\(item.versionNumber) 已通过云端快照（\(item.shortSnapshotId)）完整性校验。释放后本地仅保留 SQLite 索引与元数据，仍可秒搜并随时从云端按需取回。"
        alert.alertStyle = .informational
        alert.addButton(withTitle: "确认释放")
        alert.addButton(withTitle: "取消")
        guard alert.runModal() == .alertFirstButtonReturn else { return }

        let backend = PythonBridgeBackend(config: bridgeConfig)
        beginBackgroundTask(key: "release", label: "释放热副本中")
        setStatusBanner("正在安全释放本地热副本…", color: .secondaryLabelColor)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.releaseLocalCopy(versionId: item.versionId)
            DispatchQueue.main.async {
                guard let self else { return }
                self.endBackgroundTask(key: "release")
                if resp.ok && resp.released {
                    self.setStatusBanner(
                        resp.message.isEmpty ? "已安全释放本地热副本（释放 \(CloudArchiveItem.formatBytes(resp.freedBytes))），本地索引已保留。" : resp.message,
                        color: .systemGreen
                    )
                    self.reloadFromBackend()
                    self.onCloudArchiveMutated?()
                } else {
                    self.setStatusBanner("释放本地热副本被拒绝：\(resp.error ?? resp.message)", color: .systemRed)
                }
            }
        }
    }

    @objc private func handleRehydrateToLocalClicked() {
        guard let selected = selectedArchiveItem(), selected.storageTier == "cold_cloud" else { return }
        rehydrateButton.isEnabled = false
        beginBackgroundTask(key: "rehydrate", label: "云端同步回本地中")
        setStatusBanner("正在将 \(selected.fileName) V\(selected.versionNumber) 从云端同步回本地热仓并校验 SHA-256…", color: .secondaryLabelColor)
        let backend = PythonBridgeBackend(config: bridgeConfig)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.rehydrateCloudVersion(versionId: selected.versionId)
            DispatchQueue.main.async {
                guard let self else { return }
                self.endBackgroundTask(key: "rehydrate")
                if resp.ok {
                    self.setStatusBanner(resp.message.isEmpty ? "已从云端同步回本地热仓，现已恢复为「双份同步」。" : resp.message, color: .systemGreen)
                    self.reloadFromBackend()
                    self.onCloudArchiveMutated?()
                } else {
                    self.rehydrateButton.isEnabled = true
                    self.setStatusBanner("云端同步回本地失败：\(resp.error ?? resp.message)", color: .systemRed)
                }
            }
        }
    }

    @objc private func handleRetrieveCloudVersionClicked() {
        guard let item = selectedArchiveItem(), item.canRetrieveFromCloud else { return }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = item.fileName
        panel.prompt = "按需取回到此处"
        guard panel.runModal() == .OK, let targetURL = panel.url else { return }

        let backend = PythonBridgeBackend(config: bridgeConfig)
        beginBackgroundTask(key: "retrieve", label: "云端取回中")
        setStatusBanner("正在从云端按需取回并逐字节校验 SHA-256…", color: .secondaryLabelColor)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let resp = backend.retrieveCloudVersion(versionId: item.versionId, targetPath: targetURL.path)
            DispatchQueue.main.async {
                guard let self else { return }
                self.endBackgroundTask(key: "retrieve")
                if resp.ok && resp.sha256Verified {
                    self.setStatusBanner("按需取回成功且 SHA-256 逐字节校验一致：\(resp.restoredPath)", color: .systemGreen)
                    self.reloadFromBackend()
                } else {
                    self.setStatusBanner("从云端按需取回失败：\(resp.error ?? resp.message)", color: .systemRed)
                }
            }
        }
    }

    // MARK: - 通用辅助

    private func configureCardBox(_ box: NSBox, fillColor: NSColor) {
        box.boxType = .custom
        box.cornerRadius = 8
        box.borderWidth = 1
        box.borderColor = NSColor.separatorColor
        box.fillColor = fillColor
        box.translatesAutoresizingMaskIntoConstraints = false
    }

    private func embedView(_ child: NSView, in box: NSBox) {
        guard let content = box.contentView else { return }
        content.addSubview(child)
        NSLayoutConstraint.activate([
            child.topAnchor.constraint(equalTo: content.topAnchor),
            child.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            child.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            child.bottomAnchor.constraint(equalTo: content.bottomAnchor)
        ])
    }

    private func clearStack(_ stack: NSStackView) {
        for v in stack.arrangedSubviews {
            stack.removeArrangedSubview(v)
            v.removeFromSuperview()
        }
    }
}

private final class CloudArchiveFlippedView: NSView {
    override var isFlipped: Bool { true }
}
