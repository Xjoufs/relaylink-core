import AVFoundation
import Foundation
import UIKit

/// 后台保活：循环播放一段听不见的极短音频，拿"音频"后台模式换执行时间。
///
/// 为什么不用定位后台模式：我们自己的 App 一旦启动导航级 CoreLocation 订阅，就会和
/// 正在消费本配件定位流的 locationd 抢同一套状态（2026-12-04 把用户手机的地图和微信
/// 一起拖死过）。音频模式不碰定位子系统，是这里唯一安全的选择。
@MainActor
final class BackgroundAudioKeepAlive {

    static let shared = BackgroundAudioKeepAlive()

    private(set) var isRunning = false

    private var player: AVAudioPlayer?
    private var sessionActive = false
    private var backgroundTask: UIBackgroundTaskIdentifier = .invalid
    private var heartbeat: Timer?
    private var interruptionObserver: NSObjectProtocol?
    private var isInterrupted = false
    private var interruptedBeats = 0
    private var restartFailures = 0
    private var beat = 0
    /// 播报回调由调用方注入；生命周期与单例一致，不需要 weak（闭包捕获的是 weak self）。
    private var noteSink: ((String) -> Void)?

    private init() {}

    /// 采样率 8 kHz、时长 4 秒、振幅极小的正弦；只有这一层衰减，避免输出落到数字静默边缘。
    private static func makeLowAmplitudeWAV(seconds: Int = 4, sampleRate: Int = 8_000) -> Data {
        let frames = seconds * sampleRate
        var samples = Data(capacity: frames * 2)
        for index in 0 ..< frames {
            // 约 -60 dBFS：人耳几乎听不到，但音频管线认为是"有内容在播"。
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
        if let onNote { noteSink = onNote }
        guard !isRunning else { return }
        beginBackgroundTask()
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, mode: .default, options: [.mixWithOthers])
            try session.setActive(true)
            sessionActive = true
            let audio = try AVAudioPlayer(data: Self.makeLowAmplitudeWAV())
            audio.numberOfLoops = -1
            let prepared = audio.prepareToPlay()
            let played = audio.play()
            player = audio
            isRunning = true
            restartFailures = 0
            noteSink?("后台音频保活：已开始（prepare=\(prepared) play=\(played) playing=\(audio.isPlaying) 路由=\(session.currentRoute.outputs.map(\.portType.rawValue).joined(separator: ","))）")
            observeInterruptions()
            startHeartbeat()
        } catch {
            // 失败必须回滚：会话激活着却没有播放，会影响整机音频路由而且没人再关它。
            player?.stop()
            player = nil
            if sessionActive {
                try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
                sessionActive = false
            }
            endBackgroundTask()
            isRunning = false
            noteSink?("后台音频保活失败：\(error.localizedDescription)")
        }
    }

    func stop() {
        heartbeat?.invalidate()
        heartbeat = nil
        beat = 0
        if let observer = interruptionObserver {
            NotificationCenter.default.removeObserver(observer)
            interruptionObserver = nil
        }
        isInterrupted = false
        interruptedBeats = 0
        restartFailures = 0
        player?.stop()
        player = nil
        if sessionActive {
            try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
            sessionActive = false
        }
        endBackgroundTask()
        let wasRunning = isRunning
        isRunning = false
        if wasRunning { noteSink?("后台音频保活：已停止") }
        noteSink = nil
    }

    // MARK: - 每 5 秒核对播放状态：被系统掐掉就重开，并留下证据
    private func startHeartbeat() {
        heartbeat?.invalidate()
        let timer = Timer(timeInterval: 5, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.tick() }
        }
        RunLoop.main.add(timer, forMode: .common)
        heartbeat = timer
    }

    private func tick() {
        guard isRunning else { return }
        beat += 1
        if player?.isPlaying == true {
            // 播放正常就清掉失败计数与中断闩锁：否则一次失败会把恢复路径永久关掉。
            restartFailures = 0
            if isInterrupted {
                isInterrupted = false
                noteSink?("后台音频保活：已恢复播放（中断闩锁解除）")
            }
            if beat <= 6 { noteSink?("后台音频保活：心跳 \(beat) 仍在播放") }
            return
        }
        // 中断期间（来电、闹钟）不要抢音频焦点，但闩锁必须有超时：
        // .ended 通知丢失时若无条件 return，保活会静默死亡而且永远不自愈。
        if isInterrupted {
            if interruptedBeats < 12 {
                interruptedBeats += 1
                return
            }
            isInterrupted = false
            interruptedBeats = 0
            noteSink?("后台音频保活：中断超过 60 秒没有结束通知，强制恢复")
        }
        guard restartFailures < 3 else { return }
        restartFailures += 1
        let played = restartPlayback()
        noteSink?("后台音频保活：心跳 \(beat) 发现已停播，重开 play=\(played) 失败次数=\(restartFailures)")
    }

    @discardableResult
    private func restartPlayback() -> Bool {
        guard let player else { return false }
        try? AVAudioSession.sharedInstance().setActive(true)
        return player.play()
    }

    private func observeInterruptions() {
        guard interruptionObserver == nil else { return }
        interruptionObserver = NotificationCenter.default.addObserver(
            forName: AVAudioSession.interruptionNotification,
            object: AVAudioSession.sharedInstance(),
            queue: .main
        ) { [weak self] note in
            MainActor.assumeIsolated {
                guard let self, self.isRunning,
                      let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
                      let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
                switch type {
                case .began:
                    self.isInterrupted = true
                    self.interruptedBeats = 0
                    self.noteSink?("后台音频保活：被中断（系统接管音频）")
                case .ended:
                    // 系统说"不必恢复"时不要硬抢音频焦点，交给心跳兜底。
                    let options = AVAudioSession.InterruptionOptions(
                        rawValue: note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0)
                    self.isInterrupted = false
                    self.interruptedBeats = 0
                    self.restartFailures = 0
                    guard options.contains(.shouldResume) || self.player?.isPlaying != true else {
                        self.noteSink?("后台音频保活：中断结束但系统不建议恢复")
                        return
                    }
                    let played = self.restartPlayback()
                    self.noteSink?("后台音频保活：中断结束，恢复 play=\(played)")
                @unknown default:
                    break
                }
            }
        }
    }

    // MARK: - 额外的后台执行时间（音频刚起效前的过渡期）
    private func beginBackgroundTask() {
        endBackgroundTask()
        backgroundTask = UIApplication.shared.beginBackgroundTask(withName: "RelayLinkKeepAlive") { [weak self] in
            MainActor.assumeIsolated {
                self?.noteSink?("后台任务即将到期")
                self?.endBackgroundTask()
            }
        }
    }

    private func endBackgroundTask() {
        guard backgroundTask != .invalid else { return }
        UIApplication.shared.endBackgroundTask(backgroundTask)
        backgroundTask = .invalid
    }
}
