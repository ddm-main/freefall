import AppKit
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Opt-in (FREEFALL_LIVE_AX=1, Accessibility allowed): the real AX path
/// against FixtureApp, which never activates itself. It finds the fixture's
/// password field, then stops the app (SIGSTOP, as a hung app) and checks
/// that neither the focused-element probe nor the scan stalls capture.
/// Captures nothing and sends nothing anywhere.
@Suite struct SecureFieldMaskLiveTests {
    static let enabled = ProcessInfo.processInfo.environment["FREEFALL_LIVE_AX"] == "1" && AXIsProcessTrusted()

    static var fixture: URL {
        URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent(".build/debug/FixtureApp")
    }

    @Test(.enabled(if: SecureFieldMaskLiveTests.enabled)) func aStoppedAppNeverStallsCapture() throws {
        let p = Process()
        p.executableURL = Self.fixture
        // The More popover holds the passcode field; it opens at launch.
        p.environment = ProcessInfo.processInfo.environment.merging(["FIXTURE_SCENARIO": "popover"]) { _, new in new }
        try p.run()
        defer {
            kill(p.processIdentifier, SIGCONT)
            p.terminate()
            p.waitUntilExit()
        }
        let pid = p.processIdentifier
        // Its window comes up: the scan finds the passcode field, bounds only.
        var found: [CGRect] = []
        let up = Date().addingTimeInterval(10)
        while found.isEmpty && Date() < up {
            usleep(200_000)
            found = SecureFieldMask.scanSecure(pid: pid).rects
        }
        #expect(!found.isEmpty, "the fixture's password field is found")
        #expect(found.allSatisfy { $0.width > 0 && $0.height > 0 && $0.minX.isFinite && $0.minY.isFinite })

        let running = SecureFieldMask.probeFocused(.app(pid))
        kill(pid, SIGSTOP)
        var t = Date()
        let focus = SecureFieldMask.probeFocused(.app(pid))
        let probeTime = Date().timeIntervalSince(t)
        #expect(focus == .unknown, "a hung app cannot be checked, so the frame is held")
        #expect(probeTime < 0.25, "probe took \(probeTime) s")

        // The next frames while the old probe may still be stuck: held at once.
        let mask = SecureFieldMask()
        mask.background = { _ in }
        t = Date()
        for _ in 0..<10 { #expect(mask.verdict(.app(pid)) == .hold(.focusedUnknown)) }
        let tenFrames = Date().timeIntervalSince(t)
        #expect(tenFrames < 1.5, "ten held frames took \(tenFrames) s")

        t = Date()
        _ = SecureFieldMask.scanSecure(pid: pid)
        let scanTime = Date().timeIntervalSince(t)
        #expect(scanTime < 1.0, "scan of a hung app took \(scanTime) s")
        print("live AX: found \(found.count) field(s); focused while running: \(running); stopped app: probe \(probeTime) s, 10 frames \(tenFrames) s, scan \(scanTime) s")
    }
}
