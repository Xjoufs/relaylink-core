import io
p = r"Sources\RelayLinkApp\BackgroundAudio.swift"
src = '''import AVFoundation
import Foundation

/// 后台保活：循环播放一段听不见的极短音频，拿"音频"后台模式换执行时间。
///
/// 为什么不用定位后台模式：我们自己的 App 一旦启动导航级 CoreLocation 订阅，就会和
/// 正在消费本配件定位流的 locationd 抢同一套状态（2026-12-04 把用户手机的地图和微信
/// 一起拖死过）。音频模式不碰定位子系统，是这里唯一安全的选择。
final class BackgroundAudioKeepAlive {

    static let shared = BackgroundAudioKeepAlive()

    private var player: AVAudioPlayer?
    private var sessionActive = false

    private init() {}

    /// 采样率 8 kHz、时长 4 秒、振幅极小的正弦，循环播放时的功耗与体积都可以忽略。
    private static func makeSilentWAV(seconds: Int = 4, sampleRate: Int = 8_000) -> Data {
        let frames = seconds * sampleRate
        var samples = Data(capacity: frames * 2)
        for index in 0 ..< frames {
            // 大约 -60 dBFS：人耳在正常音量下听不到，但音频管线认为是"有内容在播"。
            let value = Int16(sin(Double(index) * 2 * .pi * 440.0 / Double(sampleRate)) * 33.0)
            withUnsafeBytes(of: value.littleEndian) { samples.append(contentsOf: $0) }
        }
        var wav = Data()
        func append(_ text: String) { wav.append(text.data(using: .ascii)!) }
        func append32(_ value: UInt32) { withUnsafeBytes(of: value.littleEndian) { wav.append(contentsOf: $0) } }
        func append16(_ value: UInt16) { withUnsafeBytes(of: value.littleEndian) { wav.append(contentsOf: $0) } }
        append("RIFF"); append32(UInt32(36 + samples.count)); append("WAVE")
        append("fmt "); append32(16); append16(1); append16(1)
        append32(UInt32(sampleRate)); append32(UInt32(sampleRate * 2)); append16(2); append16(16)
        append("data"); append32(UInt32(samples.count))
        wav.append(samples)
        return wav
    }

    /// 挂上之后调用；失败只记日志，不影响主流程。
    func start(onNote: ((String) -> Void)? = nil) {
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, mode: .default, options: [.mixWithOthers])
            try session.setActive(true)
            sessionActive = true
            let player = try AVAudioPlayer(data: Self.makeSilentWAV())
            player.numberOfLoops = -1
            player.volume = 0.01
            player.prepareToPlay()
            player.play()
            self.player = player
            onNote?("后台音频保活：已开始")
        } catch {
            onNote?("后台音频保活失败：\\(error.localizedDescription)")
        }
    }

    func stop(onNote: ((String) -> Void)? = nil) {
        player?.stop()
        player = nil
        if sessionActive {
            try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
            sessionActive = false
        }
        onNote?("后台音频保活：已停止")
    }
}
'''
io.open(p, "w", encoding="utf-8", newline="\n").write(src)
print("written")
