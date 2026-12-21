import AudioToolbox
import AVFoundation
import Testing
@testable import FreefallClient

/// Synthetic microphone data. No audio device, tap or permission prompt.
@Suite struct DiscreteMicrophoneTests {
    @Test(arguments: [3, 9])
    func discreteMicKeepsTheFirstInputChannel(_ channels: Int) throws {
        let tag = kAudioChannelLayoutTag_DiscreteInOrder | UInt32(channels)
        let layout = try #require(AVAudioChannelLayout(layoutTag: tag))
        let format = AVAudioFormat(standardFormatWithSampleRate: 48_000, channelLayout: layout)
        let input = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 4_800))
        input.frameLength = input.frameCapacity
        let data = try #require(input.floatChannelData)
        for ch in 0..<channels {
            for i in 0..<Int(input.frameLength) {
                data[ch][i] = ch == 0 ? 0.25 * sin(2 * .pi * 440 * Float(i) / 48_000) : 0
            }
        }
        let converter = try #require(PCMConverter(from: format))
        let samples = converter.convert(input)
        #expect(samples.count >= 960)  // at least one 40 ms packet at 24 kHz
        #expect(AudioLevel.rms(samples) > 0.1)

        // The other channels do not contribute to a mono capture.
        for ch in 0..<channels {
            for i in 0..<Int(input.frameLength) { data[ch][i] = ch == 0 ? 0 : 0.25 }
        }
        let silent = try #require(PCMConverter(from: format)).convert(input)
        #expect(!silent.isEmpty && AudioLevel.rms(silent) < 0.001)
    }
}
