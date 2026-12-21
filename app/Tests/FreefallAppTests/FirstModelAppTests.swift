import Foundation
import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp

@MainActor
private func freshState(suite: String = "ai.freefall.app.first-model-tests") -> (AppState, UserDefaults) {
    KeychainStore.service = "ai.freefall.first-model-tests"  // never the real keys
    AppState.keyPresence.clear()
    let store = UserDefaults(suiteName: suite)!
    store.removePersistentDomain(forName: suite)
    let s = AppState(store: store)
    s.keyIsSaved = { _ in false }
    s.checkCodexSignIn = { done in done() }  // no `codex` process in tests
    s.listOllamaModels = { done in done([]) }  // no network in tests
    s.applyBrainSettings = {}
    return (s, store)
}

/// Nothing chosen and nothing on this Mac: the Demo model, marked as picked
/// for the user so a better one found later can replace it.
@MainActor @Test func aNewUserWithNothingSetUpStartsOnTheDemoModel() {
    let (s, store) = freshState()
    #expect(s.provider == "Demo")
    #expect(s.providerSpec == "fake:demo")
    #expect(s.providerPickedForMe)
    #expect(store.string(forKey: "provider") == "Demo", "saved, so the next launch keeps the pick")
    #expect(store.string(forKey: "model") == s.model)
}

@MainActor @Test func theSlowChecksUpgradeThePickBeforeTheFirstConnect() {
    let (s, _) = freshState()
    s.checkCodexSignIn = { [unowned s] done in
        s.chatgptSignIn = .chatgpt
        done()
    }
    var finished = false
    s.pickFirstModel { finished = true }
    let deadline = Date().addingTimeInterval(2)
    while !finished, Date() < deadline { RunLoop.main.run(until: Date().addingTimeInterval(0.01)) }
    #expect(finished)
    #expect(s.provider == ChatGPTPlan.providerName)
    #expect(s.providerPickedForMe, "still the app's pick, not the user's")
}

@MainActor @Test func aPulledOllamaVisionModelIsUsedWhenNothingElseWorks() {
    let (s, _) = freshState()
    s.listOllamaModels = { done in done(["llama3:8b", "qwen2.5vl:7b"]) }
    var finished = false
    s.pickFirstModel { finished = true }
    let deadline = Date().addingTimeInterval(2)
    while !finished, Date() < deadline { RunLoop.main.run(until: Date().addingTimeInterval(0.01)) }
    #expect(s.provider == "Local")
    #expect(s.model == "qwen2.5vl:7b")
}

@MainActor @Test func aProviderTheUserChoseIsNeverReplaced() {
    let (s, store) = freshState()
    s.chooseModel("Anthropic")
    #expect(!s.providerPickedForMe)
    #expect(store.string(forKey: "provider") == "Anthropic")
    s.checkCodexSignIn = { [unowned s] done in
        s.chatgptSignIn = .chatgpt
        done()
    }
    var finished = false
    s.pickFirstModel { finished = true }
    #expect(finished, "returns at once: nothing to check")
    #expect(s.provider == "Anthropic")
}

/// The disclosure names the company of the provider actually picked: a pick
/// that changes the company needs a new consent before anything is sent.
@MainActor @Test func aPickThatChangesTheCompanyAsksForTheDisclosureAgain() {
    let (s, _) = freshState()
    s.consent = Disclosure.Consent(accepted: Set(s.recipients(includeLive: false)))  // consent given for Demo
    s.keyIsSaved = { $0 == "OPENROUTER_API_KEY" }
    var finished = false
    s.pickFirstModel { finished = true }
    #expect(finished)
    #expect(s.provider == "OpenRouter")
    #expect(s.providerSpec == ModelChoice.defaultSpec)
    #expect(!s.disclosureAccepted, "OpenRouter was never shown in the disclosure")
    var disclosures = 0
    s.showDisclosure = { disclosures += 1 }
    s.connect()
    #expect(disclosures == 1)
    #expect(s.session == nil, "nothing is sent before the user accepts the new company")
    #expect(s.disclosureText.contains("OpenRouter"))
}

/// An install from before the pick saved the provider only when it changed:
/// it keeps OpenAI and its model, and is never picked for.
@MainActor @Test func anExistingInstallWithNoSavedProviderKeepsOpenAI() {
    for seed in [("onboarded", true as Any), ("model", "gpt-6-luna" as Any), ("disclosureRecipients", ["OpenAI"] as Any)] {
        KeychainStore.service = "ai.freefall.first-model-tests"
        let suite = "ai.freefall.app.first-model-existing"
        let store = UserDefaults(suiteName: suite)!
        store.removePersistentDomain(forName: suite)
        store.set(seed.1, forKey: seed.0)
        let s = AppState(store: store)
        #expect(s.provider == "OpenAI", "\(seed.0)")
        #expect(s.model == "gpt-6-luna")
        #expect(!s.providerPickedForMe)
        #expect(store.string(forKey: "provider") == "OpenAI", "saved, so it stays the same next launch")
    }
}

/// The old disclosureAccepted flag becomes consent to the companies of the
/// provider the install used (OpenAI), never to one a pick would choose.
@MainActor @Test func legacyConsentNeverNamesACompanyTheUserDidNotSee() {
    KeychainStore.service = "ai.freefall.first-model-tests"
    let suite = "ai.freefall.app.first-model-legacy"
    let store = UserDefaults(suiteName: suite)!
    store.removePersistentDomain(forName: suite)
    store.set(true, forKey: "disclosureAccepted")
    let s = AppState(store: store)
    #expect(s.provider == "OpenAI")
    #expect(s.consent.covers(["OpenAI"]))
    let openRouter = Disclosure.recipients(provider: "OpenRouter", model: ModelChoice.defaultModel, liveProvider: nil, openAIKey: false)
    #expect(!s.consent.covers(openRouter), "OpenRouter was never shown to this user")
}

/// A model the user typed is their choice: the next launch's pick keeps it.
@MainActor @Test func aTypedModelIsNeverReplacedByThePick() {
    let (s, store) = freshState()
    #expect(s.providerPickedForMe)
    s.model = "my-own-model"
    #expect(!s.providerPickedForMe)
    s.keyIsSaved = { $0 == "OPENROUTER_API_KEY" }
    var finished = false
    s.pickFirstModel { finished = true }
    #expect(finished)
    #expect(s.model == "my-own-model")
    #expect(store.string(forKey: "model") == "my-own-model")
}

@MainActor @Test func choosingTheCardTheAppPickedCountsAsTheUsersChoice() {
    let (s, _) = freshState()
    #expect(s.provider == "Demo" && s.providerPickedForMe)
    s.chooseModel("Demo")
    #expect(!s.providerPickedForMe)
}

/// The next launch reads the same store: it keeps the provider and model the
/// first launch ended on, never the OpenAI fallback for old installs.
@MainActor private func nextLaunch(_ store: UserDefaults) -> AppState {
    let s = AppState(store: store)
    s.keyIsSaved = { _ in false }
    s.checkCodexSignIn = { done in done() }
    s.listOllamaModels = { done in done([]) }
    s.applyBrainSettings = {}
    return s
}

@MainActor @Test func theFreshPickSurvivesOnboardingAndTheNextLaunch() {
    let (s, store) = freshState(suite: "ai.freefall.app.first-model-relaunch")
    var finished = false
    s.pickFirstModel { finished = true }
    #expect(finished)
    s.onboarded = true
    let next = nextLaunch(store)
    #expect(next.provider == s.provider && next.provider == "Demo")
    #expect(next.model == s.model)
    #expect(next.providerPickedForMe, "still the app's pick, so a better one may replace it")
}

@MainActor @Test func aFreshPickChangedByTheSlowChecksSurvivesTheNextLaunch() {
    let (s, store) = freshState(suite: "ai.freefall.app.first-model-relaunch")
    s.keyIsSaved = { $0 == "OPENROUTER_API_KEY" }
    var finished = false
    s.pickFirstModel { finished = true }
    #expect(finished)
    s.onboarded = true
    let next = nextLaunch(store)
    #expect(next.provider == "OpenRouter")
    #expect(next.model == s.model)
}

@MainActor @Test func aTypedModelSurvivesTheNextLaunch() {
    let (s, store) = freshState(suite: "ai.freefall.app.first-model-relaunch")
    s.model = "my-own-model"
    s.onboarded = true
    let next = nextLaunch(store)
    #expect(next.provider == s.provider)
    #expect(next.model == "my-own-model")
    #expect(!next.providerPickedForMe)
}

@MainActor @Test func tappingTheAlreadyPickedCardSurvivesTheNextLaunch() {
    let (s, store) = freshState(suite: "ai.freefall.app.first-model-relaunch")
    s.chooseModel(s.provider)
    s.onboarded = true
    let next = nextLaunch(store)
    #expect(next.provider == s.provider && next.provider == "Demo")
    #expect(next.model == s.model)
    #expect(!next.providerPickedForMe)
}
