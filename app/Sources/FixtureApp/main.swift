import AppKit
import SwiftUI

// FixtureApp: a tiny, deterministic target for Freefall's input tests.
// A search field, a Search button, a result label, and a Send button that asks
// for confirmation. An Archive button, a More popover (with its own Archive
// and a password field) and an Actions menu test transient targets; set
// FIXTURE_SCENARIO=popover or menu to open one at launch. Every control has an accessibility identifier so tests can
// read state back through AX. It never activates itself, so tests can prove
// that input reaches it while another app stays frontmost.

final class FixtureModel: ObservableObject {
    @Published var query = ""
    @Published var result = "No search yet"
    @Published var sendState = "Not sent"
    @Published var confirming = false
    @Published var searches = 0
    @Published var results: [String] = []
    @Published var opened = "Nothing opened"
    @Published var showMore = false  // the More popover
    @Published var showMenu = false  // the Actions menu
    @Published var passcode = ""

    func search() {
        searches += 1
        result = query.isEmpty ? "Type something first" : "Results for \(query)"
        results = query.isEmpty ? [] : (1...3).map { "\(query) result \($0)" }
        opened = "Nothing opened"
    }
}

/// A menu drawn inside the window, the way web pages (role="menu") and
/// Electron apps draw theirs: AX role AXMenu with AXMenuItem children. Unlike
/// a native NSMenu it runs no tracking loop, so it opens in an inactive app
/// and never takes the user's keyboard or pointer.
struct InlineMenu: NSViewRepresentable {
    let items: [(String, String)]
    let picked: (String) -> Void

    final class MenuView: NSView {
        override func isAccessibilityElement() -> Bool { true }
        override func accessibilityRole() -> NSAccessibility.Role? { .menu }
        override func accessibilityLabel() -> String? { "Actions" }
        override func draw(_ dirtyRect: NSRect) {
            NSColor.windowBackgroundColor.setFill()
            NSBezierPath(roundedRect: bounds, xRadius: 6, yRadius: 6).fill()
            NSColor.separatorColor.setStroke()
            NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: 6, yRadius: 6).stroke()
        }
    }

    final class ItemButton: NSButton {
        override func accessibilityRole() -> NSAccessibility.Role? { .menuItem }
    }

    final class Target: NSObject {
        let picked: (String) -> Void
        init(_ picked: @escaping (String) -> Void) { self.picked = picked }
        @objc func pick(_ sender: NSButton) { picked(sender.title) }
    }

    func makeCoordinator() -> Target { Target(picked) }

    func makeNSView(context: Context) -> NSView {
        let menu = MenuView()
        for (i, (title, id)) in items.enumerated() {
            let b = ItemButton(title: title, target: context.coordinator, action: #selector(Target.pick(_:)))
            b.isBordered = false
            b.alignment = .left
            b.setAccessibilityIdentifier(id)
            b.frame = NSRect(x: 8, y: 4 + 22 * (items.count - 1 - i), width: 104, height: 20)
            menu.addSubview(b)
        }
        return menu
    }

    func updateNSView(_ nsView: NSView, context: Context) {}
}

struct FixtureView: View {
    @ObservedObject var model: FixtureModel

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Fixture").font(.system(size: 20, weight: .semibold))
            HStack(spacing: 8) {
                TextField("Search", text: $model.query)
                    .textFieldStyle(.roundedBorder)
                    .accessibilityIdentifier("search-field")
                    .onSubmit { model.search() }
                Button("Search") { model.search() }
                    .keyboardShortcut(.defaultAction)
                    .accessibilityIdentifier("search-button")
            }
            Text(model.result)
                .font(.system(size: 14, design: .monospaced))
                .accessibilityIdentifier("result-label")
            // Search results: a list to point at ("open the second result").
            ForEach(Array(model.results.enumerated()), id: \.offset) { i, r in
                Button(r) { model.opened = "Opened \(r)" }
                    .buttonStyle(.link)
                    .accessibilityIdentifier("result-\(i + 1)")
            }
            Text(model.opened)
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
                .accessibilityIdentifier("opened-label")
            Divider()
            HStack(spacing: 8) {
                Button("Send") { model.confirming = true }
                    .accessibilityIdentifier("send-button")
                Text(model.sendState)
                    .foregroundStyle(.secondary)
                    .accessibilityIdentifier("send-state")
                Spacer(minLength: 0)
                // Same name as the popover's button: the table must rank the
                // open popover's one first (transient targets).
                Button("Archive") { model.opened = "Archived from the window" }
                    .accessibilityIdentifier("window-archive")
                Button("Actions") { model.showMenu.toggle() }
                    .accessibilityIdentifier("actions-button")
                    .overlay(alignment: .topTrailing) {
                        if model.showMenu {
                            InlineMenu(items: [("Rename", "menu-rename"), ("Archive", "menu-archive")]) { title in
                                model.opened = "\(title) from the menu"
                                model.showMenu = false
                            }
                            .frame(width: 120, height: 52)
                            .offset(y: -58)
                        }
                    }
                Button("More") { model.showMore = true }
                    .accessibilityIdentifier("more-button")
                    .popover(isPresented: $model.showMore, arrowEdge: .bottom) {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("More actions")
                            Button("Archive") { model.opened = "Archived from the popover"; model.showMore = false }
                                .accessibilityIdentifier("popover-archive")
                            Button("Keep") { model.showMore = false }
                                .accessibilityIdentifier("popover-keep")
                            SecureField("Passcode", text: $model.passcode)
                                .accessibilityIdentifier("popover-passcode")
                        }
                        .padding(12)
                        .frame(width: 180)
                    }
            }
            if model.confirming {
                HStack(spacing: 8) {
                    Text("Send this message?")
                    Button("Confirm") {
                        model.sendState = "Sent"
                        model.confirming = false
                    }.accessibilityIdentifier("confirm-send")
                    Button("Cancel") {
                        model.sendState = "Cancelled"
                        model.confirming = false
                    }.accessibilityIdentifier("cancel-send")
                }
            }
            Spacer(minLength: 0)
        }
        .padding(20)
        .frame(width: 420, height: 340, alignment: .topLeading)
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    let model = FixtureModel()
    var window: NSWindow?

    func installMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Quit FixtureApp", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        main.addItem(appItem)
        let editItem = NSMenuItem()
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        main.addItem(editItem)
        NSApp.mainMenu = main
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        installMenu()
        startEventLog()
        let w = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 420, height: 340),
            styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
        w.title = "FixtureApp"
        w.contentView = NSHostingView(rootView: FixtureView(model: model))
        w.isReleasedWhenClosed = false
        if let screen = NSScreen.main {
            // bottom-right corner of the main screen, away from where people work
            let f = screen.visibleFrame
            w.setFrameOrigin(NSPoint(x: f.maxX - 460, y: f.minY + 40))
        }
        // On every Space (also next to full-screen apps), so tests do not depend
        // on which Space the user is in. Show without activating: tests run
        // while another app stays frontmost.
        w.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        w.orderFront(nil)
        window = w
        FileHandle.standardError.write(Data("FixtureApp: window at \(w.frame) visible=\(w.isVisible)\n".utf8))
        if ProcessInfo.processInfo.environment["FIXTURE_ACTIVATE"] == "1" {
            NSApp.activate(ignoringOtherApps: true)
            w.makeKeyAndOrderFront(nil)
        }
        // FIXTURE_SCENARIO=popover|menu: open the More popover or the
        // Actions menu at launch, without activating, so tests read them
        // through AX with no input at all.
        switch ProcessInfo.processInfo.environment["FIXTURE_SCENARIO"] {
        case "popover":
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { self.model.showMore = true }
        case "menu":
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { self.model.showMenu = true }
        default:
            break
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) { log("terminating") }

    /// FIXTURE_LOG=1: log every input event the app receives (stderr), so
    /// tests can see what reached it and how.
    func startEventLog() {
        guard ProcessInfo.processInfo.environment["FIXTURE_LOG"] == "1" else { return }
        NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .keyUp, .flagsChanged, .leftMouseDown, .leftMouseUp, .rightMouseDown, .scrollWheel, .mouseMoved]) { e in
            var s = "event \(e.type.rawValue) win=\(e.windowNumber) loc=\(e.locationInWindow) mods=0x\(String(e.modifierFlags.rawValue, radix: 16))"
            if e.type == .keyDown || e.type == .keyUp { s += " key=\(e.keyCode) chars=\(e.characters ?? "")" }
            self.log(s)
            return e
        }
        NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: nil, queue: nil) { _ in
            self.log("window will close\n" + Thread.callStackSymbols.prefix(12).joined(separator: "\n"))
        }
    }

    func log(_ s: String) { FileHandle.standardError.write(Data("FixtureApp: \(s)\n".utf8)) }
}

/// `FixtureApp --render out.png [--dark]`: draw the window's content offscreen
/// (never shown, nothing on screen read) after a search for "invoice", and
/// write the controls' frames (points, top-left) to out.json. Used by
/// `freefall-client draw-shots` to put drawings over the fixture in screenshots.
func renderFixture(to path: String, dark: Bool) -> Int32 {
    _ = NSApplication.shared
    let model = FixtureModel()
    model.query = "invoice"
    model.search()
    let size = NSSize(width: 420, height: 340)
    let root = FixtureView(model: model).background(Color(nsColor: .windowBackgroundColor))
    let view = NSHostingView(rootView: root)
    view.frame = NSRect(origin: .zero, size: size)
    let appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
    view.appearance = appearance
    let w = NSWindow(contentRect: view.frame, styleMask: [.borderless], backing: .buffered, defer: true)
    w.appearance = appearance
    w.contentView = view
    view.layoutSubtreeIfNeeded()
    guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size.width * 2), pixelsHigh: Int(size.height * 2),
                                     bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                     colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else { return 1 }
    rep.size = size
    NSAppearance.current = appearance
    view.cacheDisplay(in: view.bounds, to: rep)
    guard let png = rep.representation(using: .png, properties: [:]) else { return 1 }
    var frames: [String: [Double]] = [:]
    func walk(_ v: NSView) {
        for s in v.subviews {
            if let c = s as? NSControl {
                var r = view.convert(s.bounds, from: s)
                if !view.isFlipped { r.origin.y = size.height - r.maxY }
                let name = (c as? NSTextField)?.placeholderString ?? (c as? NSButton)?.title ?? c.stringValue
                if !name.isEmpty, frames[name] == nil { frames[name] = [r.minX, r.minY, r.width, r.height] }
            }
            walk(s)
        }
    }
    walk(view)
    do {
        try png.write(to: URL(fileURLWithPath: path))
        let json = try JSONSerialization.data(withJSONObject: frames, options: [.sortedKeys, .prettyPrinted])
        try json.write(to: URL(fileURLWithPath: (path as NSString).deletingPathExtension + ".json"))
    } catch {
        FileHandle.standardError.write(Data("FixtureApp: \(error)\n".utf8))
        return 1
    }
    return 0
}

if let i = CommandLine.arguments.firstIndex(of: "--render"), i + 1 < CommandLine.arguments.count {
    exit(renderFixture(to: CommandLine.arguments[i + 1], dark: CommandLine.arguments.contains("--dark")))
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
