import Foundation
import FreefallClient
import FreefallCore

/// "Copy a report" (Settings > About, and the card that shows a problem).
/// What goes in, and what never does, is `DiagnosticReport`'s job; this
/// gathers the app's side of it.
extension AppState {
    /// The last 64 KB of each brain log, current first. Missing files are skipped.
    func brainLogsForReport(maxBytes: Int = 64 * 1024) -> [(name: String, text: String)] {
        let urls = [brain.logURL] + BrainLogs.previous(brain.logURL)
        return urls.compactMap { url in
            guard let data = try? Data(contentsOf: url) else { return nil }
            return (url.lastPathComponent, String(decoding: data.suffix(maxBytes), as: UTF8.self))
        }
    }

    func reportFacts(now: Date = Date()) -> DiagnosticReport.Facts {
        let account = BrainLaunch.provider(named: provider).keyAccount
        let key = account.map { keyIsSaved($0) ? "saved" : "missing" } ?? "not-needed"
        let brainState: String = switch status {
        case .off: "off"
        case .connecting: "connecting"
        case .connected: "connected"
        case .unreachable(let why): "unreachable (\(why))"
        }
        let last = tasks.first.map {
            DiagnosticReport.LastTask(state: $0.state, mode: $0.mode, steps: $0.steps.count, seconds: $0.duration)
        }
        return DiagnosticReport.Facts(
            appVersion: Freefall.version, macOS: ProcessInfo.processInfo.operatingSystemVersionString,
            macModel: Self.macModel(), mode: mode.rawValue, captureMode: captureMode.rawValue,
            provider: provider, model: model, modelKey: key, brain: "\(brainState) at \(brainURL)",
            permissions: currentPermissions(now: now), lastTask: last,
            lastProblem: answerIsProblem ? answer : nil)
    }

    /// The report text. Saved keys are read only to remove them from it:
    /// every saved key, not only the current brain's, since brain.1-3.log may
    /// come from a brain that used another provider.
    func diagnosticReport() -> String {
        let secrets = Array(brainKeys(BrainLaunch.everyKeyAccount(stored: savedKeyAccounts())).values)
        return DiagnosticReport.text(reportFacts(), logs: brainLogsForReport(), secrets: secrets)
    }

    func copyReport() {
        answerNote = pasteboard.write(diagnosticReport()) ? "Report copied" : "Could not copy"
    }

    static func macModel() -> String {
        var size = 0
        guard sysctlbyname("hw.model", nil, &size, nil, 0) == 0, size > 0 else { return "unknown" }
        var bytes = [CChar](repeating: 0, count: size)
        guard sysctlbyname("hw.model", &bytes, &size, nil, 0) == 0 else { return "unknown" }
        return String(cString: bytes)
    }
}
