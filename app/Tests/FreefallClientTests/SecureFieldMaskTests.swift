import ApplicationServices
import CoreGraphics
import CoreImage
import CoreVideo
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Password fields are blacked out before a frame is encoded; when the
/// focused one cannot be checked or hidden, the frame is held.
@Suite struct SecureFieldMaskTests {
    typealias Read = SecureFieldMask.AXRead
    /// A white 160x120 pixel frame of an 80x60 pt area at (-240, 40), scale 2.
    static let area = DisplayGeometry(id: 1, x: -240, y: 40, widthPt: 80, heightPt: 60, scale: 2)
    static let field = CGRect(x: -220, y: 45, width: 20, height: 12)

    static func white() throws -> CVPixelBuffer {
        var buffer: CVPixelBuffer?
        CVPixelBufferCreate(nil, 160, 120, kCVPixelFormatType_32BGRA, nil, &buffer)
        let pixels = try #require(buffer)
        CVPixelBufferLockBaseAddress(pixels, [])
        memset(CVPixelBufferGetBaseAddress(pixels), 255, CVPixelBufferGetBytesPerRow(pixels) * 120)
        CVPixelBufferUnlockBaseAddress(pixels, [])
        return pixels
    }

    // MARK: Pixels

    @Test func screenFramesHideThePasswordFields() throws {
        var frames = [CapturedFrame]()
        let capture = ScreenCapturer(options: CaptureOptions(), clock: SessionClock()) { frames.append($0) }
        var scopes: [SecureFieldMask.Scope] = []
        capture.secureFields = { scope in
            scopes.append(scope)
            // One field inside the frame, one half off its left edge, one off the frame, one NaN.
            return .mask([Self.field, CGRect(x: -250, y: 80, width: 20, height: 15),
                          CGRect(x: 500, y: 500, width: 50, height: 20), CGRect(x: -230, y: 50, width: CGFloat.nan, height: 10)])
        }
        capture.emit(try Self.white(), width: 160, height: 120, changed: [], area: Self.area)
        let frame = try #require(frames.first)
        let luma = MaskTests.luma(frame.jpeg)
        #expect(luma.px[20 * 160 + 60] < 10)  // (-220, 45) pt -> (40, 10) px, 40x24 px
        #expect(luma.px[96 * 160 + 8] < 10)  // the visible part of the half-off field
        #expect(luma.px[96 * 160 + 60] > 240 && luma.px[5 * 160 + 150] > 240)
        // Whole screen: the system-wide focus decides, the front app is only scanned.
        guard case .screen = try #require(scopes.first) else {
            Issue.record("whole-screen capture must ask with the screen scope")
            return
        }
    }

    @Test func noFieldsLeavesTheFrameAsIs() {
        let img = CIImage(color: .white).cropped(to: CGRect(x: 0, y: 0, width: 160, height: 120))
        #expect(ScreenCapturer.redacted(img, fields: [], width: 160, height: 120, area: Self.area) === img)
        let off = ScreenCapturer.redacted(img, fields: [CGRect(x: 0, y: 0, width: 10, height: 10)], width: 160, height: 120, area: Self.area)
        #expect(off.extent == img.extent)
    }

    @Test func heldFramesAreNotSentAndSayWhyOnce() throws {
        var frames = [CapturedFrame]()
        var logs = [String](), errors = [String]()
        let capture = ScreenCapturer(options: CaptureOptions(), clock: SessionClock()) { frames.append($0) }
        capture.onLog = { logs.append($0) }
        capture.onError = { errors.append($0) }
        var verdict = SecureFieldMask.Verdict.hold(.noBounds)
        capture.secureFields = { _ in verdict }
        for _ in 0..<3 { capture.emit(try Self.white(), width: 160, height: 120, changed: [], area: Self.area) }
        #expect(frames.isEmpty)
        #expect(logs == ["frame held: focused password field has no bounds"])
        #expect(errors.isEmpty)
        // No Accessibility: held, and the user is told once.
        verdict = .hold(.noAccess)
        for _ in 0..<3 { capture.emit(try Self.white(), width: 160, height: 120, changed: [], area: Self.area) }
        #expect(frames.isEmpty && errors == [ScreenCapturer.needsAccessibility])
        // Back: frames flow, masked.
        verdict = .mask([Self.field])
        capture.emit(try Self.white(), width: 160, height: 120, changed: [], area: Self.area)
        let frame = try #require(frames.first)
        #expect(MaskTests.luma(frame.jpeg).px[20 * 160 + 60] < 10)
        #expect(logs.last == "frames resumed: password fields can be hidden again")
    }

    // MARK: The focused element: every error class

    static let secureField = CGRect(x: 10, y: 20, width: 100, height: 22)

    static func classify(focus: Read<Int> = .value(1), role: Read<String> = .value("AXTextField"),
                         subrole: Read<String> = .value("AXSecureTextField"), frame: Read<CGRect> = .value(secureField))
        -> SecureFieldMask.FocusedField {
        SecureFieldMask.classify(focus: focus, role: { _ in role }, subrole: { _ in subrole }, frame: { _ in frame })
    }

    @Test func onlyNoValueAndUnsupportedCountAsAbsent() {
        func read(_ e: AXError) -> Read<Int> { Read(e, nil) }
        for e in [AXError.noValue, .attributeUnsupported] {
            guard case .absent = read(e) else { Issue.record("\(e.rawValue) should be absent"); continue }
        }
        for e in [AXError.cannotComplete, .failure, .apiDisabled, .invalidUIElement, .notImplemented, .illegalArgument] {
            guard case .failed(let got) = read(e), got == e else { Issue.record("\(e.rawValue) should fail"); continue }
        }
        guard case .failed = Read<Int>(.success, nil) else { Issue.record("success with no value cannot be trusted"); return }
    }

    @Test func aPasswordFieldWithBoundsIsMasked() {
        #expect(Self.classify() == .secure(Self.secureField))
        #expect(Self.classify(role: .value("AXSecureTextField"), subrole: .absent) == .secure(Self.secureField))
    }

    @Test func nothingFocusedOrAnOrdinaryFieldIsNone() {
        #expect(Self.classify(focus: .absent) == SecureFieldMask.FocusedField.none)
        #expect(Self.classify(subrole: .absent) == SecureFieldMask.FocusedField.none)
        #expect(Self.classify(role: .value("AXButton"), subrole: .value("")) == SecureFieldMask.FocusedField.none)
    }

    @Test(arguments: [AXError.cannotComplete, .failure, .invalidUIElement, .notImplemented, .illegalArgument])
    func anyOtherErrorIsUnknown(error: AXError) {
        #expect(Self.classify(focus: .failed(error)) == .unknown)  // includes the timeout (cannotComplete)
        #expect(Self.classify(role: .failed(error)) == .unknown)  // an unreadable role
        #expect(Self.classify(subrole: .failed(error)) == .unknown)
    }

    @Test func noAccessibilityIsItsOwnCase() {
        #expect(Self.classify(focus: .failed(.apiDisabled)) == .noAccess)
        #expect(Self.classify(role: .failed(.apiDisabled)) == .noAccess)
        #expect(Self.classify(frame: .failed(.apiDisabled)) == .noAccess)
    }

    @Test(arguments: [CGRect(x: 1, y: 1, width: CGFloat.nan, height: 10), CGRect(x: CGFloat.nan, y: 1, width: 10, height: 10),
                      CGRect(x: 1, y: CGFloat.infinity, width: 10, height: 10), CGRect(x: 1, y: 1, width: 0, height: 10),
                      CGRect(x: 1, y: 1, width: 10, height: -3)])
    func badBoundsHoldTheFrame(rect: CGRect) {
        #expect(Self.classify(frame: .value(rect)) == .noBounds)
    }

    @Test func missingOrFailedBoundsHoldTheFrame() {
        #expect(Self.classify(frame: .absent) == .noBounds)
        #expect(Self.classify(frame: .failed(.cannotComplete)) == .noBounds)
    }

    // MARK: Verdicts

    final class Box: @unchecked Sendable {
        var t = 0.0, trusted = true, scans = 0
        var queued: [() -> Void] = []
    }

    func mask(focused: @escaping (SecureFieldMask.Scope) -> SecureFieldMask.FocusedField) -> (SecureFieldMask, Box) {
        let m = SecureFieldMask()
        let box = Box()
        m.now = { box.t }
        m.trusted = { box.trusted }
        m.background = { box.queued.append($0) }
        m.focused = focused
        m.scan = { pid in box.scans += 1; return .init(rects: pid == 42 ? [CGRect(x: 10, y: 10, width: 5, height: 5)] : []) }
        return (m, box)
    }

    /// Public #1280: our own windows are scanned on main (a worker walking our
    /// SwiftUI children could wait for main while holding the Accessibility
    /// lock the next focus check needs), in both capture modes. The focused
    /// field is masked on every frame meanwhile; other apps stay in the background.
    @Test func ownWindowsAreScannedOnMainInBothCaptureModes() async {
        let pid = getpid()
        let other = CGRect(x: 50, y: 90, width: 80, height: 20)
        for scope in [SecureFieldMask.Scope.screen(front: pid), .app(pid)] {
            let (m, box) = mask { _ in .secure(Self.secureField) }
            m.scan = { target in
                #expect(target == pid)
                #expect(Thread.isMainThread)
                return .init(rects: [other])
            }
            let first = await Task.detached { m.verdict(scope) }.value
            #expect(first == .mask([Self.secureField]))
            // Wait behind the queued refresh without guessing how long it takes.
            await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
            #expect(box.queued.isEmpty)
            #expect(m.verdict(scope) == .mask([Self.secureField, other]))
            // A different process keeps its background scan and its own mask.
            #expect(m.verdict(.app(pid + 1)) == .mask([Self.secureField]))
            #expect(box.queued.count == 1)
        }
    }

    /// The holds do not change for our own app: no Accessibility, or a focus
    /// that cannot be checked, still holds the frame before any scan.
    @Test func ownWindowsStillHoldWhenFocusIsUnknown() {
        let pid = getpid()
        let (m, box) = mask { _ in .unknown }
        m.scan = { _ in Issue.record("no scan before a hold"); return .init(rects: []) }
        #expect(m.verdict(.app(pid)) == .hold(.focusedUnknown))
        box.trusted = false
        let (n, nbox) = mask { _ in .none }
        nbox.trusted = false
        #expect(n.verdict(.screen(front: pid)) == .hold(.noAccess))
        #expect(box.queued.isEmpty && nbox.queued.isEmpty)
    }

    @Test func theFocusedFieldIsMaskedOnEveryFrameAndTheScanIsCached() {
        let (m, box) = mask { _ in .secure(CGRect(x: 1, y: 1, width: 5, height: 5)) }
        #expect(m.verdict(.screen(front: 42)) == .mask([CGRect(x: 1, y: 1, width: 5, height: 5)]))
        #expect(box.queued.count == 1 && box.scans == 0)
        box.queued.removeFirst()()
        box.t = 0.2
        guard case .mask(let two) = m.verdict(.screen(front: 42)) else { Issue.record("held"); return }
        #expect(two.count == 2 && box.queued.isEmpty)
        box.t = 0.6
        _ = m.verdict(.screen(front: 42))
        #expect(box.queued.count == 1)  // stale: rescans in the background, old result meanwhile
        box.queued.removeAll()
        #expect(m.verdict(.app(7)) == .mask([CGRect(x: 1, y: 1, width: 5, height: 5)]))  // never another app's fields
    }

    @Test func wholeScreenAsksSystemWideFocusEvenWithoutAFrontApp() {
        // A password prompt in a non-activating panel: the front app is unknown
        // or another one, but the system-wide focus is that prompt.
        var asked: [SecureFieldMask.Scope] = []
        let (m, _) = mask { scope in asked.append(scope); return .secure(Self.secureField) }
        #expect(m.verdict(.screen(front: nil)) == .mask([Self.secureField]))
        #expect(asked == [.screen(front: nil)])
    }

    @Test func eachFocusedFailureHoldsTheFrame() {
        let cases: [(SecureFieldMask.FocusedField, SecureFieldMask.Hold)] = [(.unknown, .focusedUnknown), (.noBounds, .noBounds),
                                                                             (.noAccess, .noAccess)]
        for (focused, hold) in cases {
            let (m, box) = mask { _ in focused }
            #expect(m.verdict(.screen(front: 42)) == .hold(hold))
            #expect(m.verdict(.app(42)) == .hold(hold))
            #expect(box.queued.isEmpty)  // nothing else is read for a held frame
        }
    }

    @Test func withoutAccessibilityEveryFrameIsHeld() {
        var probes = 0
        let (m, box) = mask { _ in probes += 1; return .none }
        box.trusted = false
        #expect(m.verdict(.screen(front: 42)) == .hold(.noAccess))
        #expect(m.verdict(.app(42)) == .hold(.noAccess))
        #expect(probes == 0)
        // Allowed later: frames flow once the cached answer is a second old.
        box.trusted = true
        box.t = 1.5
        #expect(m.verdict(.screen(front: nil)) == .mask([]))
    }

    // MARK: A hold that lasts

    @Test func aRestartedCaptureContinuesTheFrameNumbering() {
        var cfg = SessionConfig()
        cfg.captureEnabled = false
        cfg.inputTap = false
        let s = ClientSession(config: cfg)
        #expect(s.newCapturer().seq == 0)
        s.lastFrameSeq = 40
        #expect(s.newCapturer().seq == 40)  // the next frame is 41, which the brain accepts
    }

    @Test func aLastingHoldIsReportedOncePerReasonAndClearedWhenFramesFlow() throws {
        let capture = ScreenCapturer(options: CaptureOptions(), clock: SessionClock()) { _ in }
        var reports: [SecureFieldMask.Hold?] = []
        capture.onHold = { why, _ in reports.append(why) }
        var verdict = SecureFieldMask.Verdict.hold(.noBounds)
        capture.secureFields = { _ in verdict }
        // Under the threshold (2 s by default): nothing reported yet.
        capture.emit(try Self.white(), width: 160, height: 120, changed: [], area: Self.area)
        #expect(reports.isEmpty && capture.holdSince != nil)
        capture.holdReportAfter = 0
        for _ in 0..<3 { capture.emit(try Self.white(), width: 160, height: 120, changed: [], area: Self.area) }
        #expect(reports == [.noBounds])
        verdict = .hold(.noAccess)
        capture.emit(try Self.white(), width: 160, height: 120, changed: [], area: Self.area)
        #expect(reports == [.noBounds, .noAccess])
        verdict = .mask([])
        capture.emit(try Self.white(), width: 160, height: 120, changed: [], area: Self.area)
        #expect(reports == [.noBounds, .noAccess, nil] && capture.holdSince == nil)
    }

    @Test func theSessionTellsTheBrainFramesAreHeld() {
        var cfg = SessionConfig()
        cfg.captureEnabled = false
        cfg.inputTap = false
        let s = ClientSession(config: cfg)
        var sent: [Envelope] = []
        s.connection.sentTap = { sent.append($0) }
        s.heldFrames(.noBounds, since: 4.5)
        let held = sent.last { $0.type == EventType.clientState }
        guard case .object(let o) = held?.data else { Issue.record("no client.state"); return }
        #expect(o["frames_held"] == .string(SecureFieldMask.Hold.noBounds.rawValue))
        #expect(o["frames_held_since"] == .number(4.5))
        s.heldFrames(nil, since: 0)
        guard case .object(let after) = sent.last(where: { $0.type == EventType.clientState })?.data else { Issue.record("no client.state"); return }
        #expect(after["frames_held"] == nil)
    }

    @Test func aCappedScanIsLoggedOncePerApp() {
        let (m, box) = mask { _ in .none }
        m.scan = { _ in .init(rects: [], capped: true) }
        var logs: [String] = []
        m.onLog = { logs.append($0) }
        _ = m.verdict(.screen(front: 42))
        box.queued.removeFirst()()
        box.t = 1
        _ = m.verdict(.screen(front: 42))
        box.queued.removeFirst()()
        #expect(logs.count == 1 && logs[0].contains("stopped at its limit"))
    }

    // MARK: A hung app

    @Test func aHungProbeNeverStallsCapture() {
        let prober = Prober()
        let release = DispatchSemaphore(value: 0)
        let start = Date()
        // The app does not answer (as under kill -STOP): the frame is held after the limit.
        #expect(prober.run(limit: 0.1) { release.wait(); return .none } == .unknown)
        #expect(Date().timeIntervalSince(start) < 0.5)
        // While that probe is still stuck, the next frames are held at once.
        let again = Date()
        #expect(prober.run(limit: 0.1) { .none } == .unknown)
        #expect(Date().timeIntervalSince(again) < 0.05)
        // Once it returns, probes answer again.
        release.signal()
        var answered = SecureFieldMask.FocusedField.unknown
        for _ in 0..<50 where answered == .unknown {
            answered = prober.run(limit: 0.1) { .secure(Self.secureField) }
            if answered == .unknown { usleep(10_000) }
        }
        #expect(answered == .secure(Self.secureField))
    }
}
