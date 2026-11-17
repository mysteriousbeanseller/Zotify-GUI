import AppKit
import SwiftUI
import DiscRecording
import DiscRecordingUI
import UniformTypeIdentifiers

struct CDTrack: Codable, Identifiable {
    let id: UUID
    let path: String
    let title: String
    let duration: Double
}

enum CDBurnError: LocalizedError {
    case message(String)
    var errorDescription: String? { if case .message(let text) = self { return text }; return nil }
}

// Runs only bundled media tools. Cancellation is shared by probing and conversion.
final class CDAudioTask: @unchecked Sendable {
    private let lock = NSLock()
    private var process: Process?
    private var cancelled = false

    func cancel() {
        lock.lock(); cancelled = true; let running = process; lock.unlock()
        if running?.isRunning == true { running?.terminate() }
    }
    func run(_ executable: URL, arguments: [String]) throws -> Data {
        lock.lock()
        if cancelled { lock.unlock(); throw CDBurnError.message("Preparation cancelled") }
        let child = Process()
        child.executableURL = executable
        child.arguments = arguments
        let output = Pipe()
        child.standardInput = FileHandle.nullDevice
        child.standardOutput = output
        child.standardError = FileHandle.nullDevice
        process = child
        do { try child.run() } catch { process = nil; lock.unlock(); throw error }
        lock.unlock()
        // Consume while the process is running so a full pipe cannot deadlock it.
        let data = output.fileHandleForReading.readDataToEndOfFile()
        child.waitUntilExit()
        lock.lock(); process = nil; let stopped = cancelled; lock.unlock()
        if stopped { throw CDBurnError.message("Preparation cancelled") }
        guard child.terminationStatus == 0 else {
            throw CDBurnError.message("The audio tool could not process this file. Check that the file is readable and has enough free disk space.")
        }
        return data
    }
    func duration(of file: URL, probe: URL) throws -> Double {
        let data = try run(probe, arguments: ["-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type:format=duration", "-of", "json", file.path])
        let object = try JSONSerialization.jsonObject(with: data) as? [String: Any]
        let streams = object?["streams"] as? [[String: Any]] ?? []
        let format = object?["format"] as? [String: Any] ?? [:]
        guard streams.contains(where: { $0["codec_type"] as? String == "audio" }),
              let text = format["duration"] as? String, let seconds = Double(text), seconds.isFinite, seconds > 0 else {
            throw CDBurnError.message("A readable audio track with a known duration is required.")
        }
        return seconds
    }
    func convert(_ source: URL, to destination: URL, ffmpeg: URL) throws {
        _ = try run(ffmpeg, arguments: ["-hide_banner", "-loglevel", "error", "-nostdin", "-n", "-i", source.path,
            "-map", "0:a:0", "-vn", "-map_metadata", "-1", "-af", "apad=whole_dur=4", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16be", destination.path])
    }
}

@MainActor final class CDBurner: NSObject, ObservableObject, NSWindowDelegate {
    @Published var tracks: [CDTrack] = []
    @Published var minutes = 80
    @Published var preparing = false
    @Published var burning = false
    @Published var prepared = false
    @Published var preparationProgress = 0.0
    @Published var message = "Add audio files or verified downloads to make an Audio CD."
    @Published var driveNames: [String] = []
    @Published var error: String?
    private let storage: URL?
    private var task: CDAudioTask?
    private var staging: URL?
    private var preparedTracks: [DRTrack] = []
    private var burn: DRBurn?
    private var progressPanel: DRBurnProgressPanel?
    private var burnTimer: Timer?

    init(persist: Bool = true) {
        storage = persist ? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Zotify Desktop/cd-project.json") : nil
        super.init()
        if let storage = storage, FileManager.default.fileExists(atPath: storage.path) {
            do { tracks = try JSONDecoder().decode([CDTrack].self, from: Data(contentsOf: storage)) }
            catch { self.error = "The saved CD project could not be read. Its original file was preserved." }
        }
        refreshDrives()
    }
    static func sectors(for durations: [Double]) -> UInt64 {
        guard durations.count <= 99, durations.allSatisfy({ $0.isFinite && $0 > 0 && $0 <= 86400 }) else { return UInt64.max }
        return durations.reduce(0) { total, duration in total + UInt64(ceil(max(4, duration) * 75)) + 150 }
    }
    var requiredSectors: UInt64 { Self.sectors(for: tracks.map(\.duration)) }
    var capacitySectors: UInt64 { UInt64(minutes * 60 * 75) }
    var capacityError: String? {
        if tracks.isEmpty { return "Add at least one audio track." }
        if tracks.count > 99 { return "Audio CDs support at most 99 tracks." }
        if tracks.contains(where: { !$0.duration.isFinite || $0.duration <= 0 }) { return "Every track needs a valid audio duration." }
        if requiredSectors > capacitySectors { return "The track list exceeds the selected CD capacity. Remove tracks or choose a larger disc." }
        return nil
    }
    // Recorder discovery is asynchronous and changes when USB devices are attached.
    // It must not gate access to the system setup panel, which owns final device selection.
    var canOpenBurnSetup: Bool {
        prepared && !preparing && !burning && capacityError == nil
    }
    func refreshDrives() {
        let discovered = (DRDevice.devices() as? [DRDevice] ?? []).map { device in
            let info = device.info() as NSDictionary
            return info[DRDeviceProductNameKey] as? String ?? "Optical disc recorder"
        }
        if discovered != driveNames {
            driveNames = discovered
        }
    }
    func persist() {
        guard let storage = storage else { return }
        do {
            try FileManager.default.createDirectory(at: storage.deletingLastPathComponent(), withIntermediateDirectories: true)
            try JSONEncoder().encode(tracks).write(to: storage, options: .atomic)
        } catch { self.error = "The CD project could not be saved. \(error.localizedDescription)" }
    }
    func invalidatePreparation() {
        prepared = false
        preparedTracks = []
        if let staging = staging { try? FileManager.default.removeItem(at: staging) }
        staging = nil
        message = tracks.isEmpty ? "Add audio files or verified downloads to make an Audio CD." : "Track list changed. Prepare audio before burning."
    }
    func add(_ urls: [URL], probe: URL) {
        guard !preparing && !burning else { return }
        let existing = Set(tracks.map(\.path))
        let unique = Array(NSOrderedSet(array: urls.map { $0.resolvingSymlinksInPath() })) as? [URL] ?? []
        let additions = unique.filter { !existing.contains($0.path) }
        if additions.isEmpty { message = "These files are already in the CD project."; return }
        invalidatePreparation()
        preparing = true
        preparationProgress = 0
        let audio = CDAudioTask(); task = audio
        message = "Reading audio files…"
        DispatchQueue.global(qos: .userInitiated).async {
            var accepted: [CDTrack] = []
            var failures: [String] = []
            for (index, url) in additions.enumerated() {
                do {
                    let duration = try audio.duration(of: url, probe: probe)
                    accepted.append(CDTrack(id: UUID(), path: url.path, title: url.deletingPathExtension().lastPathComponent, duration: duration))
                } catch { failures.append("\(url.lastPathComponent) — \(error.localizedDescription)") }
                DispatchQueue.main.async { self.preparationProgress = Double(index+1) / Double(additions.count) }
            }
            DispatchQueue.main.async {
                self.tracks.append(contentsOf: accepted)
                self.persist()
                self.preparing = false
                self.task = nil
                self.message = "Added \(accepted.count) audio tracks"
                if !failures.isEmpty { self.error = failures.joined(separator: "\n") }
            }
        }
    }
    func chooseFiles(probe: URL) {
        let panel = NSOpenPanel()
        panel.title = "Add audio files to CD"
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.allowedContentTypes = ["mp3", "flac", "wav", "aiff", "aif", "ogg", "opus", "m4a", "aac", "alac", "wma"].compactMap { UTType(filenameExtension: $0) }
        if panel.runModal() == .OK { add(panel.urls, probe: probe) }
    }
    func move(_ index: Int, by offset: Int) {
        let target = index + offset
        guard tracks.indices.contains(index), tracks.indices.contains(target), !preparing, !burning else { return }
        tracks.swapAt(index, target); invalidatePreparation(); persist()
    }
    func remove(_ id: UUID) {
        guard !preparing && !burning else { return }
        tracks.removeAll { $0.id == id }; invalidatePreparation(); persist()
    }
    func prepare(ffmpeg: URL, probe: URL) {
        guard !preparing && !burning else { return }
        if let detail = capacityError { error = detail; return }
        invalidatePreparation()
        let files = tracks
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("Zotify-Audio-CD-" + UUID().uuidString)
        do { try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true) }
        catch { self.error = error.localizedDescription; return }
        staging = directory
        preparing = true
        preparationProgress = 0
        let audio = CDAudioTask(); task = audio
        message = "Preparing CD audio…"
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                for (index, file) in files.enumerated() {
                    let output = directory.appendingPathComponent(String(format: "%02d.aiff", index+1))
                    try audio.convert(URL(fileURLWithPath: file.path), to: output, ffmpeg: ffmpeg)
                    let duration = try audio.duration(of: output, probe: probe)
                    guard abs(duration - max(4, file.duration)) < 2 else { throw CDBurnError.message("A converted track's duration changed. Add the source file again.") }
                    DispatchQueue.main.async { self.preparationProgress = Double(index+1) / Double(files.count) }
                }
                DispatchQueue.main.async {
                    let layout = files.indices.compactMap { DRTrack(forAudioFile: directory.appendingPathComponent(String(format: "%02d.aiff", $0+1)).path) }
                    guard layout.count == files.count else {
                        self.failPreparation("macOS could not create every CD audio track."); return
                    }
                    self.preparedTracks = layout
                    self.prepared = true
                    self.preparing = false
                    self.task = nil
                    self.refreshDrives()
                    self.message = "CD audio prepared · 44.1 kHz, 16-bit stereo"
                }
            } catch { DispatchQueue.main.async { self.failPreparation(error.localizedDescription) } }
        }
    }
    func failPreparation(_ detail: String) {
        preparing = false; task = nil; invalidatePreparation(); message = detail; error = detail
    }
    func cancelPreparation() { task?.cancel() }
    func burnCD() {
        guard canOpenBurnSetup else { return }
        refreshDrives()
        let setup = DRBurnSetupPanel()
        setup.delegate = self
        setup.setCanSelectAppendableMedia(false)
        setup.setCanSelectTestBurn(false)
        setup.setDefaultButtonTitle("Burn Audio CD")
        guard setup.run() == NSApplication.ModalResponse.OK.rawValue, let burn = setup.burnObject() else { return }
        var properties = burn.properties() as? [String: Any] ?? [:]
        properties[DRBurnVerifyDiscKey] = true
        burn.setProperties(properties)
        self.burn = burn
        burning = true
        message = "Burning Audio CD…"
        let panel = DRBurnProgressPanel()
        panel.delegate = self
        progressPanel = panel
        panel.setVerboseProgressStatus(true)
        panel.begin(for: burn, layout: preparedTracks)
        burnTimer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            DispatchQueue.main.async { self?.updateBurnStatus() }
        }
    }
    func updateBurnStatus() {
        guard let burn = burn else { return }
        let status = burn.status() as NSDictionary
        let state = status[DRStatusStateKey] as? String ?? "Burning"
        message = state == DRStatusStateDone ? "Audio CD burn finished" : state
    }
    static func suitableMedia(_ media: [String: Any], required: UInt64) -> Bool {
        let capacity = (media[DRDeviceMediaBlocksFreeKey] as? NSNumber)?.uint64Value ?? 0
        return media[DRDeviceMediaClassKey] as? String == DRDeviceMediaClassCD
            && media[DRDeviceMediaIsBlankKey] as? Bool == true && capacity >= required
    }
    @objc override func setupPanel(_ panel: DRSetupPanel, deviceContainsSuitableMedia device: DRDevice,
                          promptString prompt: AutoreleasingUnsafeMutablePointer<NSString?>) -> Bool {
        let status = device.status() as NSDictionary
        let media = status[DRDeviceMediaInfoKey] as? [String: Any] ?? [:]
        let actual = preparedTracks.reduce(UInt64(0)) { $0 + UInt64($1.estimateLength()) + UInt64($1.preGap().sectors()) }
        guard Self.suitableMedia(media, required: max(requiredSectors, actual)) else {
            prompt.pointee = "Insert a blank CD-R or CD-RW with enough capacity for this project."
            return false
        }
        return true
    }
    @objc override func burnProgressPanel(_ panel: DRBurnProgressPanel, burnDidFinish burn: DRBurn) -> Bool {
        let status = burn.status() as NSDictionary
        let succeeded = status[DRStatusStateKey] as? String == DRStatusStateDone
        burning = false
        burnTimer?.invalidate(); burnTimer = nil
        message = succeeded ? "Audio CD burn finished" : "The burn stopped or failed. Check the disc and the recorder."
        if !succeeded { error = message }
        self.burn = nil
        // Retain the prepared files for another disc until the project changes.
        return false // Keep the system panel's detailed result and error handling.
    }
}

struct CDBurningView: View {
    @ObservedObject var burner: CDBurner
    @EnvironmentObject var store: BackendStore
    private let deviceRefresh = Timer.publish(every: 2, on: .main, in: .common).autoconnect()
    var resources: URL { Bundle.main.resourceURL! }
    var ffmpeg: URL { resources.appendingPathComponent("bin/ffmpeg") }
    var probe: URL { resources.appendingPathComponent("bin/ffprobe") }
    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            HStack {
                Label("Audio CD", systemImage: "opticaldisc").font(.title3.bold())
                Spacer()
                Picker("Disc capacity", selection: $burner.minutes) { Text("74 minutes").tag(74); Text("80 minutes").tag(80) }.frame(width: 220)
                    .disabled(burner.preparing || burner.burning)
            }
            HStack {
                Button("Prepare Audio CD") { burner.prepare(ffmpeg: ffmpeg, probe: probe) }
                    .disabled(burner.capacityError != nil || burner.preparing || burner.burning)
                Button("Burn Audio CD…", action: burner.burnCD).buttonStyle(.borderedProminent)
                    .disabled(!burner.canOpenBurnSetup)
            }
            Text("\(burner.tracks.count) tracks · \(duration(Double(burner.requiredSectors) / 75)) / \(burner.minutes) minutes").font(.callout)
            ProgressView(value: min(Double(burner.requiredSectors), Double(burner.capacitySectors)), total: Double(burner.capacitySectors)).tint(burner.capacityError == nil ? .pink : .orange)
            HStack {
                Button("Add Audio Files…") { burner.chooseFiles(probe: probe) }
                Button("Add Verified Downloads") {
                    let spotify = store.items.flatMap(\.files).map { URL(fileURLWithPath: $0.path) }
                    let soulseek = (store.soulseek?.transfers ?? []).compactMap(\.savedPath).map { URL(fileURLWithPath: $0) }
                    burner.add(spotify + soulseek, probe: probe)
                }
                Spacer()
                Button("Refresh Drives", action: burner.refreshDrives)
            }.disabled(burner.preparing || burner.burning)
            if burner.driveNames.isEmpty {
                Label("macOS is waiting for a CD writer. After preparation, open Burn Audio CD to select a recorder and check the disc.", systemImage: "cable.connector").foregroundStyle(.secondary)
            } else { Text(burner.driveNames.joined(separator: " · ")).font(.callout) }
            if let detail = burner.capacityError, !burner.tracks.isEmpty { Text(detail).foregroundStyle(.orange) }
            LazyVStack(spacing: 0) {
                ForEach(Array(burner.tracks.enumerated()), id: \.element.id) { index, track in
                    HStack {
                        Text("\(index+1)").monospacedDigit().foregroundStyle(.secondary).frame(width: 28)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(track.title).font(.headline)
                            Text(track.path).font(.caption2).foregroundStyle(.secondary).lineLimit(1).textSelection(.enabled)
                        }
                        Spacer()
                        Text(duration(track.duration)).monospacedDigit().font(.caption)
                        Button { burner.move(index, by: -1) } label: { Image(systemName: "arrow.up") }.help("Move track up").disabled(index == 0)
                        Button { burner.move(index, by: 1) } label: { Image(systemName: "arrow.down") }.help("Move track down").disabled(index == burner.tracks.count-1)
                        Button("Remove") { burner.remove(track.id) }
                    }.padding(.vertical, 12).disabled(burner.preparing || burner.burning)
                    Divider()
                }
            }
            if burner.preparing {
                ProgressView(value: burner.preparationProgress)
                Button("Cancel Preparation", action: burner.cancelPreparation)
            }
            Text(burner.message).font(.callout).textSelection(.enabled)
        }.onAppear { burner.refreshDrives(); store.soulAction("soul_status") }
        .onReceive(deviceRefresh) { _ in burner.refreshDrives() }
        .alert("Audio CD", isPresented: Binding(get: { burner.error != nil }, set: { if !$0 { burner.error = nil } })) {
            Button("OK") { burner.error = nil }
        } message: { Text(burner.error ?? "") }
    }
    func duration(_ seconds: Double) -> String {
        guard seconds.isFinite && seconds >= 0 && seconds < 1_000_000 else { return "Over capacity" }
        return String(format: "%d:%02d", Int(seconds) / 60, Int(seconds) % 60) }
}
