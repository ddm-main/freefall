import AppKit
import FreefallClient
import FreefallCore

/// Settings > Privacy's per-app notes: runs the brain's `notes --json` with its
/// own Python (the bundled one first), off the main thread, and keeps what it
/// answered. The brain stores the notes; this only shows and edits them.
final class AppNotesModel: ObservableObject {
    @Published private(set) var answer = AppNotes.Answer(ok: true, error: nil, app: nil, apps: [:], enabled: true)
    @Published private(set) var error: String?
    @Published private(set) var working = false
    /// The running apps' names, as macOS reports them (localized).
    @Published private(set) var choices: [String] = []
    private let work = DispatchQueue(label: "ai.freefall.app-notes")
    private let appPath: String

    init(appPath: String = Bundle.main.bundleURL.path) {
        self.appPath = appPath
    }

    func refreshChoices() {
        let running = NSWorkspace.shared.runningApplications.map {
            (name: $0.localizedName, regular: $0.activationPolicy == .regular)
        }
        choices = AppNotes.choices(running: running, own: NSRunningApplication.current.localizedName)
    }

    func refresh() { run(AppNotes.listArguments) }
    func add(app: String, note: String, done: @escaping (Bool) -> Void = { _ in }) {
        run(AppNotes.addArguments(app: app, note: note), done: done)
    }
    func remove(app: String) { run(AppNotes.removeArguments(app: app)) }

    private func run(_ arguments: [String], done: @escaping (Bool) -> Void = { _ in }) {
        guard !working else { return }
        guard let cmd = try? BrainLaunch.pythonCommand(
            arguments, install: BrainProcess.readInstall(), bundlePath: appPath,
            uvCandidates: BrainProcess.uvCandidates, exists: { FileManager.default.fileExists(atPath: $0) })
        else {
            error = BrainLaunch.notInstalledMessage
            done(false)
            return
        }
        working = true
        let runner = UpdateCheck.Runner(command: cmd)
        work.async { [weak self] in
            let got = runner.run(arguments, timeout: 30).flatMap(AppNotes.parse)
            DispatchQueue.main.async {
                guard let self else { return }
                self.working = false
                if let got {
                    self.answer = got
                    self.error = got.ok ? nil : got.error
                } else {
                    self.error = "The brain did not answer. Try again in a moment."
                }
                done(got?.ok == true)
            }
        }
    }
}
