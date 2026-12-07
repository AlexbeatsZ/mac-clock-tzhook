import AppKit
import Foundation

// tzhook-watch: Zero-polling event-driven supervisor for tzhook.
// Reacts strictly to OS kernel/framework events:
//   1. NSWorkspace.didLaunchApplicationNotification (apps & UI services)
//   2. DispatchSource.makeProcessSource(.exit) via kqueue EVFILT_PROC (tracked daemons & widget extensions)
//   3. DispatchSource.makeFileSystemObjectSource via kqueue EVFILT_VNODE (widget plist & .state changes)
//   4. NSWorkspace.didWakeNotification / sessionDidBecomeActiveNotification / NSSystemTimeZoneDidChangeNotification

let scriptDir = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath().deletingLastPathComponent()
let coreScript = scriptDir.appendingPathComponent("tzhook_core.py").path
let stateFileURL = scriptDir.appendingPathComponent(".state")
let ncPrefsDirURL = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Containers/com.apple.notificationcenterui/Data/Library/Preferences")
let ncPlistURL = ncPrefsDirURL.appendingPathComponent("com.apple.notificationcenterui.plist")

let watchedLaunchNames: Set<String> = [
    "ControlCenter",
    "NotificationCenter",
    "chronod",
    "UserNotificationCenter",
    "Dock",
    "com.apple.dock.extra",
    "Calendar",
    "Clock",
    "Reminders",
    "Weather",
]

let watchedLaunchBundleIDs: Set<String> = [
    "com.apple.controlcenter",
    "com.apple.notificationcenterui",
    "com.apple.chronod",
    "com.apple.UserNotificationCenter",
    "com.apple.dock",
    "com.apple.iCal",
    "com.apple.clock",
    "com.apple.reminders",
    "com.apple.weather",
]

final class Watcher {
    private let workQueue = DispatchQueue(label: "io.github.alexbeatsz.tzhook.work")
    private var exitSources: [pid_t: DispatchSourceProcess] = [:]
    private var dirSources: [DispatchSourceFileSystemObject] = []
    private var pendingWork: DispatchWorkItem?
    private var isSyncing = false
    private var needsResync = false
    private var activeSyncProcess: Process?
    private var lastStateContent: String = ""
    private var lastWidgetsData: [Data] = []
    private var termSource: DispatchSourceSignal?

    func log(_ msg: String) {
        let df = DateFormatter()
        df.dateFormat = "yyyy-MM-dd HH:mm:ss"
        let line = "[\(df.string(from: Date()))] [watch] \(msg)\n"
        FileHandle.standardOutput.write(Data(line.utf8))
    }

    func start() {
        lastStateContent = readStateContent()
        lastWidgetsData = readWidgetsInstances()

        setupSignalHandlers()
        setupWorkspaceObservers()
        setupDirectoryWatch(url: scriptDir) { [weak self] in
            self?.handleStateDirChange()
        }
        setupDirectoryWatch(url: ncPrefsDirURL) { [weak self] in
            self?.handleNCPrefsDirChange()
        }

        log("tzhook-watch started (event-driven, zero polling)")
        scheduleSync(delay: 0.1, reason: "startup")
    }

    private func readStateContent() -> String {
        (try? String(contentsOf: stateFileURL, encoding: .utf8))?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    private func readWidgetsInstances() -> [Data] {
        guard let data = try? Data(contentsOf: ncPlistURL),
              let plist = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
              let widgets = plist["widgets"] as? [String: Any],
              let instances = widgets["instances"] as? [Data] else {
            return []
        }
        return instances
    }

    private func setupSignalHandlers() {
        signal(SIGTERM, SIG_IGN)
        let src = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
        src.setEventHandler { [weak self] in
            if let proc = self?.activeSyncProcess, proc.isRunning {
                proc.terminate()
                proc.waitUntilExit()
            }
            exit(0)
        }
        src.resume()
        termSource = src
    }

    private func setupWorkspaceObservers() {
        let wsNC = NSWorkspace.shared.notificationCenter

        wsNC.addObserver(
            forName: NSWorkspace.didLaunchApplicationNotification,
            object: nil,
            queue: .main
        ) { [weak self] note in
            guard let self,
                  let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication else {
                return
            }
            let execName = app.executableURL?.lastPathComponent ?? ""
            let bid = app.bundleIdentifier ?? ""
            if watchedLaunchNames.contains(execName) || watchedLaunchBundleIDs.contains(bid) {
                self.log("app launched: \(execName.isEmpty ? bid : execName) (pid \(app.processIdentifier))")
                self.scheduleSync(delay: 1.0, reason: "launch:\(execName)")
            }
        }

        wsNC.addObserver(
            forName: NSWorkspace.didWakeNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.log("system wake")
            self?.scheduleSync(delay: 2.0, reason: "wake")
        }

        wsNC.addObserver(
            forName: NSWorkspace.sessionDidBecomeActiveNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.scheduleSync(delay: 1.5, reason: "session-active")
        }

        NotificationCenter.default.addObserver(
            forName: .NSSystemTimeZoneDidChange,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.log("system timezone changed")
            self?.scheduleSync(delay: 1.0, reason: "tz-change")
        }
    }

    private func setupDirectoryWatch(url: URL, handler: @escaping () -> Void) {
        let fd = open(url.path, O_EVTONLY)
        guard fd >= 0 else {
            log("warn: cannot watch dir \(url.path)")
            return
        }
        let src = DispatchSource.makeFileSystemObjectSource(
            fileDescriptor: fd,
            eventMask: [.write, .rename, .extend, .attrib],
            queue: .main
        )
        src.setEventHandler(handler: handler)
        src.setCancelHandler {
            close(fd)
        }
        src.resume()
        dirSources.append(src)
    }

    private func handleStateDirChange() {
        let cur = readStateContent()
        if cur != lastStateContent {
            lastStateContent = cur
            if !cur.isEmpty {
                log("state changed -> \(cur)")
                scheduleSync(delay: 0.5, reason: "state-change")
            }
        }
    }

    private func handleNCPrefsDirChange() {
        let cur = readWidgetsInstances()
        // Ignore unrelated NotificationCenter plist writes such as last-analytics-stamp.
        if cur != lastWidgetsData {
            lastWidgetsData = cur
            log("widget list changed (\(cur.count) configured)")
            scheduleSync(delay: 1.5, reason: "widget-plist-change")
        }
    }

    private func scheduleSync(delay: TimeInterval, reason: String) {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if self.isSyncing {
                self.needsResync = true
                return
            }
            self.pendingWork?.cancel()
            let item = DispatchWorkItem { [weak self] in
                self?.runSync(reason: reason)
            }
            self.pendingWork = item
            DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: item)
        }
    }

    private func runSync(reason: String) {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if self.isSyncing {
                self.needsResync = true
                return
            }
            self.isSyncing = true
            self.needsResync = false
            self.workQueue.async { [weak self] in
                self?.executeSyncProcess(reason: reason)
            }
        }
    }

    private func executeSyncProcess(reason: String) {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = [coreScript, "sync"]
        proc.standardInput = FileHandle.nullDevice
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = FileHandle.standardError
        activeSyncProcess = proc
        defer { activeSyncProcess = nil }

        var trackedPids: Set<pid_t> = []
        var buffer = ""
        let handle = pipe.fileHandleForReading

        do {
            try proc.run()
            while true {
                let chunk = handle.availableData
                if chunk.isEmpty { break }
                if let s = String(data: chunk, encoding: .utf8) {
                    buffer += s
                    while let nl = buffer.firstIndex(of: "\n") {
                        let line = String(buffer[..<nl])
                        buffer = String(buffer[buffer.index(after: nl)...])
                        if line.hasPrefix("TRACKED_PIDS:") {
                            let raw = line.dropFirst("TRACKED_PIDS:".count)
                            for tok in raw.split(separator: ",") {
                                if let pid = pid_t(tok.trimmingCharacters(in: .whitespaces)), pid > 0 {
                                    trackedPids.insert(pid)
                                }
                            }
                        } else if !line.isEmpty {
                            FileHandle.standardOutput.write(Data((line + "\n").utf8))
                        }
                    }
                }
            }
            proc.waitUntilExit()
        } catch {
            log("sync (\(reason)) failed to launch: \(error)")
        }

        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.updateExitWatchers(pids: trackedPids)
            self.isSyncing = false
            if self.needsResync {
                self.needsResync = false
                self.scheduleSync(delay: 1.0, reason: "coalesced")
            }
        }
    }

    private func updateExitWatchers(pids: Set<pid_t>) {
        for (pid, src) in exitSources where !pids.contains(pid) {
            src.cancel()
            exitSources.removeValue(forKey: pid)
        }
        for pid in pids where exitSources[pid] == nil {
            let src = DispatchSource.makeProcessSource(
                identifier: pid,
                eventMask: .exit,
                queue: .main
            )
            src.setEventHandler { [weak self] in
                guard let self else { return }
                self.exitSources[pid]?.cancel()
                self.exitSources.removeValue(forKey: pid)
                self.log("tracked process exited (pid \(pid)), scheduling re-sync")
                self.scheduleSync(delay: 2.0, reason: "exit:\(pid)")
            }
            src.resume()
            exitSources[pid] = src
        }
    }
}

setbuf(stdout, nil)
setbuf(stderr, nil)

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)

let watcher = Watcher()
watcher.start()

app.run()
