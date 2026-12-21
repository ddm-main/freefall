import Foundation
import Testing
@testable import FreefallCore

/// "Sign in with ChatGPT" runs `codex login` from the app
/// instead of telling the user to open Terminal.
@Suite struct ChatGPTSignInTests {
    @Test func theSignInRunsCodexLoginOnly() {
        #expect(ChatGPTPlan.signInArguments == ["login"])
        #expect(ChatGPTPlan.signInTimeout == 180)
    }

    @Test func signInIsOfferedOnlyWhenCodexIsInstalledAndNotOnTheChatGPTPlan() {
        #expect(ChatGPTPlan.SignIn.signedOut.canSignIn)
        #expect(ChatGPTPlan.SignIn.apiKey.canSignIn)
        #expect(ChatGPTPlan.SignIn.unknown.canSignIn)
        #expect(!ChatGPTPlan.SignIn.chatgpt.canSignIn)
        #expect(!ChatGPTPlan.SignIn.missing.canSignIn)
        #expect(!ChatGPTPlan.SignIn.unchecked.canSignIn)
        #expect(!ChatGPTPlan.SignIn.signedOut.summary.contains("Terminal"), "the app signs in, not a Terminal step")
    }

    @Test func onlyOpenAIsOwnHTTPSSignInPageIsEverOffered() {
        let good = "Starting local login server on http://localhost:1455.\nIf your browser did not open, navigate to this URL to authenticate:\n\nhttps://auth.openai.com/oauth/authorize?response_type=code&client_id=app_x&state=abc\n"
        #expect(ChatGPTPlan.signInPage(in: good)?.absoluteString
            == "https://auth.openai.com/oauth/authorize?response_type=code&client_id=app_x&state=abc")
        #expect(ChatGPTPlan.signInPage(in: "go to <https://auth.openai.com/x>.")?.host == "auth.openai.com")
        #expect(ChatGPTPlan.signInPage(in: "http://auth.openai.com/oauth") == nil, "not HTTPS")
        #expect(ChatGPTPlan.signInPage(in: "https://auth.openai.com.evil.example/oauth") == nil)
        #expect(ChatGPTPlan.signInPage(in: "https://evil.example/https://auth.openai.com/") == nil)
        let withUser = "https://" + "user" + "@auth.openai.com/oauth"  // built here: the export scan reads the literal as an email
        #expect(ChatGPTPlan.signInPage(in: withUser) == nil, "a user part before the host")
        #expect(ChatGPTPlan.signInPage(in: "https://auth.openai.com:8443/oauth") == nil)
        #expect(ChatGPTPlan.signInPage(in: "http://localhost:1455/auth/callback") == nil)
    }

    @Test func eachWayItCanEndSaysWhatHappened() {
        #expect(ChatGPTPlan.signInFailure(exitCode: 0, timedOut: false, cancelled: false, after: .chatgpt) == nil)
        #expect(ChatGPTPlan.signInFailure(exitCode: 15, timedOut: false, cancelled: true, after: .signedOut) == "Sign-in cancelled.")
        #expect(ChatGPTPlan.signInFailure(exitCode: 15, timedOut: true, cancelled: false, after: .signedOut)?
            .contains("longer than 3 minutes") == true)
        #expect(ChatGPTPlan.signInFailure(exitCode: 0, timedOut: false, cancelled: false, after: .apiKey)?
            .contains("still signed in with an API key") == true)
        #expect(ChatGPTPlan.signInFailure(exitCode: 1, timedOut: false, cancelled: false, after: .signedOut)
            == "Codex could not finish signing in (exit 1). Try again.")
        #expect(ChatGPTPlan.signInFailure(exitCode: 0, timedOut: false, cancelled: false, after: .unknown)?
            .contains("did not report a ChatGPT sign-in") == true)
    }
}
