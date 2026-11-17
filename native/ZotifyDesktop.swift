import SwiftUI
import AppKit
import Security
import Foundation

struct SavedFile: Codable, Identifiable {
    var path: String
    var existedBefore: Bool?
    var changed: Bool?
    var id: String { path }
}
struct TrackRecord: Codable {
    var uri: String
    var title: String?
    var artist: String?
    var state: String?
    var files: [String]?
    var error: String?
}
struct QueueItem: Codable, Identifiable {
    var id: String
    var url: String
    var itemType: String
    var title: String
    var artist: String
    var artworkUrl: String?
    var trackCount: Int?
    var verifiedCount: Int?
    var state: String
    var tracks: [TrackRecord]
    var files: [SavedFile]
    var error: String?
    var metadataError: String?
    var metadataSource: String?
    var percent: Double?
    var overallPercent: Double?
    var currentTrack: String?
    var destination: String?
    var active: Bool { state == "preparing" || state == "downloading" }
}

struct SoulseekResult: Codable, Identifiable {
    let id: String
    let username: String
    let filename: String
    let title: String
    let size: Int64
    let format: String
    let bitrate: Int?
    let duration: Int?
    let freeSlot: Bool
    let queueLength: Int
}

struct SoulseekTransfer: Codable, Identifiable {
    let id: String
    let username: String
    let title: String
    let size: Int64
    var state: String
    let percent: Double?
    let bytesTransferred: Int64
    let speed: Double
    var savedPath: String?
    var detail: String
}

struct SoulseekSnapshot: Codable {
    let engineAvailable: Bool
    let running: Bool
    let state: String
    let username: String?
    let error: String?
    let searchState: String
    let results: [SoulseekResult]
    var transfers: [SoulseekTransfer]
}

struct SoulseekCredentials: Codable {
    let username: String
    let password: String
}

enum SoulseekKeychain {
    static let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "local.zotify.desktop.soulseek", kSecAttrAccount as String: "soulseek"]
    static func read() throws -> SoulseekCredentials? {
        var request = query
        request[kSecReturnData as String] = true
        request[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(request as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = result as? Data else {
            throw NSError(domain: NSOSStatusErrorDomain, code: Int(status))
        }
        return try JSONDecoder().decode(SoulseekCredentials.self, from: data)
    }
    static func save(_ credentials: SoulseekCredentials) throws {
        let data = try JSONEncoder().encode(credentials)
        var request = query
        request[kSecValueData as String] = data
        request[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        var status = SecItemAdd(request as CFDictionary, nil)
        if status == errSecDuplicateItem {
            status = SecItemUpdate(query as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        }
        guard status == errSecSuccess else { throw NSError(domain: NSOSStatusErrorDomain, code: Int(status)) }
    }
    static func forget() throws {
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw NSError(domain: NSOSStatusErrorDomain, code: Int(status))
        }
    }
}

@MainActor final class BackendStore: ObservableObject {
    @Published var selection = "Queue"
    @Published var soulseek: SoulseekSnapshot?
    @Published var soulUsername = ""
    @Published var soulPassword = ""
    @Published var soulRemember = false
    @Published var soulQuery = ""
    @Published var soulFormat = "All"
    @Published var soulBusy = false
    @Published var soulNotice = ""
    private var pendingSoulCredentials: SoulseekCredentials?

    @Published var url = ""
    @Published var items: [QueueItem] = []
    @Published var output = NSHomeDirectory() + "/Music/Zotify"
    @Published var codec = "ogg"
    @Published var quality = "auto"
    @Published var ffmpeg = "Checking…"
    @Published var ffprobe = "Checking…"
    @Published var runtime = "Checking…"
    @Published var message = "Connecting to your music tools…"
    @Published var logs = ""
    @Published var busy = false
    @Published var ready = false
    @Published var authorizationURL: URL?
    @Published var error: String?
    @Published var authState = "disconnected"
    @Published var username: String?
    @Published var authError: String?
    @Published var authVerifiedAt: Double?
    private var process: Process?
    private var input: FileHandle?
    private var buffer = ""
    private var pending: [String: (String, String?)] = [:]
    private var attemptedMetadata: Set<String> = []
    private var queueRunning = false
    private var checkedAuthentication = false
    private var quitting = false
    private let decoder: JSONDecoder = {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return decoder
    }()

    let burner: CDBurner
    init(startBackend: Bool = true) {
        burner = CDBurner(persist: startBackend)
        if startBackend { self.startBackend() }
    }

    func startBackend() {
        guard process == nil else { return }
        let resources = Bundle.main.resourceURL!
        let python = resources.appendingPathComponent("python/bin/python3")
        let backend = resources.appendingPathComponent("backend/backend.py")
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            error = "The bundled Python runtime is missing. Reinstall this application."
            message = "Runtime unavailable"
            return
        }
        let child = Process()
        child.executableURL = python
        child.arguments = ["-u", backend.path]
        var environment = ProcessInfo.processInfo.environment
        for key in ["PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "TCL_LIBRARY", "TK_LIBRARY", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH"] {
            environment.removeValue(forKey: key)
        }
        environment["PYTHONHOME"] = resources.appendingPathComponent("python").path
        environment["PYTHONNOUSERSITE"] = "1"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        environment["ZOTIFY_BUNDLED"] = "1"
        environment["ZOTIFY_RESOURCE_ROOT"] = resources.path
        environment["SSL_CERT_FILE"] = resources.appendingPathComponent("python/lib/python3.11/site-packages/certifi/cacert.pem").path
        environment["PATH"] = resources.appendingPathComponent("bin").path + ":/usr/bin:/bin:/usr/sbin:/sbin"
        child.environment = environment
        child.currentDirectoryURL = FileManager.default.homeDirectoryForCurrentUser
        let stdin = Pipe(), stdout = Pipe(), stderr = Pipe()
        child.standardInput = stdin
        child.standardOutput = stdout
        child.standardError = stderr
        input = stdin.fileHandleForWriting
        stdout.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil; return }
            // JSON-lines are ASCII escaped by Python, so UTF-8 boundaries cannot split.
            let chunk = String(decoding: data, as: UTF8.self)
            DispatchQueue.main.async { self?.receive(chunk) }
        }
        stderr.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil; return }
            let text = String(decoding: data, as: UTF8.self)
            DispatchQueue.main.async { self?.appendLog(text) }
        }
        child.terminationHandler = { [weak self] child in
            DispatchQueue.main.async {
                guard let self = self, !self.quitting else { return }
                self.process = nil
                self.busy = false
                self.ready = false
                self.soulBusy = false
                self.pending.removeAll()
                for index in self.items.indices where ["preparing", "downloading"].contains(self.items[index].state) {
                    self.items[index].state = "failed"
                }
                self.message = "Backend stopped"
                self.error = "The backend exited (\(child.terminationStatus)). See Activity, then reopen the app."
            }
        }
        do {
            try child.run()
            process = child
            send("status")
        } catch {
            self.error = error.localizedDescription
            message = "Backend could not start"
        }
    }


    func decoded<T: Decodable>(_ type: T.Type, from value: Any) -> T? {
        guard let data = try? JSONSerialization.data(withJSONObject: value) else { return nil }
        return try? decoder.decode(type, from: data)
    }
    func receive(_ chunk: String) {
        buffer += chunk
        while let newline = buffer.firstIndex(of: "\n") {
            let line = String(buffer[..<newline])
            buffer.removeSubrange(...newline)
            guard let data = line.data(using: .utf8), let event = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
                appendLog("Unrecognized backend event\n"); continue
            }
            consume(event)
        }
        if buffer.count > 8_000_000 { buffer = ""; error = "Backend event exceeded the size limit." }
    }
    func applyAuth(_ auth: [String: Any]) {
        let verified = auth["verified"] as? Bool == true
        authState = auth["state"] as? String ?? "disconnected"
        if authState == "connected" && !verified { authState = "error" }
        username = verified ? auth["username"] as? String : nil
        authError = auth["error"] as? String
        authVerifiedAt = verified ? auth["verified_at"] as? Double : nil
        if authState == "connected" { authorizationURL = nil }
    }
    func validatedJob(_ value: QueueItem) -> QueueItem {
        var job = value
        if job.state == "completed" && (job.files.isEmpty || job.trackCount == nil || job.verifiedCount != job.trackCount) {
            job.state = "failed"
            job.error = "No complete file-verification evidence was supplied by the backend."
        }
        return job
    }
    func updateJob(_ value: QueueItem) {
        let job = validatedJob(value)
        if let index = items.firstIndex(where: { $0.id == job.id }) { items[index] = job }
        else { items.append(job) }
    }
    func consume(_ event: [String: Any]) {
        let kind = event["event"] as? String ?? ""
        if kind == "soulseek", let value = event["data"], var snapshot = decoded(SoulseekSnapshot.self, from: value) {
            for index in snapshot.transfers.indices where ["completed", "skipped"].contains(snapshot.transfers[index].state) {
                let item = snapshot.transfers[index]
                if item.savedPath == nil || !FileManager.default.fileExists(atPath: item.savedPath!) {
                    snapshot.transfers[index].state = "failed"
                    snapshot.transfers[index].savedPath = nil
                    snapshot.transfers[index].detail = "The saved audio file is missing. Retry this transfer."
                }
            }
            soulseek = snapshot
            if snapshot.state == "connected", let credentials = pendingSoulCredentials {
                do { try SoulseekKeychain.save(credentials); soulNotice = "Sign-in saved in Keychain" }
                catch { soulNotice = "Connected. Keychain could not save this sign-in." }
                pendingSoulCredentials = nil
            } else if snapshot.state == "error" { pendingSoulCredentials = nil }
            return
        }
        if kind == "log" { appendLog(event["text"] as? String ?? ""); return }
        if kind == "authentication", let auth = event["authentication"] as? [String: Any] { applyAuth(auth); return }
        if kind == "job", let value = event["job"], let job = decoded(QueueItem.self, from: value) { updateJob(job); return }
        if kind == "progress", let id = event["job_id"] as? String, let index = items.firstIndex(where: { $0.id == id }) {
            if let state = event["state"] as? String { items[index].state = state }
            items[index].percent = event["percent"] as? Double
            items[index].overallPercent = event["overall_percent"] as? Double
            if let title = event["current_track"] as? String { items[index].currentTrack = title }
            if let uri = event["uri"] as? String {
                for trackIndex in items[index].tracks.indices where items[index].tracks[trackIndex].uri == uri {
                    items[index].tracks[trackIndex].state = event["state"] as? String ?? "verifying"
                }
            }
            message = event["detail"] as? String ?? "Working…"
            return
        }
        if kind == "authorization", let text = event["url"] as? String, let link = URL(string: text),
           link.scheme == "https", link.host == "accounts.spotify.com", link.path == "/authorize" {
            authorizationURL = link
            message = "Waiting for Spotify authorization and session verification…"
            // The link stays only in memory; never append it to Activity.
            NSWorkspace.shared.open(link)
            return
        }
        guard kind == "result" else { return }
        let id = event["id"] as? String ?? ""
        let task = pending.removeValue(forKey: id)
        let action = task?.0 ?? event["action"] as? String ?? ""
        let ok = event["ok"] as? Bool ?? false
        if action.hasPrefix("soul_") {
            soulBusy = false
            if !ok {
                soulNotice = event["error"] as? String ?? "Soulseek operation failed"
                if action == "soul_connect" { pendingSoulCredentials = nil }
            }
            return
        }
        if let data = event["data"] as? [String: Any] { applyStatus(data) }
        if action == "cancel" { return }
        let lightweight = ["status", "save", "enqueue", "retry", "remove"].contains(action)
        if !lightweight { busy = false }
        if !ok {
            let detail = event["error"] as? String ?? "Operation failed"
            if action != "auth_check" { error = detail }
            if action == "download" { queueRunning = false }
            message = detail
        } else if action == "login" || action == "auth_check" {
            message = authState == "connected" ? "Connected to Spotify" : "Spotify session is not verified"
        } else if action == "download" {
            // Backend state is authoritative: zero process exit status is never completion.
            if let value = event["job"], let job = decoded(QueueItem.self, from: value) {
                let job = validatedJob(job)
                updateJob(job)
                message = job.state == "completed" ? "Verified \(job.verifiedCount ?? 0) saved track outputs" : "\(job.state.capitalized): \(job.error ?? "See queue details")"
                if job.state == "cancelled" || authState != "connected" { queueRunning = false }
            } else { message = "No verified job result received"; queueRunning = false }
            if queueRunning { startNext() }
        } else if action == "retry" { startQueue() }
        else if action == "save" { message = "Preferences saved" }
        else if action == "enqueue" { message = "Added to the persistent queue" }
        else if action == "check" || action == "repair" { message = "Component check completed" }
        if action == "status" && ok && !checkedAuthentication {
            checkedAuthentication = true
            operation("auth_check")
        } else if ["enqueue", "login", "auth_check", "metadata"].contains(action) && !queueRunning {
            fetchNextMetadata()
        }
    }
    func applyStatus(_ data: [String: Any]) {
        ffmpeg = data["ffmpeg"] as? String ?? "Not available"
        ffprobe = data["ffprobe"] as? String ?? "Not available"
        runtime = data["zotify"] is [String] ? "Googolplexed0 fork" : "Not installed"
        ready = data["ffmpeg"] is String && data["ffprobe"] is String && data["zotify"] is [String]
        if let auth = data["authentication"] as? [String: Any] { applyAuth(auth) }
        if let values = data["queue"], let jobs = decoded([QueueItem].self, from: values) { items = jobs.map(validatedJob) }
        if let settings = data["settings"] as? [String: Any] {
            output = settings["output"] as? String ?? output
            codec = settings["format"] as? String ?? codec
            quality = (settings["quality"] as? String ?? quality).replacingOccurrences(of: "_", with: "-")
        }
    }
    func appendLog(_ text: String) {
        let lower = text.lowercased()
        if ["access_token", "refresh_token", "password", "code_verifier", "client_secret", "bearer ", "accounts.spotify.com/authorize"].contains(where: { lower.contains($0) }) {
            logs += "[Sensitive diagnostic omitted]\n"
        } else { logs += text }
        if logs.count > 160_000 { logs = String(logs.suffix(120_000)) }
    }
    @discardableResult func send(_ action: String, extra: [String: Any] = [:], item: String? = nil) -> Bool {
        guard let input = input, process?.isRunning == true else { error = "The backend is not running."; return false }
        let id = UUID().uuidString
        var request = extra
        request["id"] = id; request["action"] = action
        do {
            var data = try JSONSerialization.data(withJSONObject: request); data.append(10)
            pending[id] = (action, item)
            try input.write(contentsOf: data)
            return true
        } catch { pending.removeValue(forKey: id); self.error = error.localizedDescription; return false }
    }
    func operation(_ action: String) {
        guard !busy else { return }
        busy = true
        if action == "login" || action == "auth_check" { authorizationURL = nil }
        message = action == "login" ? "Starting supported Spotify sign-in…" : "Checking…"
        if !send(action) { busy = false }
    }
    func addURL() {
        if send("enqueue", extra: ["url": url]) { url = "" }
    }
    func startQueue() { queueRunning = true; startNext() }
    func startNext() {
        guard queueRunning, !busy, let job = items.first(where: { $0.state == "queued" }) else { return }
        guard authState == "connected" else { queueRunning = false; selection = "Setup"; message = "Verify your Spotify connection before downloading."; return }
        busy = true
        message = "Preparing \(job.title.isEmpty ? job.itemType : job.title)…"
        if !send("download", extra: ["job_id": job.id], item: job.id) { busy = false; queueRunning = false }
    }
    func cancel() { queueRunning = false; send("cancel"); message = "Cancelling; verifying any saved files…" }
    func cancelJob(_ job: QueueItem) {
        if job.active { queueRunning = false }
        send("cancel", extra: ["job_id": job.id])
    }
    func retry(_ job: QueueItem) { send("retry", extra: ["job_id": job.id]) }
    func remove(_ job: QueueItem) { send("remove", extra: ["job_id": job.id]) }
    func fetchNextMetadata() {
        guard !busy, authState == "connected",
              let job = items.first(where: { $0.state == "queued" && $0.metadataSource != "zotify" && !attemptedMetadata.contains($0.id) }) else { return }
        attemptedMetadata.insert(job.id)
        metadata(job)
    }
    func metadata(_ job: QueueItem) {
        guard !busy else { return }; busy = true
        if !send("metadata", extra: ["job_id": job.id]) { busy = false }
    }
    func reveal(_ path: String) { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)]) }
    func save() { send("save", extra: ["settings": ["output": output, "format": codec, "quality": quality]]) }
    func chooseOutput() {
        let panel = NSOpenPanel(); panel.canChooseDirectories = true; panel.canChooseFiles = false
        if panel.runModal() == .OK, let chosen = panel.url { output = chosen.path; save() }
    }
    func chooseFFmpeg() {
        let panel = NSOpenPanel(); panel.message = "Choose ffmpeg. Bundled tools take priority when available."
        if panel.runModal() == .OK, let chosen = panel.url { send("save", extra: ["settings": ["ffmpeg_path": chosen.path]]) }
    }
    func openOutput() { NSWorkspace.shared.open(URL(fileURLWithPath: NSString(string: output).expandingTildeInPath)) }
    func soulAction(_ action: String, extra: [String: Any] = [:]) {
        guard !soulBusy else { return }
        soulBusy = true
        soulNotice = ""
        if !send(action, extra: extra) { soulBusy = false }
    }
    func connectSoulseek() {
        guard !soulBusy else { return }
        do {
            let credentials: SoulseekCredentials
            if soulPassword.isEmpty, let saved = try SoulseekKeychain.read() {
                credentials = saved
            } else {
                credentials = SoulseekCredentials(username: soulUsername.trimmingCharacters(in: .whitespacesAndNewlines), password: soulPassword)
            }
            guard !credentials.username.isEmpty && !credentials.password.isEmpty else {
                soulNotice = "Enter your Soulseek username and password."; return
            }
            pendingSoulCredentials = soulRemember ? credentials : nil
            soulAction("soul_connect", extra: ["username": credentials.username, "password": credentials.password])
            soulPassword = ""
        } catch { soulNotice = "Keychain could not read your saved sign-in. Enter your credentials to connect." }
    }
    func forgetSoulseek() {
        pendingSoulCredentials = nil
        soulRemember = false
        do { try SoulseekKeychain.forget(); soulNotice = "Saved Soulseek sign-in removed" }
        catch { soulNotice = "Keychain could not remove the saved sign-in" }
    }
    func shutdown() {
        burner.cancelPreparation()
        if !burner.burning { burner.invalidatePreparation() }
        quitting = true; queueRunning = false; send("cancel")
        try? input?.close(); input = nil
        let child = process
        DispatchQueue.global().asyncAfter(deadline: .now() + 10) { if child?.isRunning == true { child?.terminate() } }
    }
}

struct ContentView: View {
    @EnvironmentObject var store: BackendStore
    private let sections = [("Queue", "music.note.list"), ("Soulseek", "network"), ("Burn CD", "opticaldisc"), ("Setup", "checkmark.seal"), ("Preferences", "slider.horizontal.3"), ("Activity", "waveform.path")]
    var body: some View {
        NavigationSplitView {
            VStack(alignment: .leading, spacing: 18) {
                HStack(spacing: 10) {
                    Image(systemName: "music.note").font(.title).foregroundStyle(.pink)
                    VStack(alignment: .leading) {
                        Text("Zotify").font(.title2.bold())
                        Text("YOUR MUSIC, ORGANIZED").font(.system(size: 8, weight: .semibold)).foregroundStyle(.secondary)
                    }
                }.padding(.horizontal, 16).padding(.top, 26)
                List(selection: $store.selection) {
                    Section("Library") {
                        ForEach(sections, id: \.0) { name, icon in Label(name, systemImage: icon).tag(name).padding(.vertical, 5) }
                    }
                }.listStyle(.sidebar)
                VStack(alignment: .leading, spacing: 8) {
                    Label(store.ready ? "Music tools ready" : "Check installation", systemImage: store.ready ? "checkmark.circle.fill" : "exclamationmark.circle")
                        .font(.caption).foregroundStyle(store.ready ? Color.green : Color.secondary)
                    Text("Googolplexed0 / zotify").font(.caption2).foregroundStyle(.secondary)
                }.padding(18)
            }.navigationSplitViewColumnWidth(min: 195, ideal: 215, max: 250)
        } detail: {
            VStack(spacing: 0) {
                ScrollView {
                    VStack(alignment: .leading, spacing: 24) {
                        HStack(alignment: .firstTextBaseline) {
                            VStack(alignment: .leading, spacing: 6) {
                                Text(store.selection).font(.system(size: 32, weight: .bold, design: .rounded))
                                Text(subtitle).font(.subheadline).foregroundStyle(.secondary)
                            }
                            Spacer()
                            if store.busy { ProgressView().controlSize(.small) }
                        }
                        if let auth = store.authorizationURL {
                            HStack {
                                Label("Spotify is ready for sign-in", systemImage: "person.crop.circle.badge.checkmark")
                                Spacer()
                                Button("Continue in browser") { NSWorkspace.shared.open(auth) }.buttonStyle(.borderedProminent)
                            }.padding().background(.pink.opacity(0.08), in: RoundedRectangle(cornerRadius: 12))
                        }
                        switch store.selection {
                        case "Soulseek": SoulseekView().environmentObject(store)
                        case "Burn CD": CDBurningView(burner: store.burner).environmentObject(store)
                        case "Setup": setup
                        case "Preferences": preferences
                        case "Activity": activity
                        default: queue
                        }
                    }.padding(30).frame(maxWidth: .infinity, alignment: .leading)
                }
                Divider()
                HStack(spacing: 10) {
                    Image(systemName: store.busy ? "waveform" : "music.note").foregroundStyle(.pink)
                    Text(store.message).font(.caption).lineLimit(2)
                    Spacer()
                    if store.busy { Button("Cancel", action: store.cancel).controlSize(.small) }
                }.padding(.horizontal, 24).padding(.vertical, 13).background(.bar)
            }.background(Color(nsColor: .windowBackgroundColor))
        }
        .tint(.pink)
        .frame(minWidth: 870, minHeight: 620)
        .alert("Zotify", isPresented: Binding(get: { store.error != nil }, set: { if !$0 { store.error = nil } })) {
            Button("OK") { store.error = nil }
        } message: { Text(store.error ?? "") }
    }
    var subtitle: String {
        switch store.selection {
        case "Burn CD": return "Arrange your tracks and burn a standard Audio CD."
        case "Soulseek": return "Search the Soulseek network and choose files to add to your collection."
        case "Setup": return "Everything your music needs, in one place."
        case "Preferences": return "Make room for your collection."
        case "Activity": return "Live output from your music tools."
        default: return "Bring your favorite albums and playlists together."
        }
    }
    var queue: some View {
        VStack(alignment: .leading, spacing: 20) {
            HStack {
                TextField("Paste a Spotify song, album or playlist link", text: $store.url)
                    .textFieldStyle(.roundedBorder).onSubmit(store.addURL)
                Button("Add to Queue", action: store.addURL).buttonStyle(.borderedProminent)
            }
            HStack {
                Text("Up Next · \(store.items.count)").font(.title3.bold())
                Spacer()
                Button("Open Music Folder", action: store.openOutput)
                Button("Start Queue", action: store.startQueue).buttonStyle(.borderedProminent)
                    .disabled(store.busy || !store.ready || !store.items.contains(where: { $0.state == "queued" }))
            }
            Text("Jobs are saved automatically. Completed means every expected track has a verified audio file; skipped and partial results remain visible.")
                .font(.caption).foregroundStyle(.secondary)
            if store.items.isEmpty {
                VStack(spacing: 12) {
                    Image(systemName: "music.note.list").font(.system(size: 40)).foregroundStyle(.tertiary)
                    Text("Your queue is waiting").font(.headline)
                    Text("Add a song, album or playlist. Your queue persists between launches.").foregroundStyle(.secondary)
                }.frame(maxWidth: .infinity).padding(.vertical, 60)
            }
            ForEach(store.items) { job in QueueRow(job: job).environmentObject(store) }
        }
    }
    var setup: some View {
        VStack(alignment: .leading, spacing: 20) {
            GroupBox {
                VStack(alignment: .leading, spacing: 18) {
                    component("Python & Zotify", detail: store.runtime, symbol: "shippingbox.fill")
                    Divider()
                    component("FFmpeg & FFprobe", detail: store.ffmpeg + "\n" + store.ffprobe, symbol: "waveform")
                    Divider()
                    HStack {
                        Button("Verify Installation") { store.operation("check") }.buttonStyle(.borderedProminent)
                        Button("Repair / Verify Runtime") { store.operation("repair") }
                        Button("Choose FFmpeg…", action: store.chooseFFmpeg)
                    }.disabled(store.busy)
                }.padding(14)
            }
            GroupBox {
                VStack(alignment: .leading, spacing: 14) {
                    Label(store.authState == "connected" ? "Connected to Spotify" : "Spotify · " + store.authState.replacingOccurrences(of: "_", with: " ").capitalized,
                          systemImage: store.authState == "connected" ? "checkmark.circle.fill" : "person.crop.circle").font(.headline)
                    if let username = store.username { Text("Signed in as " + username).font(.callout).textSelection(.enabled) }
                    if let date = store.authVerifiedAt { Text("Session verified " + Date(timeIntervalSince1970: date).formatted()).font(.caption).foregroundStyle(.secondary) }
                    if let problem = store.authError { Text(problem).font(.caption).foregroundStyle(.secondary) }
                    Text("Sign in through Spotify in your browser. Zotify keeps using its existing configuration and saved credentials. Your password is never entered in this app.")
                        .font(.callout).foregroundStyle(.secondary)
                    HStack {
                        Button("Sign In with Spotify") { store.operation("login") }.buttonStyle(.borderedProminent).disabled(store.busy)
                        Button("Check Connection") { store.operation("auth_check") }.disabled(store.busy)
                        if store.busy { Text("You can stop at any time.").font(.caption).foregroundStyle(.secondary) }
                    }
                }.frame(maxWidth: .infinity, alignment: .leading).padding(14)
            }
            DisclosureGroup("Advanced installation tools") {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Python, Zotify and FFmpeg are included in this app. Homebrew is optional. To update the bundled fork, install a rebuilt application.").font(.caption).foregroundStyle(.secondary)
                    Button("Install Homebrew FFmpeg…") {
                        let alert = NSAlert()
                        alert.messageText = "Install FFmpeg with Homebrew?"
                        alert.informativeText = "This optional action downloads software. The bundled FFmpeg remains preferred."
                        alert.addButton(withTitle: "Install"); alert.addButton(withTitle: "Cancel")
                        if alert.runModal() == .alertFirstButtonReturn { store.operation("install_ffmpeg") }
                    }.disabled(store.busy)
                }.padding(.top, 10)
            }
            Text("Configuration stays in your existing user folders. Bundled tools require no system Python, Git, Homebrew or Terminal.").font(.caption).foregroundStyle(.secondary)
        }
    }
    func component(_ title: String, detail: String, symbol: String) -> some View {
        HStack(spacing: 15) {
            Image(systemName: symbol).foregroundStyle(.pink).font(.title2).frame(width: 32)
            VStack(alignment: .leading, spacing: 5) {
                Text(title).font(.headline)
                Text(detail).font(.caption).foregroundStyle(.secondary).textSelection(.enabled).lineLimit(3)
            }
            Spacer()
        }
    }
    var codecChoices: [String] {
        let supported = ["copy", "ogg", "mp3", "opus", "aac", "vorbis"]
        return supported.contains(store.codec) ? supported : supported + [store.codec]
    }
    var preferences: some View {
        VStack(alignment: .leading, spacing: 22) {
            GroupBox {
                VStack(alignment: .leading, spacing: 20) {
                    Text("Save music to").font(.headline)
                    HStack {
                        TextField("Output folder", text: $store.output).textFieldStyle(.roundedBorder)
                        Button("Choose…", action: store.chooseOutput)
                    }
                    Picker("Audio format", selection: $store.codec) {
                        ForEach(codecChoices, id: \.self) { Text($0.uppercased()).tag($0) }
                    }
                    Picker("Download quality", selection: $store.quality) {
                        Text("Automatic").tag("auto"); Text("Normal").tag("normal"); Text("High").tag("high"); Text("Very High").tag("very-high")
                    }
                    Text("Available quality depends on your account. Legacy format selections are preserved; choose a supported format before downloading.").font(.caption).foregroundStyle(.secondary)
                    Button("Save Preferences", action: store.save).buttonStyle(.borderedProminent)
                }.padding(14)
            }.disabled(store.busy)
            Text("Other saved preference keys and upstream Zotify configuration are preserved.").font(.caption).foregroundStyle(.secondary)
        }
    }
    var activity: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("Backend output").font(.headline)
                Spacer()
                Button("Clear") { store.logs = "" }
            }
            Text(store.logs.isEmpty ? "No activity yet. Run Verify Installation from Setup to check every bundled component." : store.logs)
                .font(.system(size: 11, design: .monospaced)).textSelection(.enabled)
                .frame(maxWidth: .infinity, minHeight: 340, alignment: .topLeading)
                .padding(18).background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
        }
    }
}

struct SoulseekView: View {
    @EnvironmentObject var store: BackendStore
    var connected: Bool { store.soulseek?.state == "connected" }
    var results: [SoulseekResult] {
        (store.soulseek?.results ?? []).filter { store.soulFormat == "All" || $0.format == store.soulFormat }
    }
    var formats: [String] { ["All"] + Set((store.soulseek?.results ?? []).map(\.format)).sorted() }
    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            connection
            HStack(spacing: 10) {
                TextField("Artist, song title, or release", text: $store.soulQuery)
                    .textFieldStyle(.roundedBorder).onSubmit(search)
                Button("Search", action: search).buttonStyle(.borderedProminent)
                    .disabled(!connected || store.soulBusy || store.soulQuery.trimmingCharacters(in: .whitespacesAndNewlines).count < 3)
                if store.soulseek?.searchState == "searching" {
                    ProgressView().controlSize(.small)
                    Button("Stop Search") { store.soulAction("soul_stop_search") }.disabled(store.soulBusy)
                }
            }
            if !store.soulNotice.isEmpty { Text(store.soulNotice).font(.callout).foregroundStyle(.secondary) }
            if let detail = store.soulseek?.error { Text(detail).foregroundStyle(.red).textSelection(.enabled) }
            if let snapshot = store.soulseek {
                if !snapshot.transfers.isEmpty {
                    Text("Transfers").font(.title3.bold())
                    LazyVStack(spacing: 12) {
                        ForEach(snapshot.transfers) { transfer in
                            VStack(alignment: .leading, spacing: 8) {
                                HStack {
                                    Image(systemName: "arrow.down.circle").foregroundStyle(.pink)
                                    Text(transfer.title).font(.headline).textSelection(.enabled)
                                    Spacer()
                                    Text(transfer.state.capitalized).font(.caption).foregroundStyle(transfer.state == "failed" ? .red : .secondary)
                                }
                                Text("\(transfer.username) · \(bytes(transfer.bytesTransferred)) / \(bytes(transfer.size))").font(.caption).foregroundStyle(.secondary)
                                if !["completed", "skipped", "failed", "cancelled"].contains(transfer.state) {
                                    if let value = transfer.percent, transfer.state == "downloading" {
                                        ProgressView(value: value, total: 100)
                                        Text("\(Int(value))% · \(bytes(Int64(transfer.speed)))/s").font(.caption)
                                    } else { ProgressView().controlSize(.small) }
                                }
                                Text(transfer.detail).font(.caption).textSelection(.enabled)
                                HStack {
                                    if let path = transfer.savedPath {
                                        Text(path).font(.caption2).foregroundStyle(.secondary).textSelection(.enabled).lineLimit(2)
                                        Spacer()
                                        Button("Show in Finder") { store.reveal(path) }
                                    }
                                    if ["failed", "cancelled"].contains(transfer.state) {
                                        Button("Retry") { store.soulAction("soul_retry", extra: ["job_id": transfer.id]) }.disabled(!connected || store.soulBusy)
                                    } else if !["completed", "skipped"].contains(transfer.state) {
                                        Button("Cancel") { store.soulAction("soul_cancel", extra: ["job_id": transfer.id]) }
                                            .disabled(store.soulBusy || !snapshot.running || transfer.state == "cancelling")
                                    }
                                }
                            }.padding(16).background(.quaternary.opacity(0.3), in: RoundedRectangle(cornerRadius: 12))
                        }
                    }
                }
                HStack {
                    Text("Search Results · \(results.count)").font(.title3.bold())
                    Spacer()
                    Picker("Format", selection: $store.soulFormat) { ForEach(formats, id: \.self) { Text($0) } }.frame(width: 165)
                }
                if results.isEmpty {
                    Text(snapshot.searchState == "searching" ? "Waiting for peers to respond…" : snapshot.searchState == "completed" ? "No matching audio files were returned. Try another title or artist." : "Search by title or artist to see available audio files.")
                        .foregroundStyle(.secondary).padding(.vertical, 18)
                }
                LazyVStack(spacing: 0) {
                    ForEach(results) { result in
                        HStack(spacing: 14) {
                            Image(systemName: "music.note").frame(width: 30, height: 40).foregroundStyle(.pink)
                            VStack(alignment: .leading, spacing: 5) {
                                Text(result.title).font(.headline).textSelection(.enabled)
                                Text("\(result.username) · \(result.format) · \(bytes(result.size))" + (result.bitrate.map { " · \($0) kbps" } ?? ""))
                                    .font(.caption).foregroundStyle(.secondary)
                                Text(result.freeSlot ? "Free upload slot" : "Peer queue · \(result.queueLength)").font(.caption2).foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button("Download") { store.soulAction("soul_download", extra: ["result_id": result.id]) }
                                .disabled(!connected || store.soulBusy)
                        }.padding(.vertical, 12)
                        Divider()
                    }
                }
            }
        }.onAppear { store.soulAction("soul_status") }
    }
    var connection: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Label(connected ? "Connected to Soulseek" : (store.soulseek?.state ?? "disconnected").capitalized,
                      systemImage: connected ? "checkmark.circle.fill" : "network")
                    .font(.headline).foregroundStyle(connected ? .green : .primary)
                if let username = store.soulseek?.username { Text(username).font(.caption).foregroundStyle(.secondary) }
                Spacer()
                if store.soulBusy { ProgressView().controlSize(.small) }
                Button("Refresh") { store.soulAction("soul_status") }.disabled(store.soulBusy)
                if store.soulseek?.running == true {
                    Button("Disconnect") { store.soulAction("soul_disconnect") }.disabled(store.soulBusy)
                }
            }
            if !connected {
                HStack {
                    TextField("Soulseek username", text: $store.soulUsername).textFieldStyle(.roundedBorder)
                    SecureField("Password", text: $store.soulPassword).textFieldStyle(.roundedBorder).onSubmit(store.connectSoulseek)
                    Button("Connect", action: store.connectSoulseek).buttonStyle(.borderedProminent).disabled(store.soulBusy)
                }
                Toggle("Remember sign-in in macOS Keychain", isOn: $store.soulRemember).font(.caption)
                HStack {
                    Text("Connect with your Soulseek account. Leave the password empty to use a saved sign-in.").font(.caption).foregroundStyle(.secondary)
                    Spacer()
                    Button("Forget Saved Sign-in", action: store.forgetSoulseek).font(.caption)
                }
            }
            if store.soulseek?.running == true { Label("Bundled engine ready", systemImage: "checkmark.circle").font(.caption).foregroundStyle(.green) }
            Text("Downloads save under your music folder in Soulseek. Shared folders are empty.").font(.caption).foregroundStyle(.secondary)
            if store.soulseek?.running != true {
                Button("Verify Bundled Engine") { store.soulAction("soul_start") }.disabled(store.soulBusy)
            }
        }.padding(18).background(.pink.opacity(0.05), in: RoundedRectangle(cornerRadius: 14))
    }
    func search() { store.soulAction("soul_search", extra: ["query": store.soulQuery]) }
    func bytes(_ value: Int64) -> String { ByteCountFormatter.string(fromByteCount: value, countStyle: .file) }
}

struct QueueRow: View {
    @EnvironmentObject var store: BackendStore
    let job: QueueItem
    var artwork: URL? {
        guard let text = job.artworkUrl, let url = URL(string: text), url.scheme == "https",
              let host = url.host, host == "i.scdn.co" || host.hasSuffix(".spotifycdn.com") else { return nil }
        return url
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top, spacing: 14) {
                AsyncImage(url: artwork) { image in image.resizable().scaledToFill() }
                    placeholder: { Image(systemName: job.itemType == "playlist" ? "music.note.list" : "music.note").font(.title).foregroundStyle(.pink) }
                    .frame(width: 64, height: 64).background(.pink.opacity(0.08)).clipShape(RoundedRectangle(cornerRadius: 9))
                VStack(alignment: .leading, spacing: 5) {
                    Text(job.title.isEmpty ? job.itemType.capitalized + " · Metadata unavailable" : job.title).font(.headline)
                    Text(job.artist.isEmpty ? "Artist unavailable" : job.artist).font(.callout).foregroundStyle(.secondary)
                    Text(job.itemType.capitalized + " · " + (job.trackCount.map { "\($0) track\($0 == 1 ? "" : "s")" } ?? "Track count unknown"))
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Text(job.state.capitalized).font(.caption.bold()).foregroundStyle(job.state == "completed" ? Color.green : job.state == "failed" ? Color.red : Color.secondary)
            }
            Text(job.url).font(.caption2).foregroundStyle(.secondary).lineLimit(1).textSelection(.enabled)
            if job.active {
                VStack(alignment: .leading, spacing: 6) {
                    Text(job.currentTrack ?? "Preparing metadata and destination…").font(.caption)
                    if let percent = job.percent {
                        ProgressView(value: percent, total: 100)
                        Text("Track: \(Int(percent))% transferred · output verification pending").font(.caption2).foregroundStyle(.secondary)
                    } else { HStack { ProgressView().controlSize(.small); Text("Preparing / verifying; track percentage unavailable").font(.caption) } }
                    if let overall = job.overallPercent {
                        ProgressView(value: overall, total: 100)
                        Text("Overall: \(Int(overall))% · completes only after file verification").font(.caption2).foregroundStyle(.secondary)
                    } else { Text("Overall percentage unavailable until the track manifest is known").font(.caption2).foregroundStyle(.secondary) }
                }
            }
            if let detail = job.error { Text(detail).font(.callout).foregroundStyle(job.state == "failed" ? Color.red : Color.secondary).textSelection(.enabled) }
            if let detail = job.metadataError { Text(detail).font(.caption).foregroundStyle(.secondary) }
            if !job.files.isEmpty {
                DisclosureGroup("\(job.verifiedCount ?? 0) verified track outputs · \(job.files.count) saved files") {
                    ForEach(job.files) { file in
                        HStack {
                            Text(file.path).font(.caption).textSelection(.enabled)
                            Spacer()
                            Button("Open in Finder") { store.reveal(file.path) }
                        }.padding(.vertical, 4)
                    }
                }
            }
            if !job.tracks.isEmpty {
                DisclosureGroup("Track details") {
                    ForEach(Array(job.tracks.enumerated()), id: \.offset) { index, track in
                        VStack(alignment: .leading, spacing: 3) {
                            Text("\(index + 1). \(track.title ?? "Unknown track") · \(track.state ?? "pending")").font(.caption)
                            if let detail = track.error { Text(detail).font(.caption2).foregroundStyle(.secondary) }
                        }.frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 3)
                    }
                }
            }
            HStack {
                if job.state == "queued" || job.active { Button("Cancel") { store.cancelJob(job) } }
                if ["failed", "cancelled", "skipped"].contains(job.state) { Button("Retry") { store.retry(job) }.disabled(store.busy) }
                Button("Fetch Details") { store.metadata(job) }.disabled(store.busy || store.authState != "connected")
                Spacer()
                if !job.active { Button("Remove") { store.remove(job) } }
            }.font(.caption)
        }.padding(18).background(.background, in: RoundedRectangle(cornerRadius: 12))
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    var store: BackendStore?
    func applicationDidFinishLaunching(_ notification: Notification) {
        if let iconURL = Bundle.main.url(forResource: "Zotify", withExtension: "icns"), let icon = NSImage(contentsOf: iconURL) {
            NSApp.applicationIconImage = icon
        }
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
    }
    @MainActor func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if store?.burner.burning == true {
            let alert = NSAlert()
            alert.messageText = "A disc is being written"
            alert.informativeText = "Finish the burn or stop it in the disc progress window before quitting."
            alert.runModal()
            return .terminateCancel
        }
        store?.burner.cancelPreparation()
        if store?.busy == true {
            let alert = NSAlert()
            alert.messageText = "Stop the current operation and quit?"
            alert.addButton(withTitle: "Stop and Quit"); alert.addButton(withTitle: "Keep Working")
            if alert.runModal() != .alertFirstButtonReturn { return .terminateCancel }
        }
        store?.shutdown()
        return .terminateNow
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

#if !NATIVE_PROTOCOL_TEST
@main struct ZotifyDesktopApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var store = BackendStore()
    init() { signal(SIGPIPE, SIG_IGN) }
    var body: some Scene {
        WindowGroup("Zotify Desktop") {
            ContentView().environmentObject(store).onAppear { delegate.store = store }
        }.defaultSize(width: 1080, height: 740)
        .commands {
            CommandGroup(replacing: .newItem) { }
            CommandMenu("Music Tools") {
                Button("Verify Installation") { store.operation("check") }.disabled(store.busy)
                Button("Open Music Folder", action: store.openOutput)
            }
        }
    }
}

#endif
