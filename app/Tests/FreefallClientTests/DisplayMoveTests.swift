import CoreVideo
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Private mode follows the shared app to another display (public #844).
/// Synthetic windows, displays and a fake filter switch: no real capture,
/// display, window or permission is used.
@Suite struct DisplayMoveTests {
    typealias Window = (x: Double, y: Double, w: Double, h: Double)
    /// Two 80x60 pt displays at scale 2, so both give 160x120 frames: the
    /// frame size alone could not tell an old-display frame from a new one.
    static let first = SecureFieldMaskTests.area  // id 1 at (-240, 40)
    static let second = DisplayGeometry(id: 2, x: 0, y: 0, widthPt: 80, heightPt: 60, scale: 2)
    static let onFirst: Window = (-230, 50, 40, 30)
    static let onSecond: Window = (10, 10, 40, 30)

    final class Box: @unchecked Sendable {
        var frames: [CapturedFrame] = []
        var windows: [Window] = [DisplayMoveTests.onFirst]
        var requests: [UInt32] = []
        var pending: ((ScreenCapturer.DisplayMove?) -> Void)?
        var errors: [String] = []
        var snapshots = 0
    }

    func capturer() throws -> (ScreenCapturer, Box) {
        let box = Box()
        var options = CaptureOptions()
        options.mode = .app
        options.targetApp = String(getpid())
        options.cropToTarget = false
        let c = ScreenCapturer(options: options, clock: SessionClock()) { box.frames.append($0) }
        c.bound = try #require(ProcessIdentity.of(getpid()))
        c.display = Self.first
        c.fullDisplay = Self.first
        c.secureFields = { _ in .mask([]) }
        c.appWindows = { _ in box.windows }
        c.displays = { [Self.first, Self.second] }
        c.onError = { box.errors.append($0) }
        c.retarget = { dest, id, done in
            #expect(id == c.bound)  // the same process instance, never another
            box.requests.append(dest)
            box.pending = done
        }
        return (c, box)
    }

    /// One complete stream frame; `displayTime` nil like a snapshot.
    func frame(_ c: ScreenCapturer, displayTime: UInt64? = nil) throws {
        c.lastRegionCheck = -10  // the once-a-second check is due
        c.lastSent = -10  // the heartbeat is due, so an unchanged picture still goes out
        c.process(try SecureFieldMaskTests.white(), status: nil, displayTime: displayTime, captured: nil)
    }

    /// Finish the requested filter switch (nil: it failed), then let the capture queue apply it.
    func answer(_ box: Box, _ move: ScreenCapturer.DisplayMove?) throws {
        let done = try #require(box.pending)
        done(move)
    }

    func drain(_ c: ScreenCapturer) { c.queue.sync {} }

    @Test func movingTheWindowRetargetsTheFilterAndNoOldDisplayFrameIsSent() throws {
        let (c, box) = try capturer()
        try frame(c)
        #expect(box.frames.count == 1 && box.frames[0].display.id == 1 && box.requests.isEmpty)

        // The whole window is now on the second display.
        box.windows = [Self.onSecond]
        try frame(c)
        #expect(box.requests == [2])  // a new filter for display 2 is requested
        #expect(box.frames.count == 1)  // the old display's frame is dropped
        try frame(c)  // still switching: dropped, and no second request
        let before = c.filterGeneration
        c.lastCallback = -10
        c.lastSent = -10
        c.snapshot = { _, _ in box.snapshots += 1 }
        c.quietTick()  // no snapshot while the filter is switching
        #expect(box.frames.count == 1 && box.requests == [2] && box.snapshots == 0)

        let pending = try #require(box.pending)
        pending(ScreenCapturer.DisplayMove(full: Self.second, area: Self.second, filter: nil))
        drain(c)
        #expect(c.fullDisplay == Self.second && c.display == Self.second && c.movingTo == nil)
        #expect(c.filterGeneration != before)

        // A stream frame captured before the switch was applied is never used.
        try frame(c, displayTime: 1)
        #expect(box.frames.count == 1)

        // Frames after the switch show the second display, masked to the window there.
        try frame(c)
        let moved = try #require(box.frames.last)
        #expect(box.frames.count == 2 && moved.display.id == 2 && moved.windows == 1)
        #expect(box.frames.dropFirst().allSatisfy { $0.display.id == 2 })
        #expect(box.requests == [2] && box.errors.isEmpty)
    }

    @Test func aFailedMoveKeepsDroppingSaysSoOnceAndTriesAgain() throws {
        let (c, box) = try capturer()
        box.windows = [Self.onSecond]
        try frame(c)
        try answer(box, nil)
        drain(c)
        try frame(c)  // retried, still nothing of the old display
        #expect(box.requests == [2, 2] && box.frames.isEmpty && c.movingTo == 2)
        try answer(box, nil)
        drain(c)
        #expect(box.errors.count == 1 && box.errors[0].contains("reconnect"))
        // The window comes back: no move, frames of the first display flow again.
        box.windows = [Self.onFirst]
        try frame(c)
        #expect(c.movingTo == nil && box.frames.count == 1 && box.frames[0].display.id == 1)
    }

    @Test func aSnapshotAskedForBeforeTheMoveIsDropped() throws {
        let (c, box) = try capturer()
        var shot: ((CVPixelBuffer?) -> Void)?
        c.snapshot = { _, done in shot = done }
        c.lastCallback = -10
        c.lastSent = -10
        c.quietTick()  // asked with the first display's filter
        box.windows = [Self.onSecond]
        try frame(c)
        try answer(box, ScreenCapturer.DisplayMove(full: Self.second, area: Self.second, filter: nil))
        drain(c)
        let late = try #require(shot)
        late(try SecureFieldMaskTests.white())
        drain(c)
        #expect(box.frames.isEmpty)
    }

    @Test func onlyAWholeMoveToOneDisplayCounts() {
        func moved(_ windows: [Window]) -> UInt32? {
            ScreenCapturer.movedDisplay(from: 1, displays: [Self.first, Self.second], windows: windows)
        }
        #expect(moved([Self.onSecond]) == 2)
        #expect(moved([Self.onFirst]) == nil)
        #expect(moved([]) == nil)  // hidden or minimised: not a move
        #expect(moved([Self.onFirst, Self.onSecond]) == nil)  // split across displays
        #expect(moved([(-200, 20, 300, 40)]) == nil)  // straddling the original display
        #expect(moved([(1000, 1000, 40, 30)]) == nil)  // off every display
    }
}
