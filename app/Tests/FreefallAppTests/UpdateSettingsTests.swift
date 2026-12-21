import Foundation
@testable import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp

/// A default install makes no update request: the daily check is off until
/// turned on, and with it off the daily tick never starts a check.
@MainActor
@Test func dailyUpdateCheckIsOffByDefaultAndTickDoesNothing() {
    let suite = "ai.freefall.app.update-default-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    #expect(!state.updateDaily)
    let u = UpdateController(state: state, appURL: URL(fileURLWithPath: "/nonexistent/Freefall.app"), current: "0.2.0")
    u.dailyTick()
    #expect(u.phase == .idle)
    #expect(store.object(forKey: "updateLastCheck") == nil)  // nothing was asked

    state.updateDaily = true
    #expect(store.bool(forKey: "updateDailyCheck"))
    #expect(AppState(store: store).updateDaily)
    // Checked within the last day: the tick still waits.
    store.set(Date(), forKey: "updateLastCheck")
    u.dailyTick()
    #expect(u.phase == .idle)
}

@MainActor
@Test func updateMenuFollowsThePhase() {
    let suite = "ai.freefall.app.update-menu-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let u = UpdateController(state: AppState(store: store), appURL: URL(fileURLWithPath: "/nonexistent/Freefall.app"),
                             current: "0.2.0")
    #expect(u.menuTitle == "Check for Updates…" && u.menuEnabled)
}

@MainActor
@Test func installGateAllowsRestingAndPausedConnectedSessions() {
    let suite = "ai.freefall.app.update-gate-resting-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    state.tasks = []  // never the history.json of the Mac running the tests
    let u = UpdateController(state: state, appURL: URL(fileURLWithPath: "/nonexistent/Freefall.app"), current: "0.2.0")

    state.status = .connected
    for resting in [BuddyState.idle, .listening, .paused, .done, .error] {
        state.label = resting
        #expect(!u.taskRunning)
        #expect(UpdateCheck.installGate(taskRunning: u.taskRunning) == .ready)
    }

    // Disconnected after a brain failure (e.g. rollback): a stale active label must not block.
    state.status = .unreachable("brain exited")
    state.label = .working
    #expect(!u.taskRunning)
    #expect(UpdateCheck.installGate(taskRunning: u.taskRunning) == .ready)
}

@MainActor
@Test func installGateWaitsForActiveTasksAndOpenMicrophone() {
    let suite = "ai.freefall.app.update-gate-active-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    state.tasks = []  // never the history.json of the Mac running the tests
    let u = UpdateController(state: state, appURL: URL(fileURLWithPath: "/nonexistent/Freefall.app"), current: "0.2.0")

    state.status = .connected
    for busy in [BuddyState.thinking, .working, .waiting] {
        state.label = busy
        #expect(u.taskRunning)
        #expect(UpdateCheck.installGate(taskRunning: u.taskRunning) == .waitForTask(UpdateCheck.stopTaskFirst))
    }

    state.label = .listening
    state.listening = true
    #expect(u.taskRunning)
    state.listening = false

    state.live = true
    #expect(u.taskRunning)
    state.live = false

    state.brainSession = "s_now"
    state.tasks = [TaskRecord(id: "t1", run: "s_now/1", title: "Open mail", state: "active", started: Date(), mode: "background")]
    #expect(u.taskRunning)
}

/// A task an earlier brain session left "active" (the app or the brain quit
/// mid-task) never finishes: it must not block Restart for good.
@MainActor
@Test func installGateIgnoresAnUnfinishedTaskOfAnEarlierSession() throws {
    let suite = "ai.freefall.app.update-gate-stale-tests"
    let (state, u) = try #require(restingUpdate(suite))
    defer { UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite) }
    state.status = .connected
    state.label = .listening
    state.brainSession = "s_now"
    state.tasks = [
        TaskRecord(id: "old", run: "s_before/3", title: "Open mail", state: "active", started: Date(), mode: "background"),
        TaskRecord(id: "older", run: nil, title: "Open notes", state: "active", started: Date(), mode: "background"),
    ]
    #expect(!u.taskRunning)
    // This session's task still counts, while connected.
    state.tasks.append(TaskRecord(id: "t1", run: "s_now/1", title: "Find a file", state: "active", started: Date(), mode: "background"))
    #expect(u.taskRunning)
    // A brain that exited runs no task: rollback goes through.
    state.status = .unreachable("brain exited")
    state.label = .working
    #expect(!u.taskRunning)
}

/// An idle label is not enough: a restart cuts short a confirmation still on
/// screen, a batch still queued or running and a key still held, whatever the
/// brain's label says or whether the brain is still connected.
@MainActor
private func restingUpdate(_ suite: String) -> (AppState, UpdateController)? {
    guard let store = UserDefaults(suiteName: suite) else { return nil }
    store.removePersistentDomain(forName: suite)
    let state = AppState(store: store)
    state.tasks = []  // never the history.json of the Mac running the tests
    let u = UpdateController(state: state, appURL: URL(fileURLWithPath: "/nonexistent/Freefall.app"), current: "0.2.0")
    return (state, u)
}

/// Every resting state #1179 lets Restart through: connected and Listening
/// or Paused, and disconnected.
private let restingStates: [(ConnectionStatus, BuddyState)] = [
    (.connected, .listening), (.connected, .paused), (.unreachable("brain exited"), .working),
]

@MainActor
@Test func installGateWaitsForAConfirmationOnScreen() throws {
    let suite = "ai.freefall.app.update-gate-confirm-tests"
    let (state, u) = try #require(restingUpdate(suite))
    defer { UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite) }
    // Stop (Paused) or a dropped brain leaves the pill up until it is answered or times out.
    state.overlay.model.requestConfirm(id: "k1", summary: "Send the email", countdown: 60)
    for (status, label) in restingStates {
        state.status = status
        state.label = label
        #expect(u.taskRunning)
        #expect(UpdateCheck.installGate(taskRunning: u.taskRunning) == .waitForTask(UpdateCheck.stopTaskFirst))
    }
    state.overlay.model.answerConfirm(false)
    state.status = .connected
    state.label = .listening
    #expect(!u.taskRunning)
}

@MainActor
@Test func installGateWaitsForAQueuedOrRunningBatch() throws {
    let suite = "ai.freefall.app.update-gate-batch-tests"
    let (state, u) = try #require(restingUpdate(suite))
    defer { UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite) }
    var cfg = SessionConfig()
    cfg.mode = .dryRun  // nothing can reach the OS
    let s = ClientSession(config: cfg)
    state.session = s
    let cmd = WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")
    for (status, label) in restingStates {
        state.status = status
        state.label = label
        s.queue = [cmd]  // queued
        #expect(u.taskRunning)
        s.queue = []
        s.inFlight = cmd  // running
        #expect(u.taskRunning)
        #expect(UpdateCheck.installGate(taskRunning: u.taskRunning) == .waitForTask(UpdateCheck.stopTaskFirst))
        s.inFlight = nil
        #expect(!u.taskRunning)
    }
    // A request typed while the brain (re)connects is sent once it is up.
    state.status = .connecting
    state.pendingText = [PendingText(text: "Open mail")]
    #expect(u.taskRunning)
    state.stop()  // Stop drops it, and Restart goes through
    #expect(!u.taskRunning)
}

@MainActor
@Test func installGateWaitsForAHeldKey() throws {
    let suite = "ai.freefall.app.update-gate-held-tests"
    let (state, u) = try #require(restingUpdate(suite))
    defer { UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite) }
    var cfg = SessionConfig()
    cfg.mode = .dryRun  // a recording poster: the key goes down nowhere
    let s = ClientSession(config: cfg)
    state.session = s
    #expect(s.executor.execute(.hold(key: "shift"), mapping: nil).ok)
    for (status, label) in restingStates {
        state.status = status
        state.label = label
        #expect(u.taskRunning)
        #expect(UpdateCheck.installGate(taskRunning: u.taskRunning) == .waitForTask(UpdateCheck.stopTaskFirst))
    }
    state.stop()  // Stop releases it, and Restart goes through
    #expect(s.executor.held.isEmpty)
    #expect(!u.taskRunning)
}
