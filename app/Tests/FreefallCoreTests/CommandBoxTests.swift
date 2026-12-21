import CoreGraphics
import Foundation
import Testing
@testable import FreefallCore

// A 14-inch MacBook Pro screen (points): the notch spans x 680...832 at the top.
private let screen = CGRect(x: 0, y: 0, width: 1512, height: 982)
private let left = CGRect(x: 0, y: 950, width: 680, height: 32)
private let right = CGRect(x: 832, y: 950, width: 680, height: 32)

@Test func notchIsTheStripBetweenTheTwoTopAreas() {
    #expect(CommandBox.notch(leftArea: left, rightArea: right) == CGRect(x: 680, y: 950, width: 152, height: 32))
    #expect(CommandBox.notch(leftArea: nil, rightArea: nil) == nil)  // no notch
    #expect(CommandBox.notch(leftArea: .zero, rightArea: .zero) == nil)
    #expect(CommandBox.notch(leftArea: right, rightArea: left) == nil)
}

@Test func commandBoxFloatsWhenTheIconIsHiddenOrUnderTheNotch() {
    let notch = CommandBox.notch(leftArea: left, rightArea: right)
    let clear = CGRect(x: 1200, y: 952, width: 24, height: 24)
    let underNotch = CGRect(x: 760, y: 952, width: 24, height: 24)
    #expect(CommandBox.presentation(button: clear, visible: true, screen: screen, notch: notch) == .popover)
    #expect(CommandBox.presentation(button: underNotch, visible: true, screen: screen, notch: notch) == .floating)
    #expect(CommandBox.presentation(button: clear, visible: false, screen: screen, notch: notch) == .floating)  // occluded
    #expect(CommandBox.presentation(button: nil, visible: true, screen: screen, notch: notch) == .floating)
    #expect(CommandBox.presentation(button: .zero, visible: true, screen: screen, notch: notch) == .floating)
    // Pushed off the screen (macOS drops items that do not fit).
    #expect(CommandBox.presentation(button: CGRect(x: -40, y: 952, width: 24, height: 24), visible: true,
                                    screen: screen, notch: notch) == .floating)
    // No notch: the icon anywhere in the bar holds the popover.
    #expect(CommandBox.presentation(button: underNotch, visible: true, screen: screen, notch: nil) == .popover)
}

@Test func floatingBoxSitsCentredUnderTheMenuBar() {
    let visible = CGRect(x: 0, y: 0, width: 1512, height: 950)
    let o = CommandBox.floatingOrigin(size: CGSize(width: 340, height: 420), visibleFrame: visible)
    #expect(o == CGPoint(x: 586, y: 518))
}

// Public #1007 and #854: the box must land fully inside the visible frame
// (NSScreen.visibleFrame: no menu bar, no notch strip, no Dock) of the screen
// it opens on. All rects in AppKit screen coordinates.

/// A 1920x1080 display (#1007): 25-point menu bar, Dock at the bottom.
private let fullHD = (frame: CGRect(x: 0, y: 0, width: 1920, height: 1080),
                      visible: CGRect(x: 0, y: 70, width: 1920, height: 985))
/// The notched 14-inch MacBook Pro above: menu bar as tall as the notch, Dock at the bottom.
private let notched = (frame: screen, visible: CGRect(x: 0, y: 60, width: 1512, height: 890))
/// A 2560x1440 display above the 1920x1080 main one, with its own menu bar and no Dock.
private let above = (frame: CGRect(x: -320, y: 1080, width: 2560, height: 1440),
                     visible: CGRect(x: -320, y: 1080, width: 2560, height: 1415))

private func floating(_ size: CGSize, on visible: CGRect) -> CGRect {
    CGRect(origin: CommandBox.floatingOrigin(size: size, visibleFrame: visible), size: size)
}

@Test func onA1920x1080DisplayTheBoxStaysUnderTheMenuBar() {
    let v = fullHD.visible
    #expect(CommandBox.maxHeight(visibleFrame: v) == 937)
    // The floating box: centred, 12 points under the menu bar.
    #expect(floating(CGSize(width: 360, height: 608), on: v) == CGRect(x: 780, y: 435, width: 360, height: 608))
    // At its tallest it still fits, gap included.
    let tallest = floating(CGSize(width: 360, height: CommandBox.maxHeight(visibleFrame: v)), on: v)
    #expect(CommandBox.fits(tallest, in: v))
    #expect(tallest.maxY == v.maxY - 12)
    // #1007: the box with its top in the menu bar does not fit, and is moved
    // down just enough; nothing else changes.
    let underMenuBar = CGRect(x: 1500, y: 1080 - 700, width: 360, height: 700)
    #expect(!CommandBox.fits(underMenuBar, in: v))
    let moved = CommandBox.clamped(underMenuBar, to: v)
    #expect(moved == CGRect(x: 1500, y: 1055 - 700, width: 360, height: 700))
    #expect(CommandBox.fits(moved, in: v))
    // Past the right edge (an icon at the far right).
    #expect(CommandBox.clamped(CGRect(x: 1700, y: 300, width: 360, height: 600), to: v).minX == 1560)
    // A box placed from a stale, too tall size shrinks from the bottom: the ask field stays at the top.
    let huge = CommandBox.clamped(CGRect(x: 780, y: 0, width: 360, height: 1200), to: v)
    #expect(huge == CGRect(x: 780, y: 70, width: 360, height: 985))
}

@Test func onANotchedLaptopTheBoxStaysClearOfTheNotchAndMenuBar() throws {
    let v = notched.visible
    let notch = try #require(CommandBox.notch(leftArea: left, rightArea: right))
    #expect(CommandBox.maxHeight(visibleFrame: v) == 842)
    let box = floating(CGSize(width: 360, height: CommandBox.maxHeight(visibleFrame: v)), on: v)
    #expect(CommandBox.fits(box, in: v) && !box.intersects(notch))
    #expect(box == CGRect(x: 576, y: 96, width: 360, height: 842))
    // A popover under an icon near the right edge, taller than the screen.
    let tall = CommandBox.clamped(CGRect(x: 1200, y: 950 - 1100, width: 360, height: 1100), to: v)
    #expect(tall == CGRect(x: 1152, y: 60, width: 360, height: 890))
    #expect(!tall.intersects(notch))
    // The #854 report: a short popover whose header went behind the menu bar.
    let short = CGRect(x: 1100, y: 982 - 420, width: 360, height: 420)
    #expect(!CommandBox.fits(short, in: v))
    #expect(CommandBox.clamped(short, to: v).maxY == 950)
}

@Test func withASecondDisplayAboveTheMainOneTheBoxOpensOnTheOneWithThePointer() {
    let screens = [fullHD, above]  // main first, as NSScreen.screens
    #expect(CommandBox.visibleFrame(at: CGPoint(x: 100, y: 2000), screens: screens) == above.visible)
    #expect(CommandBox.visibleFrame(at: CGPoint(x: 500, y: 500), screens: screens) == fullHD.visible)
    #expect(CommandBox.visibleFrame(at: CGPoint(x: -300, y: 2519), screens: screens) == above.visible)  // top-left corner
    #expect(CommandBox.visibleFrame(at: CGPoint(x: 5000, y: 5000), screens: screens) == fullHD.visible)  // off every display: main
    #expect(CommandBox.visibleFrame(at: .zero, screens: []) == nil)
    // On the upper display: under its own menu bar, not on the main display.
    let v = above.visible
    #expect(CommandBox.maxHeight(visibleFrame: v) == 1367)
    let box = floating(CGSize(width: 360, height: 608), on: v)
    #expect(box == CGRect(x: 780, y: 1875, width: 360, height: 608))
    #expect(CommandBox.fits(box, in: v) && !box.intersects(fullHD.frame))
    // A box on the main display that rose into the upper one comes back under the main menu bar.
    let rose = CommandBox.clamped(CGRect(x: 1000, y: 900, width: 360, height: 400), to: fullHD.visible)
    #expect(rose.maxY == 1055 && !rose.intersects(above.frame))
    // One hanging off the upper display's left edge moves right onto it.
    #expect(CommandBox.clamped(CGRect(x: -400, y: 1500, width: 360, height: 400), to: v).minX == -320)
    // Everything fits within tolerance of a fractional backing scale, and nothing larger slips through.
    #expect(CommandBox.fits(box.offsetBy(dx: 0, dy: v.maxY - box.maxY + 0.5), in: v))
    #expect(!CommandBox.fits(box.offsetBy(dx: 0, dy: v.maxY - box.maxY + 2), in: v))
}

@Test func openShortcutDefaultsToShiftCommandSpaceAndKeepsAnExplicitNone() throws {
    #expect(CompanionSettings().open == Shortcut.defaultOpen)
    #expect(Shortcut.defaultOpen.display == "⇧⌘Space")
    #expect(ShortcutRules.conflict(Shortcut.defaultOpen) == nil)
    // Never the talk shortcut on any Mac: ⌃Space, or ⌃⇧Space where macOS holds ⌃Space.
    #expect(Shortcut.defaultOpen != Shortcut.defaultTalk)
    #expect(Shortcut.defaultOpen != Shortcut(keyCode: 49, modifiers: [.control, .shift]))
    // Not a VoiceOver command (⌃⌥ is the VoiceOver modifier) or an input-source default (⌃Space, ⌃⌥Space).
    #expect(!Shortcut.defaultOpen.modifiers.isSuperset(of: [.control, .option]))
    #expect(ShortcutRules.allowed(Shortcut.defaultOpen, others: [Shortcut.defaultTalk]))
    // Settings saved before the shortcut existed get it.
    let old = try JSONDecoder().decode(CompanionSettings.self, from: Data(#"{"memoryEnabled":true}"#.utf8))
    #expect(old.open == Shortcut.defaultOpen)
    // Turned off stays off across a save and load.
    var off = CompanionSettings()
    off.open = nil
    let back = try JSONDecoder().decode(CompanionSettings.self, from: JSONEncoder().encode(off))
    #expect(back.open == nil)
    // A saved open shortcut equal to talk is dropped, talk wins.
    var clash = CompanionSettings()
    clash.talk = Shortcut.defaultOpen
    let loaded = try JSONDecoder().decode(CompanionSettings.self, from: JSONEncoder().encode(clash))
    #expect(loaded.talk == Shortcut.defaultOpen)
    #expect(loaded.open == nil)
}

@Test func defaultOpenShortcutIsFreeOnAMacWithFiveKeyboardLayouts() {
    // macOS input-source shortcuts (60, 61) never hold it, and it is never
    // the talk shortcut, whichever default talk this Mac gets.
    for sources in [1, 2, 5] {
        #expect(!SystemShortcuts.holds(Shortcut.defaultOpen, symbolicHotKeys: nil, keyboardSources: sources))
        let talk = SystemShortcuts.defaultTalk(symbolicHotKeys: nil, keyboardSources: sources)
        #expect(talk != Shortcut.defaultOpen)
        #expect(CommandBox.openShortcutProblem(open: Shortcut.defaultOpen, talk: talk, stop: nil, systemHeld: false) == nil)
    }
    #expect(Shortcut.defaultOpen != SystemShortcuts.fallbackTalk)
}

@Test func openShortcutClashesAreSaidPlainly() {
    let open = Shortcut.defaultOpen
    let talk = Shortcut.defaultTalk
    #expect(CommandBox.openShortcutProblem(open: open, talk: talk, stop: nil, systemHeld: false) == nil)
    #expect(CommandBox.openShortcutProblem(open: nil, talk: talk, stop: nil, systemHeld: true) == nil)
    #expect(CommandBox.openShortcutProblem(open: open, talk: open, stop: nil, systemHeld: false)?
        .contains("is your talk shortcut") == true)
    #expect(CommandBox.openShortcutProblem(open: open, talk: talk, stop: open, systemHeld: false)?
        .contains("is your stop shortcut") == true)
    #expect(CommandBox.openShortcutProblem(open: open, talk: talk, stop: nil, systemHeld: true)?
        .contains("switches the keyboard input source") == true)
    #expect(CommandBox.openShortcutProblem(open: open, talk: talk, stop: nil, systemHeld: false, registered: false)?
        .contains("already used by another app") == true)
    // Every note says where to fix it.
    #expect(CommandBox.openShortcutProblem(open: open, talk: open, stop: nil, systemHeld: false)?
        .contains("Settings > Shortcuts") == true)
}

@Test func everyFreefallShortcutNeedsItsOwnKeys() {
    let c = ShortcutRules.conflict(Shortcut.defaultTalk, others: [Shortcut.defaultTalk])
    #expect(c?.blocking == true)
    #expect(c?.message.contains("already a Freefall shortcut") == true)
    #expect(!ShortcutRules.allowed(Shortcut(keyCode: 53, modifiers: [.control]), others: []))  // Esc
    #expect(!ShortcutRules.allowed(Shortcut("cmd+space")!, others: []))  // Spotlight
}
