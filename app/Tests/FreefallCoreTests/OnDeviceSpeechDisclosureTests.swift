import Testing
@testable import FreefallCore

/// The on-device speech fallback sends nothing, and the disclosure page says so.
@Suite struct OnDeviceSpeechDisclosureTests {
    @Test func theDisclosureNamesAppleSpeechAsOnThisMac() {
        #expect(Disclosure.onDeviceSpeech.contains("Apple's speech recognition does it on this Mac"))
        #expect(Disclosure.onDeviceSpeech.contains("Nothing is sent"))
        // It is never a recipient: the company list stays what the models send to.
        #expect(!Disclosure.recipients(provider: "OpenAI", model: nil, liveProvider: nil, openAIKey: true).contains("Apple"))
    }
}
