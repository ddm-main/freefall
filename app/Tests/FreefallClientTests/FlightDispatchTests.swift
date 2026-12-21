import Combine
import CoreGraphics
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// An approved pointer action runs as soon as its target checks out; the
/// companion flies alongside instead of holding the action until it lands (#70).
/// Offline: dry-run records the click and posts nothing, and the overlay is never shown.
@Suite(.serialized) struct FlightDispatchTests {
    static let display = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1512, heightPt: 982, scale: 1)

    func waitUntil(_ timeout: Double = 2, _ cond: () -> Bool) async {
        let end = Date().addingTimeInterval(timeout)
        while !cond() && Date() < end { try? await Task.sleep(nanoseconds: 5_000_000) }
    }

    func session() -> (ClientSession, OverlayController) {
        var cfg = SessionConfig()
        cfg.mode = .dryRun
        cfg.captureEnabled = false
        let overlay = OverlayController()
        let s = ClientSession(config: cfg, overlay: overlay)
        let m = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.frames[1] = m
        s.latest = m
        return (s, overlay)
    }

    @MainActor @Test func clickRunsWhileTheCompanionIsStillFlying() async throws {
        let (s, overlay) = session()
        overlay.model.advance(pointer: .zero)
        var done: [(line: String, out: ExecOutcome, flying: Bool, at: Double)] = []
        s.events.commandDone = { c, out in done.append((c.line, out, overlay.model.flight != nil, BuddyModel.now)) }

        let ready = BuddyModel.now
        s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
        s.pump()
        // With Reduce Motion on, the companion jumps there and a click used to wait 150 ms.
        let lands = overlay.model.flight.map { $0.startTime + $0.duration } ?? ready + 0.15
        // No frame step runs here, so a click held for the landing would never come.
        await waitUntil { !done.isEmpty }
        let first = try #require(done.first)
        #expect(first.out.ok && first.out.via == "dry-run")
        #expect(first.flying || Theme.Motion.reduce)
        #expect(first.at < lands, "acted \(Int((first.at - ready) * 1000)) ms after ready; the flight lands at \(Int((lands - ready) * 1000)) ms")
        #expect(first.out.planned.filter { $0.kind == .mouseDown }.count == 1)
        #expect(s.executor.postedCount == 0)
        print("flight dispatch: ready 0 ms, done \(Int((first.at - ready) * 1000)) ms, lands \(Int((lands - ready) * 1000)) ms")

        // The landing (and its ripple) runs nothing a second time.
        overlay.model.advance(pointer: .zero, now: lands + 0.2)
        try await Task.sleep(nanoseconds: 50_000_000)
        #expect(overlay.model.flight == nil)
        #expect(done.count == 1 && s.executor.postedCount == 0)
    }

    /// `computer.safety.started` with a target flies the Drop there while the
    /// gate decides, and posts nothing; without a target, or after Stop, it stays put.
    @MainActor @Test func gateStartFliesToTheTargetAndPostsNothing() async throws {
        func started(_ data: [String: JSONValue]) -> Envelope {
            Envelope(type: EventType.safetyStarted, ts: 0, data: .object(data))
        }
        let target: JSONValue = ["x": 900, "y": 500, "display": 1]
        let (s, overlay) = session()
        overlay.model.advance(pointer: .zero)
        var done = 0
        s.events.commandDone = { _, _ in done += 1 }
        s.handle(started(["cmd_id": "c1", "target": target, "frame_seq": 1]))
        let g = try #require(s.frames[1]).toGlobal(900, 500)  // frame pixels to global points (pixel centre)
        let want = CGPoint(x: g.x, y: g.y)
        if Theme.Motion.reduce {
            #expect(overlay.model.pose.tip == want)
        } else {
            #expect(overlay.model.flight?.end == want)
        }
        #expect(done == 0 && s.queue.isEmpty && s.executor.postedCount == 0)

        let (quiet, quietOverlay) = session()
        quietOverlay.model.advance(pointer: .zero)
        quiet.handle(started(["cmd_id": "c2"]))
        #expect(quietOverlay.model.flight == nil)
        quiet.userInput(.killAll)
        quiet.handle(started(["cmd_id": "c3", "target": target, "frame_seq": 1]))
        #expect(quietOverlay.model.flight == nil && quietOverlay.model.pose.tip != want)
    }

    static let target: JSONValue = ["x": 900, "y": 500, "display": 1]

    static func safety(_ type: String, _ data: [String: JSONValue]) -> Envelope {
        Envelope(type: type, ts: 0, data: .object(data))
    }

    /// A session whose Drop is previewing cmd c1 at (900, 500) in frame 1; the global point.
    @MainActor func previewing() throws -> (ClientSession, OverlayController, CGPoint) {
        let (s, overlay) = session()
        overlay.model.advance(pointer: .zero)
        s.handle(Self.safety(EventType.safetyStarted, ["cmd_id": "c1", "target": Self.target, "frame_seq": 1]))
        let g = try #require(s.frames[1]).toGlobal(900, 500)
        #expect(overlay.model.previewing)
        return (s, overlay, CGPoint(x: g.x, y: g.y))
    }

    /// Counts click ripples (a ripple can be set and cleared in one frame step).
    final class Ripples {
        var points: [CGPoint] = []
        var watch: AnyCancellable?
        init(_ m: BuddyModel) { watch = m.$ripple.sink { [weak self] r in if let r { self?.points.append(r.point) } } }
    }

    /// Run the frame step well past any flight.
    @MainActor func land(_ m: BuddyModel) {
        let t = BuddyModel.now
        m.advance(pointer: .zero, now: t + 3)
        m.advance(pointer: .zero, now: t + 6)
    }

    @MainActor @Test func aPreviewLandsWithNoClickRipple() async throws {
        let (s, overlay, _) = try previewing()
        let ripples = Ripples(overlay.model)
        land(overlay.model)
        #expect(ripples.points.isEmpty, "nothing was clicked")
        #expect(s.executor.postedCount == 0 && s.queue.isEmpty)
    }

    /// Every way the previewed line ends without running takes the Drop back
    /// from the target, with no ripple, and posts nothing.
    @MainActor @Test func aPreviewThatWillNotRunGoesBack() async throws {
        let cases: [(String, (ClientSession, BuddyModel) -> Void)] = [
            ("blocked", { s, _ in
                s.handle(Self.safety(EventType.safetyFinished, ["cmd_id": "c1", "outcome": "block", "reason": "risky"]))
            }),
            ("withdrawn (stale target, repeat guard)", { s, _ in
                s.handle(Self.safety(EventType.safetyFinished, ["cmd_id": "c1", "withdrawn": true]))
            }),
            ("confirmation declined", { s, m in
                s.handle(Envelope(type: EventType.confirmRequest, ts: 0,
                                  data: ["confirm_id": "k1", "cmd_id": "c1", "summary": "click 900 500", "countdown_s": 10]))
                #expect(m.confirm != nil)
                m.answerConfirm(false)
            }),
            ("confirmation timed out", { s, m in
                s.handle(Envelope(type: EventType.confirmRequest, ts: 0,
                                  data: ["confirm_id": "k1", "cmd_id": "c1", "summary": "click 900 500", "countdown_s": 1]))
                m.advance(pointer: .zero, now: BuddyModel.now + 30)
                #expect(m.confirm == nil)
            }),
            ("Esc twice", { s, _ in s.userInput(.killAll) }),
        ]
        for (name, end) in cases {
            let (s, overlay, want) = try previewing()
            let m = overlay.model
            let ripples = Ripples(m)
            end(s, m)
            #expect(!m.previewing, "\(name)")
            #expect(m.flight?.end != want, "\(name): still flying to the target")
            land(m)
            #expect(ripples.points.isEmpty, "\(name): a ripple on a line that did not run")
            #expect(m.pose.tip != want, "\(name): parked on the target")
            #expect(s.executor.postedCount == 0, "\(name)")
        }
    }

    @MainActor @Test func theLineItselfStillFliesAndRipples() async throws {
        let (s, overlay, want) = try previewing()
        let ripples = Ripples(overlay.model)
        var done = 0
        s.events.commandDone = { _, _ in done += 1 }
        s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
        s.pump()
        #expect(!overlay.model.previewing)
        await waitUntil { done == 1 }
        land(overlay.model)
        if !Theme.Motion.reduce { #expect(ripples.points == [want]) }
        #expect(s.executor.postedCount == 0)  // dry-run
    }

    @MainActor @Test func elementActionRunsWhileTheCompanionIsStillFlying() async throws {
        let (s, overlay) = session()
        var info = AXElementInfo(role: "AXButton", title: "Send", x: 880, y: 490, w: 40, h: 20)
        info.n = 1
        // launchd's pid: with no target app, dry-run refuses it before any AX read.
        let snap = ElementSnapshot(role: "AXButton", name: "Send", frame: [880, 490, 40, 20], enabled: true, pid: 1)
        let table = s.tables.add([ElementEntry(info: info, actionable: true, snapshot: snap, ref: AXNode.application(pid: 1))])
        var done: [(out: ExecOutcome, flying: Bool)] = []
        s.events.commandDone = { _, out in done.append((out, overlay.model.flight != nil)) }
        s.queue = [WireCommand(cmdID: "c1", line: "press #1", frameSeq: 1, mode: "dry-run",
                               element: .init(table: table, n: 1))]
        s.pump()
        await waitUntil { !done.isEmpty }
        let first = try #require(done.first)
        // The executor's answer comes back while the Drop is still on its way.
        #expect(first.out.error == "no_target_app")
        #expect(first.flying || Theme.Motion.reduce)
        #expect(s.executor.postedCount == 0)
    }

    @MainActor @Test func stopBeforeTheActionReportsCancelsIt() async throws {
        let (s, overlay) = session()
        var done = 0
        s.events.commandDone = { _, _ in done += 1 }
        s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
        s.pump()
        s.userStop()  // same main-queue turn: the result can no longer be reported
        overlay.model.advance(pointer: .zero, now: BuddyModel.now + 2)
        try await Task.sleep(nanoseconds: 100_000_000)
        #expect(done == 0 && s.inFlight == nil && s.queue.isEmpty)
    }

    /// Events the dry-run executor recorded: what a real run would have posted.
    func recorded(_ s: ClientSession) -> [OSEvent] {
        (s.simulation.poster as? RecordingPoster)?.log.map(\.0) ?? []
    }

    /// The user stops while the approved click still waits on the executor
    /// queue: the click itself never runs, not just its result.
    @MainActor @Test func stopWhileTheActionIsQueuedPostsNothing() async throws {
        let (s, overlay) = session()
        overlay.model.advance(pointer: .zero)
        var done = 0
        s.events.commandDone = { _, _ in done += 1 }
        // Hold the executor queue so the stop arrives before the click runs.
        let gate = DispatchSemaphore(value: 0)
        s.work.async { gate.wait() }
        s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
        s.pump()
        DispatchQueue.global().asyncAfter(deadline: .now() + .milliseconds(50)) { gate.signal() }
        s.userStop()  // waits on the executor queue, so the queued click runs after the stop
        overlay.model.advance(pointer: .zero, now: BuddyModel.now + 2)  // the flight lands
        try await Task.sleep(nanoseconds: 100_000_000)
        #expect(done == 0 && s.inFlight == nil && s.queue.isEmpty)
        #expect(recorded(s).isEmpty)
        #expect(s.executor.postedCount == 0)
    }

    /// Every stop path drops a click still waiting on the executor queue, not
    /// only the Stop button: Esc twice, a takeover with the mouse or keyboard,
    /// and a spoken "stop" (the brain answers it with the Paused label).
    @MainActor @Test func everyStopPathDropsTheQueuedAction() async throws {
        let paths: [(String, (ClientSession) -> Void)] = [
            ("Esc twice", { $0.userInput(.killAll) }),
            ("takeover", { $0.userInput(.interrupt) }),
            ("spoken stop", {
                $0.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": .string("Paused")]))
            }),
        ]
        for (name, stop) in paths {
            let (s, overlay) = session()
            overlay.model.advance(pointer: .zero)
            var done = 0
            s.events.commandDone = { _, _ in done += 1 }
            let gate = DispatchSemaphore(value: 0)
            s.work.async { gate.wait() }
            s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
            s.pump()
            DispatchQueue.global().asyncAfter(deadline: .now() + .milliseconds(50)) { gate.signal() }
            stop(s)
            overlay.model.advance(pointer: .zero, now: BuddyModel.now + 2)
            try await Task.sleep(nanoseconds: 100_000_000)
            #expect(done == 0 && s.inFlight == nil && s.queue.isEmpty, "\(name)")
            #expect(recorded(s).isEmpty, "\(name)")
            #expect(s.executor.postedCount == 0, "\(name)")
        }
    }
}
