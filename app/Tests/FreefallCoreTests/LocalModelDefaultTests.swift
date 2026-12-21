import Foundation
import Testing
@testable import FreefallCore

/// X, 16 Dec: "overhyped, lots of options but not working very well". Picking
/// Local gave a 7B Qwen2.5-VL that clicks in pixels, while the README already
/// recommends the smaller Qwen3-VL 4B (0-1000 grid, mapped by the brain), and
/// onboarding only said "pull the model once" without naming it.
@Suite struct LocalModelDefaultTests {
    @Test func localDefaultsToTheModelTheReadmeRecommends() {
        #expect(BrainLaunch.provider(named: "Local").defaultModel == "qwen3-vl:4b-instruct")
        #expect(BrainLaunch.spec(provider: "Local", model: "") == "ollama:qwen3-vl:4b-instruct")
        #expect(BrainLaunch.spec(provider: "Local", model: "llava") == "ollama:llava", "a chosen model still wins")
    }

    @Test func onboardingNamesTheExactPullCommand() {
        let empty = BrainLaunch.localPullHint(model: "")
        #expect(empty.contains("ollama pull qwen3-vl:4b-instruct once in Terminal (a 3.3 GB download)"))
        #expect(empty.contains("Freefall never downloads it for you."))
        #expect(BrainLaunch.localPullHint(model: "qwen3-vl:4b-instruct") == empty)
        let other = BrainLaunch.localPullHint(model: " llava:13b ")
        #expect(other.contains("ollama pull llava:13b once in Terminal."))
        #expect(!other.contains("GB"), "the size is known only for the default")
    }
}
