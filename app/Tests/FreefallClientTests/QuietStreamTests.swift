import CoreVideo
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Public #1307: on a quiet 1x external display ScreenCaptureKit sent no
/// callbacks for 8.9 s, and the heartbeat ran only inside a callback. A
/// watchdog now asks for one fresh screenshot when the stream is silent for
/// a whole heartbeat, and handles it like a stream frame.
@Suite struct QuietStreamTests {
    final class Box: @unchecked Sendable {
        var frames: [CapturedFrame] = []
        var asked = 0
        var pending: ((CVPixelBuffer?) -> Void)?
    }

    /// A capturer on SecureFieldMaskTests' 80x60 pt area, nothing to mask,
    /// whose stream and last frame are both `quiet` seconds old.
    func capturer(quiet: Double, answer: Bool = true) throws -> (ScreenCapturer, Box) {
        let box = Box()
        let c = ScreenCapturer(options: CaptureOptions(), clock: SessionClock()) { box.frames.append($0) }
        c.display = SecureFieldMaskTests.area
        c.fullDisplay = SecureFieldMaskTests.area
        c.secureFields = { _ in .mask([]) }
        let now = c.clock.now()
        c.lastCallback = now - quiet
        c.lastSent = now - quiet
        let pb = try SecureFieldMaskTests.white()
        c.snapshot = { cfg, done in
            box.asked += 1
            #expect(cfg.width == 160 && cfg.height == 120)  // the stream's own configuration
            if answer { done(pb) } else { box.pending = done }
        }
        return (c, box)
    }

    /// Wait until what the capture queue was given has run.
    func drain(_ c: ScreenCapturer) { c.queue.sync {} }

    @Test func aSilentStreamGetsAFreshPictureAsAHeartbeat() throws {
        let (c, box) = try capturer(quiet: 1.5)
        let before = c.clock.now()
        c.quietTick()
        drain(c)
        #expect(box.asked == 1)
        let frame = try #require(box.frames.first)
        // Dated no earlier than the request: new pixels, not an old frame re-stamped.
        let captured = try #require(frame.captured)
        #expect(captured >= before && captured <= frame.ts)
        #expect(c.framesSeen == 1 && c.framesSent == 1)
        // Sent just now: no second request until another heartbeat passes.
        c.quietTick()
        drain(c)
        #expect(box.asked == 1 && box.frames.count == 1)
    }

    @Test func aStreamThatCallsBackOrJustSentNeedsNoSnapshot() throws {
        let (c, box) = try capturer(quiet: 1.5)
        c.lastCallback = c.clock.now()  // idle callbacks keep coming
        c.quietTick()
        let (d, dbox) = try capturer(quiet: 1.5)
        d.lastSent = d.clock.now()  // a frame just went out
        d.quietTick()
        let (e, ebox) = try capturer(quiet: 0.2)  // under a heartbeat
        e.quietTick()
        drain(c); drain(d); drain(e)
        #expect(box.asked == 0 && dbox.asked == 0 && ebox.asked == 0)
    }

    @Test func oneRequestAtATimeAndACallbackMeanwhileWins() throws {
        let (c, box) = try capturer(quiet: 1.5, answer: false)
        c.quietTick()
        c.quietTick()  // still waiting for the first
        #expect(box.asked == 1)
        let pb = try SecureFieldMaskTests.white()
        c.lastCallback = c.clock.now()  // the stream spoke while the snapshot was taken
        box.pending?(pb)
        drain(c)
        #expect(box.frames.isEmpty && !c.snapshotPending)
    }

    @Test func theSnapshotGoesThroughTheSameMaskAndHolds() throws {
        let (c, box) = try capturer(quiet: 1.5)
        c.secureFields = { _ in .hold(.focusedUnknown) }
        c.quietTick()
        drain(c)
        #expect(box.asked == 1 && box.frames.isEmpty)  // held like any frame
        let (s, sbox) = try capturer(quiet: 1.5)
        s.stop()
        s.quietTick()
        drain(s)
        #expect(sbox.asked == 0 && sbox.frames.isEmpty)
        // A snapshot that failed sends nothing and allows the next try.
        let (f, fbox) = try capturer(quiet: 1.5)
        f.snapshot = { _, done in fbox.asked += 1; done(nil) }
        f.quietTick()
        drain(f)
        #expect(fbox.asked == 1 && fbox.frames.isEmpty && !f.snapshotPending)
    }
}
