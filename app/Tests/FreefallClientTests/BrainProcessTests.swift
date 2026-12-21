import Darwin
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Starting the local brain the way Freefall.app does. The live tests need the
/// repo's .venv (`make app` or `scripts/install.sh --brain`) and are skipped
/// without it. They bind 127.0.0.1 only and use the scripted demo model or a
/// synthetic key with no network call.
@Suite(.serialized) struct BrainProcessTests {
    static let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent().path
    static let venvPython = root + "/.venv/bin/python"
    static var hasVenv: Bool { FileManager.default.isExecutableFile(atPath: venvPython) }
    static let syntheticKey = "sk-or-v1-synthetic-\(UUID().uuidString)"

    func scratchLog(_ name: String) -> URL {
        FileManager.default.temporaryDirectory.appendingPathComponent("freefall-test-\(name)-\(UUID().uuidString).log")
    }

    func freePort() -> Int {
        for _ in 0..<20 {
            let p = Int.random(in: 20000...40000)
            if !BrainProcess.listening(host: "127.0.0.1", port: p) { return p }
        }
        return 28765
    }

    /// A brain like the app's, with no key in its inherited environment, so
    /// the only way a key can reach the child is the `keys` we hand it.
    func repoBrain(_ name: String) -> BrainProcess {
        let b = BrainProcess()
        b.install = BrainLaunch.Install(python: Self.venvPython, root: Self.root)
        b.logURL = scratchLog(name)
        b.baseEnvironment = ProcessInfo.processInfo.environment.filter { !$0.key.hasSuffix("_API_KEY") }
        return b
    }

    /// `ensure` calls back on the main queue; wait for it from any thread.
    func ensure(_ b: BrainProcess, url: String, spec: String, keys: @escaping () -> [String: String]) -> BrainProcess.Outcome {
        let lock = NSLock()
        var out: BrainProcess.Outcome?
        b.ensure(brainURL: url, providerSpec: spec, keys: keys) { o in lock.withLock { out = o } }
        let deadline = Date().addingTimeInterval(30)
        while lock.withLock({ out }) == nil, Date() < deadline {
            if Thread.isMainThread { RunLoop.main.run(until: Date().addingTimeInterval(0.05)) } else { Thread.sleep(forTimeInterval: 0.02) }
        }
        return lock.withLock { out } ?? .failed("timeout")
    }

    func ensure(_ b: BrainProcess, port: Int, spec: String, keys: @escaping () -> [String: String]) -> BrainProcess.Outcome {
        ensure(b, url: "ws://127.0.0.1:\(port)/v1/session", spec: spec, keys: keys)
    }

    /// argv of a running process (KERN_PROCARGS2), what `ps` shows.
    func arguments(of pid: pid_t) -> [String] {
        var mib = [CTL_KERN, KERN_PROCARGS2, pid]
        var size = 0
        guard sysctl(&mib, 3, nil, &size, nil, 0) == 0 else { return [] }
        var buf = [UInt8](repeating: 0, count: size)
        guard sysctl(&mib, 3, &buf, &size, nil, 0) == 0, size > 4 else { return [] }
        let argc = Int(buf.withUnsafeBytes { $0.load(as: Int32.self) })
        let parts = buf[4..<size].split(separator: 0, omittingEmptySubsequences: true).map { String(decoding: $0, as: UTF8.self) }
        return Array(parts.dropFirst().prefix(argc))  // drop the exec path
    }

    /// A TCP listener standing in for a brain someone else started.
    func foreignListener(port: Int) -> Int32 {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        var yes: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = in_port_t(UInt16(port).bigEndian)
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        _ = withUnsafePointer(to: &addr) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        listen(fd, 4)
        return fd
    }

    @Test func notInstalledSaysWhatToRun() {
        let b = BrainProcess()
        b.install = BrainLaunch.Install(python: "/nonexistent/python", root: "/nonexistent")
        b.bundlePath = "/nonexistent/app/build/Freefall.app"
        b.logURL = scratchLog("missing")
        #expect(b.start(host: "127.0.0.1", port: freePort(), providerSpec: "fake:demo", keys: [:])
            == .failed(BrainLaunch.notInstalledMessage))
        #expect(!b.running)
    }

    @Test func brainThatExitsIsExplained() {
        let b = BrainProcess()
        b.install = BrainLaunch.Install(python: "/usr/bin/false")
        b.bundlePath = "/nonexistent/app/build/Freefall.app"
        b.logURL = scratchLog("exits")
        b.startTimeout = 5
        guard case .failed(let why) = b.start(host: "127.0.0.1", port: freePort(), providerSpec: "fake:demo", keys: [:]) else {
            Issue.record("expected a failure")
            return
        }
        #expect(why.contains("brain.log") || why.hasPrefix("The brain stopped"))
        #expect(!b.running)
    }

    @Test func userRunBrainGetsNoKeys() {
        let b = BrainProcess()
        b.isFreefallBrain = { _, _ in true }  // a Freefall brain someone else started
        b.logURL = scratchLog("foreign")
        let port = freePort()
        let fd = foreignListener(port: port)
        defer { close(fd) }
        var asked = false
        #expect(ensure(b, port: port, spec: "openrouter:x/y", keys: { asked = true; return ["OPENROUTER_API_KEY": Self.syntheticKey] })
            == .alreadyRunning)
        #expect(!asked, "the Keychain must not even be read for a brain we did not start")
        #expect(!b.running && b.process == nil)
        // A remote brain: same.
        #expect(ensure(b, url: "wss://brain.example.com/v1/session", spec: "openrouter:x/y",
                       keys: { asked = true; return [:] }) == .alreadyRunning)
        #expect(!asked && b.process == nil)
    }

    // MARK: Only a real Freefall brain on the port

    /// A port whose next one is free too, for the moved-brain tests.
    func freePortPair() -> Int {
        for _ in 0..<40 {
            let p = Int.random(in: 20000...40000)
            if !BrainProcess.listening(host: "127.0.0.1", port: p), !BrainProcess.listening(host: "127.0.0.1", port: p + 1) {
                return p
            }
        }
        return 28765
    }

    @Test func theNextFreePortIsTheFirstFreeOneAfterTheURLsPort() {
        #expect(BrainProcess.nextFreePort(after: 8765, count: 10) { _ in true } == 8766)
        #expect(BrainProcess.nextFreePort(after: 8765, count: 10) { $0 >= 8770 } == 8770)
        #expect(BrainProcess.nextFreePort(after: 8765, count: 10) { $0 == 8776 } == nil, "never past the tenth")
        #expect(BrainProcess.nextFreePort(after: 65535, count: 10) { _ in true } == nil)
        #expect(BrainProcess.fallbackPorts == 10)
        let why = BrainLaunch.portsTakenMessage(port: 8765, count: 10)
        #expect(why.contains("Port 8765 and the next 10") && why.contains("lsof -nP -iTCP:8765") && why.contains("Settings > Brain"))
    }

    @Test func aPlainListenerOrNothingIsNotAFreefallBrain() {
        let port = freePort()
        #expect(!BrainProcess.probe(host: "127.0.0.1", port: port), "nothing listens")
        let fd = foreignListener(port: port)
        defer { close(fd) }
        let start = Date()
        #expect(!BrainProcess.probe(host: "127.0.0.1", port: port), "accepts TCP, never answers the WebSocket")
        #expect(Date().timeIntervalSince(start) < 2.5, "the check is capped")
    }

    @Test func anotherProgramOnThePortIsNotUsedAndAllPortsTakenSaysSo() {
        let b = BrainProcess()
        b.logURL = scratchLog("taken")
        b.install = BrainLaunch.Install(python: "/nonexistent/python", root: "/nonexistent")
        b.bundlePath = "/nonexistent/app/build/Freefall.app"
        b.isFreefallBrain = { _, _ in false }
        let port = freePortPair()
        let fd = foreignListener(port: port)
        defer { close(fd) }
        // Not a Freefall brain: never .alreadyRunning; ours is started next to
        // it (here the brain is not installed, so the start says so).
        #expect(ensure(b, port: port, spec: "fake:demo", keys: { [:] }) == .failed(BrainLaunch.notInstalledMessage))
        #expect(b.lastCommand == nil)
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func aProgramOnThePortMovesOurBrainToTheNextPort() throws {
        let b = repoBrain("moved")
        let port = freePortPair()
        let fd = foreignListener(port: port)  // Docker Desktop on the brain's port (public #1048)
        defer { close(fd) }
        var asked = 0
        let url = "ws://127.0.0.1:\(port)/v1/session"
        #expect(ensure(b, url: url, spec: "fake:demo", keys: { asked += 1; return [:] }) == .started, "log: \(b.logTail())")
        #expect(b.listeningPort == port + 1)
        #expect(asked == 1, "our own brain gets its keys")
        // The session goes to where our brain listens, with our proof.
        let asked8765 = try #require(URL(string: url))
        let own = try #require(b.ownerConnection(for: asked8765))
        #expect(own.url.absoluteString == "ws://127.0.0.1:\(port + 1)/v1/session")
        #expect(b.movedNote?.contains("Port \(port) is used by another program") == true)
        #expect(b.movedNote?.contains("listens on \(port + 1)") == true)
        // Our brain answers the check; the other program never did.
        #expect(BrainProcess.probe(host: "127.0.0.1", port: port + 1))
        #expect(!BrainProcess.probe(host: "127.0.0.1", port: port))
        // Asked again for the same URL: the same brain, not a third port.
        let pid = b.process?.processIdentifier
        #expect(ensure(b, url: url, spec: "fake:demo", keys: { [:] }) == .started)
        #expect(b.process?.processIdentifier == pid && b.listeningPort == port + 1)
        b.stop()
        #expect(b.listeningPort == nil && b.movedNote == nil)
    }

    /// The user picks another port in Settings > Brain while our brain runs
    /// on the port it moved to: that brain is not the one for the new URL
    /// (no owner token there), so it stops and ours starts on the new port.
    @Test(.enabled(if: BrainProcessTests.hasVenv)) func aNewBrainPortWhileOurMovedBrainRunsStartsItThere() throws {
        let b = repoBrain("moved-then-port")
        let port = freePortPair()
        let fd = foreignListener(port: port)
        defer { close(fd) }
        #expect(ensure(b, url: "ws://127.0.0.1:\(port)/v1/session", spec: "fake:demo", keys: { [:] }) == .started,
                "log: \(b.logTail())")
        #expect(b.listeningPort == port + 1)
        var other = freePort()
        while other == port || other == port + 1 { other = freePort() }
        let newURL = "ws://127.0.0.1:\(other)/v1/session"
        #expect(ensure(b, url: newURL, spec: "fake:demo", keys: { [:] }) == .started, "log: \(b.logTail())")
        #expect(b.listeningPort == other)
        let asked = try #require(URL(string: newURL))
        let own = try #require(b.ownerConnection(for: asked))
        #expect(own.url.absoluteString == newURL)
        #expect(b.movedNote == nil)
        b.stop()
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func aFreefallBrainSomeoneElseStartedIsRecognisedAndGetsNoKeys() {
        let theirs = repoBrain("theirs")
        let port = freePort()
        #expect(theirs.start(host: "127.0.0.1", port: port, providerSpec: "fake:demo", keys: [:]) == .started)
        defer { theirs.stop() }
        #expect(BrainProcess.probe(host: "127.0.0.1", port: port))
        let b = repoBrain("ours")
        var asked = false
        #expect(ensure(b, port: port, spec: "fake:demo", keys: { asked = true; return [:] }) == .alreadyRunning)
        #expect(!asked && !b.running)
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func startsTheRepoBrainAndStopsIt() {
        let b = repoBrain("live")
        let port = freePort()
        let out = b.start(host: "127.0.0.1", port: port, providerSpec: "fake:demo", keys: ["OPENAI_API_KEY": ""])
        #expect(out == .started, "log: \(b.logTail())")
        #expect(b.running && b.spec == "fake:demo")
        #expect(BrainProcess.listening(host: "127.0.0.1", port: port))
        #expect(b.logTail().contains("provider=fake:demo"))
        b.stop()
        #expect(!b.running)
        Thread.sleep(forTimeInterval: 0.3)
        #expect(!BrainProcess.listening(host: "127.0.0.1", port: port))
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func keychainKeyReachesTheChildOnly() throws {
        let b = repoBrain("key")
        let port = freePort()
        // The injected reader stands in for the Keychain.
        let reader: (String) -> String? = { $0 == "OPENROUTER_API_KEY" ? Self.syntheticKey : nil }
        let accounts = BrainLaunch.brainKeyAccounts(provider: "OpenRouter", liveProvider: LiveProviders.appDefault)
        let out = ensure(b, port: port, spec: "openrouter:google/gemini-3.1-flash-lite",
                         keys: { KeychainStore.keys(for: accounts, read: reader) })
        #expect(out == .started, "log: \(b.logTail())")
        let pid = try #require(b.process?.processIdentifier)
        // The brain found the key in its environment and says so by name.
        let log = b.logTail()
        #expect(log.contains("uses OPENROUTER_API_KEY, from Freefall.app (Keychain)"), "log: \(log)")
        // Never in the log, never in ps-visible arguments.
        #expect(!log.contains(Self.syntheticKey))
        let argv = arguments(of: pid)
        #expect(argv.contains("serve") && !argv.joined(separator: " ").contains(Self.syntheticKey), "argv: \(argv)")
        let attrs = try FileManager.default.attributesOfItem(atPath: b.logURL.path)
        #expect((attrs[.posixPermissions] as? Int) == 0o600)
        b.stop()
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func ownerTokenGoesOnlyToTheBrainWeStarted() throws {
        let b = repoBrain("owner")
        let port = freePort()
        #expect(b.start(host: "127.0.0.1", port: port, providerSpec: "fake:demo", keys: [:]) == .started,
                "log: \(b.logTail())")
        let ours = try #require(URL(string: "ws://127.0.0.1:\(port)/v1/session"))
        let token = try #require(b.ownerToken(for: ours))
        #expect(token.count == 64)
        #expect(b.ownerToken(for: try #require(URL(string: "ws://localhost:\(port)/v1/session"))) == token)
        // The session goes to the literal address the brain bound, never a
        // name that could resolve to another listener (such as one on [::1]).
        let named = try #require(URL(string: "ws://localhost:\(port)/v1/session"))
        let own = try #require(b.ownerConnection(for: named))
        #expect(own.url.absoluteString == "ws://127.0.0.1:\(port)/v1/session" && own.token == token)
        let remote = try #require(URL(string: "ws://brain.example.com:\(port)/v1/session"))
        #expect(b.ownerConnection(for: remote) == nil)
        // Never for a remote brain or another port, never in argv or the log.
        #expect(b.ownerToken(for: try #require(URL(string: "ws://brain.example.com:\(port)/v1/session"))) == nil)
        #expect(b.ownerToken(for: try #require(URL(string: "ws://127.0.0.1:\(port + 1)/v1/session"))) == nil)
        let pid = try #require(b.process?.processIdentifier)
        #expect(!arguments(of: pid).joined(separator: " ").contains(token))
        #expect(!b.logTail().contains(token))
        b.stop()
        #expect(b.ownerToken(for: ours) == nil)  // the next brain gets a new one
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func changedKeyRestartsOurBrain() throws {
        let b = repoBrain("restart")
        let port = freePort()
        var key = "sk-or-v1-first-\(UUID().uuidString)"
        #expect(ensure(b, port: port, spec: "fake:demo", keys: { ["OPENROUTER_API_KEY": key] }) == .started)
        let first = try #require(b.process?.processIdentifier)
        #expect(ensure(b, port: port, spec: "fake:demo", keys: { ["OPENROUTER_API_KEY": key] }) == .started)
        #expect(b.process?.processIdentifier == first, "same key, same brain")
        key = "sk-or-v1-second-\(UUID().uuidString)"
        #expect(ensure(b, port: port, spec: "fake:demo", keys: { ["OPENROUTER_API_KEY": key] }) == .started)
        #expect(b.process?.processIdentifier != first, "a new key restarts the brain")
        b.stop()
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func voiceSettingsReachTheBrainAndRestartIt() throws {
        let b = repoBrain("voice")
        let port = freePort()
        let url = "ws://127.0.0.1:\(port)/v1/session"
        func go(_ v: BrainLaunch.Voice) -> BrainProcess.Outcome {
            let lock = NSLock()
            var out: BrainProcess.Outcome?
            b.ensure(brainURL: url, providerSpec: "fake:demo", arguments: v.serveArguments, keys: { [:] }) { o in
                lock.withLock { out = o }
            }
            let deadline = Date().addingTimeInterval(30)
            while lock.withLock({ out }) == nil, Date() < deadline {
                if Thread.isMainThread { RunLoop.main.run(until: Date().addingTimeInterval(0.05)) } else { Thread.sleep(forTimeInterval: 0.02) }
            }
            return lock.withLock { out } ?? .failed("timeout")
        }
        #expect(go(BrainLaunch.Voice(local: true, language: "es")) == .started, "log: \(b.logTail())")
        let first = try #require(b.process?.processIdentifier)
        let argv = arguments(of: first)
        #expect(Array(argv.suffix(4)) == ["--stt", "whisper-local", "--stt-language", "es"], "argv: \(argv)")
        let log = b.logTail()
        #expect(log.contains("audio stays on this Mac") && log.contains("Spanish"), "log: \(log)")
        #expect(go(BrainLaunch.Voice(local: true, language: "es")) == .started)
        #expect(b.process?.processIdentifier == first, "same settings, same brain")
        #expect(go(BrainLaunch.Voice(local: false, language: "es")) == .started)
        #expect(b.process?.processIdentifier != first, "a voice change restarts the brain")
        #expect(b.args == ["--stt-language", "es"])
        b.stop()
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func brainExitsWhenTheAppGoesAway() throws {
        let b = repoBrain("orphan")
        let port = freePort()
        #expect(b.start(host: "127.0.0.1", port: port, providerSpec: "fake:demo", keys: [:]) == .started)
        let p = try #require(b.process)
        b.simulateAppExit()  // what a crash or force quit does to the pipe
        let deadline = Date().addingTimeInterval(5)
        while p.isRunning, Date() < deadline { Thread.sleep(forTimeInterval: 0.05) }
        #expect(!p.isRunning, "an orphaned brain would keep stale keys and block the port")
        b.stop()
    }
}

/// Real Keychain round trip on a throwaway service. Opt in with
/// FREEFALL_KEYCHAIN_TESTS=1 (it writes to the login Keychain, then deletes).
@Suite(.serialized) struct KeychainStoreTests {
    static var enabled: Bool { ProcessInfo.processInfo.environment["FREEFALL_KEYCHAIN_TESTS"] == "1" }

    @Test(.enabled(if: KeychainStoreTests.enabled)) func roundTripOnATestService() {
        let saved = KeychainStore.service
        KeychainStore.service = "ai.freefall.test.\(UUID().uuidString)"
        defer { KeychainStore.service = saved }
        let account = "OPENROUTER_API_KEY"
        #expect(!KeychainStore.has(account: account))
        #expect(KeychainStore.save("sk-or-v1-synthetic-roundtrip", account: account))
        #expect(KeychainStore.has(account: account))
        #expect(KeychainStore.keys(for: [account, "OPENAI_API_KEY"]) == [account: "sk-or-v1-synthetic-roundtrip"])
        #expect(KeychainStore.delete(account: account))
        #expect(!KeychainStore.has(account: account))
    }

    @Test func keysSkipsMissingAndEmpty() {
        let read: (String) -> String? = { ["A": "x", "B": ""][$0] }
        #expect(KeychainStore.keys(for: ["A", "B", "C"], read: read) == ["A": "x"])
    }
}
