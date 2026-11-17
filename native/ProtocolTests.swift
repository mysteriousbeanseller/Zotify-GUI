import Foundation
import AppKit
import DiscRecording
import DiscRecordingUI

@main struct NativeProtocolTests {
    @MainActor static func main() {
        if CommandLine.arguments.count > 1 {
            let icon = NSImage(contentsOfFile: CommandLine.arguments[1])!
            let sizes = Set(icon.representations.map { $0.pixelsWide })
            precondition(sizes.contains(1024) && sizes.contains(16) && sizes.count >= 7)
            print("macOS NSImage decoded the supplied ICNS at standard and retina resolutions")
        }
        let store = BackendStore(startBackend: false)
        store.consume(["event": "authentication", "authentication": ["state": "connected", "verified": false, "username": "unverified"]])
        precondition(store.authState == "error" && store.username == nil)
        store.consume(["event": "authentication", "authentication": ["state": "connected", "verified": true, "username": "fixture-user", "verified_at": 123.0]])
        precondition(store.authState == "connected" && store.username == "fixture-user")
        var job: [String: Any] = ["id": "fixture-job", "url": "https://open.spotify.com/album/AAAAAAAAAAAAAAAAAAAAAA", "item_type": "album", "title": "Fixture Album", "artist": "Fixture Artist", "track_count": 3, "state": "queued", "tracks": [], "files": [], "artwork_url": "https://i.scdn.co/image/fixture"]
        store.consume(["event": "job", "job": job])
        precondition(store.items.count == 1 && store.items[0].title == "Fixture Album" && store.items[0].trackCount == 3)
        store.consume(["event": "progress", "job_id": "fixture-job", "state": "downloading", "percent": 30.0, "overall_percent": 10.0, "current_track": "Track 1"])
        precondition(store.items[0].percent == 30 && store.items[0].state == "downloading")
        store.consume(["event": "result", "action": "download", "ok": true])
        precondition(store.items[0].state != "completed" && !store.message.contains("completed"))
        job["state"] = "completed"
        store.consume(["event": "job", "job": job])
        precondition(store.items[0].state == "failed", "Missing output proof must never display completed")
        job["state"] = "failed"; job["verified_count"] = 1; job["error"] = "Partial result: 1 of 3 outputs verified"
        job["files"] = [["path": "/tmp/fixture/saved.ogg", "existed_before": false, "changed": true]]
        store.consume(["event": "job", "job": job])
        precondition(store.items[0].state == "failed" && store.items[0].files.count == 1)
        job["state"] = "completed"; job["track_count"] = 1; job["verified_count"] = 1
        store.consume(["event": "job", "job": job])
        precondition(store.items[0].state == "completed")
        store.consume(["event": "authentication", "authentication": ["state": "disconnected", "verified": false]])
        precondition(store.username == nil && store.authState == "disconnected")
        store.appendLog("access_token=fixture-secret")
        precondition(!store.logs.contains("fixture-secret"))
        let soulState: [String: Any] = ["engine_available": true, "running": true, "state": "disconnected", "search_state": "idle", "results": [], "transfers": []]
        store.consume(["event": "soulseek", "data": soulState])
        precondition(store.soulseek?.state == "disconnected" && store.soulseek?.engineAvailable == true)
        var withTransfer = soulState
        withTransfer["transfers"] = [["id": "transfer", "username": "peer", "title": "Song.flac", "size": 100, "state": "completed", "percent": 100, "bytes_transferred": 100, "speed": 12, "saved_path": "/nonexistent-soulseek-test-file.flac", "detail": "Unverified"]]
        store.consume(["event": "soulseek", "data": withTransfer])
        precondition(store.soulseek?.transfers[0].state == "failed" && store.soulseek?.transfers[0].savedPath == nil)
        precondition(CDBurner.sectors(for: [60, 60]) == 9300)
        precondition(CDBurner.sectors(for: [1]) == 450)
        precondition(CDBurner.sectors(for: [.infinity]) == UInt64.max)
        precondition(!CDBurner.suitableMedia([DRDeviceMediaClassKey: DRDeviceMediaClassDVD, DRDeviceMediaIsBlankKey: true, DRDeviceMediaBlocksFreeKey: 999999], required: 100))
        precondition(!CDBurner.suitableMedia([DRDeviceMediaClassKey: DRDeviceMediaClassCD, DRDeviceMediaIsBlankKey: false, DRDeviceMediaBlocksFreeKey: 999999], required: 100))
        precondition(!CDBurner.suitableMedia([DRDeviceMediaClassKey: DRDeviceMediaClassCD, DRDeviceMediaIsBlankKey: true, DRDeviceMediaBlocksFreeKey: 10], required: 100))
        precondition(CDBurner.suitableMedia([DRDeviceMediaClassKey: DRDeviceMediaClassCD, DRDeviceMediaIsBlankKey: true, DRDeviceMediaBlocksFreeKey: 999999], required: 100))
        let burner = CDBurner(persist: false)
        precondition(burner.capacityError != nil)
        burner.tracks = [CDTrack(id: UUID(), path: "/track1", title: "First", duration: 60), CDTrack(id: UUID(), path: "/track2", title: "Second", duration: 120)]
        precondition(burner.capacityError == nil)
        precondition(!burner.canOpenBurnSetup, "Unprepared audio must not open burn setup")
        burner.prepared = true
        burner.driveNames = []
        precondition(burner.canOpenBurnSetup, "An empty discovery cache must not prevent recorder selection")
        burner.driveNames = ["Fixture USB writer"]
        precondition(burner.canOpenBurnSetup)
        burner.driveNames = []
        precondition(burner.canOpenBurnSetup, "Disconnecting a device must still allow setup to explain what is needed")
        burner.preparing = true
        precondition(!burner.canOpenBurnSetup)
        burner.preparing = false
        burner.burning = true
        precondition(!burner.canOpenBurnSetup)
        burner.burning = false

        burner.move(0, by: 1)
        precondition(burner.tracks[0].title == "Second")
        precondition(!burner.canOpenBurnSetup, "Reordering invalidates prepared track layout")
        burner.remove(burner.tracks[0].id)
        precondition(burner.tracks.count == 1)
        burner.tracks = [CDTrack(id: UUID(), path: "/long", title: "Too long", duration: 4900)]
        precondition(burner.capacityError != nil)
        let cancelled = CDAudioTask(); cancelled.cancel()
        do { _ = try cancelled.run(URL(fileURLWithPath: "/unreachable-test-tool"), arguments: []); preconditionFailure("Cancellation must prevent tool execution") } catch {}
        if CommandLine.arguments.count > 3 {
            do {
                let ffmpeg = URL(fileURLWithPath: CommandLine.arguments[2])
                let probe = URL(fileURLWithPath: CommandLine.arguments[3])
                let directory = FileManager.default.temporaryDirectory.appendingPathComponent("Zotify-CD-Test-" + UUID().uuidString)
                try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
                defer { try? FileManager.default.removeItem(at: directory) }
                let source = directory.appendingPathComponent("fixture.mp3")
                let output = directory.appendingPathComponent("prepared.aiff")
                let task = CDAudioTask()
                _ = try task.run(ffmpeg, arguments: ["-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-ar", "48000", "-ac", "1", source.path])
                let sourceDuration = try task.duration(of: source, probe: probe)
                precondition(sourceDuration > 0 && sourceDuration < 2)
                try task.convert(source, to: output, ffmpeg: ffmpeg)
                let preparedDuration = try task.duration(of: output, probe: probe)
                precondition(preparedDuration >= 4)
                let data = try task.run(probe, arguments: ["-v", "error", "-show_entries", "stream=sample_rate,channels,codec_name", "-of", "json", output.path])
                let metadata = try JSONSerialization.jsonObject(with: data) as! [String: Any]
                let stream = (metadata["streams"] as! [[String: Any]])[0]
                precondition(stream["sample_rate"] as? String == "44100" && stream["channels"] as? Int == 2 && stream["codec_name"] as? String == "pcm_s16be")
                let track = DRTrack(forAudioFile: output.path)
                precondition(track != nil && track!.estimateLength() >= 300)
                print("CD media tests passed: synthetic MP3 conversion, 44.1 kHz 16-bit stereo AIFF, minimum duration, native DRTrack creation")
            } catch { fatalError("CD media test failed: \(error.localizedDescription)") }
        }
        print("Soulseek protocol and CD capacity, ordering, media safety, cancellation tests passed")
        print("Native protocol tests passed: auth states, metadata decoding, real/unknown progress, missing/partial/verified outputs, secret suppression")
    }
}
