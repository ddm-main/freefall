import AppKit
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// FixtureApp opens a popover or its in-window Actions menu (AXMenu, as web
/// and Electron apps draw menus) by itself (FIXTURE_SCENARIO), never
/// activated and with no input from the test. The real AX walk must
/// list what is in it first, marked with its layer, ahead of the window's
/// own "Archive" button; never list the popover's password field; and read
/// nothing but FixtureApp.
/// Opt in:
///
///   FREEFALL_CONFIG=debug app/scripts/bundle.sh
///   FREEFALL_E2E_TRANSIENT=1 app/scripts/test.sh --filter TransientTargetsEndToEndTests
@Suite(.serialized) struct TransientTargetsEndToEndTests {
    static let env = ProcessInfo.processInfo.environment
    static let fixture = BrainProcessTests.root + "/app/build/FixtureApp.app"
    static var enabled: Bool {
        env["FREEFALL_E2E_TRANSIENT"] == "1" && FileManager.default.fileExists(atPath: fixture) && AXIsProcessTrusted()
    }

    func run(_ path: String, _ args: [String]) throws {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = args
        try p.run()
        p.waitUntilExit()
    }

    func launch(_ scenario: String) async throws -> NSRunningApplication {
        try run("/usr/bin/pkill", ["-x", "FixtureApp"])
        try await Task.sleep(nanoseconds: 300_000_000)
        try run("/usr/bin/open", ["-g", "-n", "--env", "FIXTURE_SCENARIO=\(scenario)", Self.fixture])
        for _ in 0..<50 {
            try await Task.sleep(nanoseconds: 100_000_000)
            if let app = NSRunningApplication.runningApplications(withBundleIdentifier: "ai.freefall.fixture").first { return app }
        }
        throw CocoaError(.featureUnsupported)
    }

    /// The whole main display: the popover and the menu may reach past the window.
    var mapping: Mapping {
        let b = CGDisplayBounds(CGMainDisplayID())
        return Mapping(shotW: Int(b.width), shotH: Int(b.height),
                       display: DisplayGeometry(id: CGMainDisplayID(), x: b.minX, y: b.minY, widthPt: b.width, heightPt: b.height, scale: 1))
    }

    /// Read the table until `ready` holds (the app builds its tree a moment after it opens something).
    func table(_ app: NSRunningApplication, until ready: ([ElementEntry<AXNode>]) -> Bool) async throws -> [ElementEntry<AXNode>] {
        var entries: [ElementEntry<AXNode>] = []
        for _ in 0..<40 {
            entries = ElementReader.table(of: app, mapping: mapping).entries
            if ready(entries) { break }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        return entries
    }

    func check(_ entries: [ElementEntry<AXNode>], app: NSRunningApplication, layer: String, first ids: [String]) throws {
        let listed = entries.map { "#\($0.info.n ?? 0) \($0.info.id ?? $0.info.title ?? $0.info.role) \($0.info.layer ?? "-")" }
        // What is open is listed first, in its layer.
        let top = entries.prefix(while: { $0.info.layer != nil })
        for id in ids {
            let e = try #require(entries.first { $0.info.id == id }, "\(id) not listed: \(listed)")
            #expect(e.info.layer == layer, "\(listed)")
            #expect(top.contains { $0.info.id == id }, "\(id) not ahead of the window: \(listed)")
        }
        // The same name behind it comes later.
        let behind = try #require(entries.first { $0.info.id == "window-archive" }, "\(listed)")
        #expect(behind.info.layer == nil)
        let archive = try #require(entries.first { $0.info.id == ids.last })
        #expect((archive.info.n ?? 0) < (behind.info.n ?? 0))
        // Only FixtureApp is read, and never its password field.
        #expect(entries.allSatisfy { $0.snapshot.pid == app.processIdentifier })
        #expect(!entries.contains { $0.info.id == "popover-passcode" || $0.info.role == "AXSecureTextField" })
        print("transient \(layer): \(listed.prefix(8))")
    }

    @MainActor @Test(.enabled(if: TransientTargetsEndToEndTests.enabled)) func anOpenPopoverIsTargetedFirst() async throws {
        let app = try await launch("popover")
        defer { app.terminate() }
        let entries = try await table(app) { es in es.contains { $0.info.id == "popover-archive" } }
        try check(entries, app: app, layer: "popover", first: ["popover-keep", "popover-archive"])
    }

    @MainActor @Test(.enabled(if: TransientTargetsEndToEndTests.enabled)) func anOpenMenuIsTargetedFirst() async throws {
        let app = try await launch("menu")
        defer { app.terminate() }
        let entries = try await table(app) { es in es.contains { $0.info.id == "menu-archive" } }
        try check(entries, app: app, layer: "menu", first: ["menu-rename", "menu-archive"])
    }
}
