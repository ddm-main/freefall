import Foundation
import Testing
@testable import FreefallCore

/// Each brain start used to replace brain.log, including the automatic
/// restart after the brain stopped, so the error that stopped it was gone.
@Suite struct BrainLogsTests {
    func tempLog() -> (URL, () -> Void) {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("brainlogs-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return (dir.appendingPathComponent("brain.log"), { try? FileManager.default.removeItem(at: dir) })
    }

    func read(_ url: URL) -> String? { try? String(contentsOf: url, encoding: .utf8) }

    func mode(_ url: URL) -> Int? {
        (try? FileManager.default.attributesOfItem(atPath: url.path)[.posixPermissions] as? NSNumber)?.intValue
    }

    @Test func previousNamesAreNumberedBeforeTheExtension() {
        let log = URL(fileURLWithPath: "/tmp/x/brain.log")
        #expect(BrainLogs.previous(log).map(\.lastPathComponent) == ["brain.1.log", "brain.2.log", "brain.3.log"])
        #expect(BrainLogs.previous(log, keep: 0).isEmpty)
    }

    @Test func aRestartKeepsTheLogThatHeldTheError() throws {
        let (log, done) = tempLog()
        defer { done() }
        BrainLogs.rotate(log)
        #expect(read(log) == "")
        try "Traceback (most recent call last):\nImportError: python-socks is required\n".write(to: log, atomically: true, encoding: .utf8)
        BrainLogs.rotate(log)  // the automatic restart
        #expect(read(log) == "", "the new run starts empty")
        #expect(read(BrainLogs.previous(log)[0])?.contains("python-socks") == true)
        #expect(mode(log) == 0o600)
    }

    @Test func onlyTheLastThreeAreKeptAndAllStayPrivate() throws {
        let (log, done) = tempLog()
        defer { done() }
        for run in 1...5 {
            BrainLogs.rotate(log)
            try "run \(run)\n".write(to: log, atomically: false, encoding: .utf8)
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: log.path)
        }
        BrainLogs.rotate(log)
        let older = BrainLogs.previous(log)
        #expect(older.map(read) == ["run 5\n", "run 4\n", "run 3\n"])
        #expect(!FileManager.default.fileExists(atPath: log.deletingLastPathComponent().appendingPathComponent("brain.4.log").path))
        for url in [log] + older { #expect(mode(url) == 0o600, "\(url.lastPathComponent)") }
    }

    @Test func anEmptyLogIsNotMovedAside() {
        let (log, done) = tempLog()
        defer { done() }
        BrainLogs.rotate(log)
        BrainLogs.rotate(log)  // started and stopped with nothing said
        #expect(!FileManager.default.fileExists(atPath: BrainLogs.previous(log)[0].path))
    }
}
