# Homebrew cask template, filled at release: the Release workflow sets `version`
# and `sha256` (the SHA-256 of Freefall-macOS.dmg as listed in SHA256SUMS) and
# attaches the filled freefall.rb to the release. The zero placeholder below
# never matches a real download, so an unfilled cask fails closed.
cask "freefall" do
  version "0.0.0"
  sha256 "0000000000000000000000000000000000000000000000000000000000000000"

  url "https://github.com/ddm-main/FreeFall/releases/download/v#{version}/Freefall-macOS.dmg",
      verified: "github.com/ddm-main/FreeFall/"
  name "Freefall"
  desc "Open-source voice and screen agent that clicks and types in your apps"
  homepage "https://github.com/ddm-main/FreeFall"

  livecheck do
    url :url
    strategy :github_latest
  end

  depends_on arch: :arm64
  depends_on macos: ">= :sonoma"

  app "Freefall.app"

  zap trash: [
    "~/.config/freefall",
    "~/.freefall",
    "~/Library/Application Support/Freefall",
    "~/Library/Logs/Freefall",
    "~/Library/Preferences/ai.freefall.app.plist",
  ]

  caveats <<~EOS
    Freefall is not notarized yet. The first time you open it, macOS blocks it:
    open System Settings > Privacy & Security and click Open Anyway.
  EOS
end
