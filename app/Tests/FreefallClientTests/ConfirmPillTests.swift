import AppKit
import CoreGraphics
import Foundation
import Testing

@testable import FreefallClient
import FreefallCore

/// The confirmation pill never says yes on its own: Now has no Return shortcut,
/// ignores the first 0.5 s, ignores input Freefall posted (tagged, or while
/// the executor acts), and every approval is logged with its source. No
/// event is posted: CGEvents are built only to read their fields.
@Suite struct ConfirmPillTests {
    final class Box: @unchecked Sendable {
        var t = 100.0
        var injected: String?
        var answers: [(String, Bool)] = []
        var log: [String] = []
    }

    func model() -> (BuddyModel, Box) {
        let m = BuddyModel()
        let b = Box()
        m.clock = { b.t }
        m.injectedReason = { b.injected }
        m.onConfirm = { id, ok in b.answers.append((id, ok)) }
        m.onLog = { b.log.append($0) }
        m.requestConfirm(id: "c1", summary: "Press Send", countdown: 10)
        return (m, b)
    }

    @Test func nowIgnoresTheFirstHalfSecond() {
        let (m, b) = model()
        b.t = 100.4
        m.answerConfirm(true, source: .click)
        #expect(m.confirm != nil && b.answers.isEmpty)  // still waiting for the user
        #expect(b.log == ["confirmation c1: approval by click ignored: it came less than 0.5 s after the pill appeared"])
        b.t = 100.6
        m.answerConfirm(true, source: .click)
        #expect(m.confirm == nil && b.answers.count == 1 && b.answers[0] == ("c1", true))
    }

    @Test func inputFreefallPostedNeverApproves() {
        for reason in ["the event was posted by Freefall", "Freefall was posting input"] {
            let (m, b) = model()
            b.t = 105
            b.injected = reason
            for source in [BuddyModel.ConfirmSource.click, .key, .accessibility, .program] {
                m.answerConfirm(true, source: source)
            }
            #expect(m.confirm != nil && b.answers.isEmpty)
            #expect(b.log.count == 4 && b.log.allSatisfy { $0.hasSuffix("ignored: \(reason)") })
            // A "no" always counts, whatever sent it.
            m.answerConfirm(false, source: .key)
            #expect(m.confirm == nil && b.answers.count == 1 && b.answers[0] == ("c1", false))
        }
    }

    @Test func everyApprovalIsLoggedWithItsSource() {
        for (source, words) in [(BuddyModel.ConfirmSource.click, "click"), (.key, "key"),
                                (.accessibility, "accessibility action")] {
            let (m, b) = model()
            b.t = 101
            m.answerConfirm(true, source: source)
            #expect(b.log == ["confirmation c1 approved (\(words))"])
            #expect(b.answers.count == 1 && b.answers[0].1)
        }
        // A cancel is not an approval: nothing to log.
        let (m, b) = model()
        m.answerConfirm(false)
        #expect(b.log.isEmpty)
    }

    /// Return still on its way from the agent's typed line must not press Now:
    /// the pill has Esc for Cancel and no default action. (Read from the
    /// source: SwiftUI does not expose a view's shortcuts.)
    @Test func nowHasNoReturnShortcut() throws {
        let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("Sources/FreefallClient/UI/BuddyViews.swift")
        let source = try String(contentsOf: file, encoding: .utf8)
        let start = try #require(source.range(of: "public struct ConfirmPill: View {"))
        let end = try #require(source.range(of: "struct PillTextButton", range: start.upperBound..<source.endIndex))
        let pill = String(source[start.lowerBound..<end.lowerBound])
        #expect(!pill.contains(".defaultAction"))
        #expect(pill.contains(".keyboardShortcut(.cancelAction)"))
    }

    // MARK: Freefall's own input

    @Test func theExecutorMarksTheTimeItActs() {
        let tracker = InjectedInput()
        var t = 50.0
        tracker.clock = { t }
        #expect(!tracker.posting)
        tracker.begin()
        #expect(tracker.posting)
        tracker.begin()
        tracker.end()
        #expect(tracker.posting)  // the outer one still runs
        tracker.end()
        t += InjectedInput.grace / 2
        #expect(tracker.posting)  // events still in flight
        t += InjectedInput.grace
        #expect(!tracker.posting)
    }

    @Test func anExecutedLineCountsAsPosting() {
        let tracker = InjectedInput()
        var t = 50.0
        tracker.clock = { t }
        let e = Executor(mode: .drive, poster: RecordingPoster())
        e.injected = tracker
        _ = e.execute(.press(keys: ["return"]), mapping: nil)
        #expect(tracker.posting)
        t += 1
        #expect(!tracker.posting)
    }

    @Test func ourTagIsRecognised() throws {
        let tagged = try #require(CGEvent(keyboardEventSource: nil, virtualKey: 36, keyDown: true))
        tagged.setIntegerValueField(.eventSourceUserData, value: Freefall.eventTag)
        let plain = try #require(CGEvent(keyboardEventSource: nil, virtualKey: 36, keyDown: true))
        #expect(InjectedInput.isOurs(tagged))
        #expect(!InjectedInput.isOurs(plain))
        #expect(!InjectedInput.isOurs(nil))
    }

    @Test func theOverlayDropsKeysAndClicksFreefallPosted() throws {
        let key = try #require(CGEvent(keyboardEventSource: nil, virtualKey: 36, keyDown: true))
        let click = try #require(CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown,
                                         mouseCursorPosition: CGPoint(x: 10, y: 10), mouseButton: .left))
        for (type, event) in [(NSEvent.EventType.keyDown, key), (.leftMouseDown, click)] {
            #expect(!OverlayPanel.dropsInjected(type, event), "a user's \(type) goes through")
            event.setIntegerValueField(.eventSourceUserData, value: Freefall.eventTag)
            #expect(OverlayPanel.dropsInjected(type, event), "Freefall's own \(type) is dropped")
        }
        for type in [NSEvent.EventType.keyUp, .leftMouseUp, .rightMouseDown, .otherMouseUp, .flagsChanged] {
            #expect(OverlayPanel.dropsInjected(type, key))
        }
    }
}
