import io
p = r"Sources\RelayLinkApp\BackgroundAudio.swift"
s = io.open(p, encoding="utf-8").read()

def rep(old, new):
    global s
    assert s.count(old) == 1, old[:60]
    s = s.replace(old, new)

rep("""    private func tick() {
        guard isRunning else { return }
        beat += 1
        // 中断期间（来电、闹钟）不要抢音频焦点，等 .ended 再恢复。
        if isInterrupted { return }
        if player?.isPlaying == true {
            if beat <= 6 { noteSink?("后台音频保活：心跳 \\(beat) 仍在播放") }
            return
        }
        guard restartFailures < 3 else { return }
        restartFailures += 1
        let played = restartPlayback()
        noteSink?("后台音频保活：心跳 \\(beat) 发现已停播，重开 play=\\(played) 失败次数=\\(restartFailures)")
    }""",
    """    private func tick() {
        guard isRunning else { return }
        beat += 1
        if player?.isPlaying == true {
            // 播放正常就清掉失败计数与中断闩锁：否则一次失败会把恢复路径永久关掉。
            restartFailures = 0
            if isInterrupted {
                isInterrupted = false
                noteSink?("后台音频保活：已恢复播放（中断闩锁解除）")
            }
            if beat <= 6 { noteSink?("后台音频保活：心跳 \\(beat) 仍在播放") }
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
        noteSink?("后台音频保活：心跳 \\(beat) 发现已停播，重开 play=\\(played) 失败次数=\\(restartFailures)")
    }""")

rep("""    private var isInterrupted = false""",
    """    private var isInterrupted = false
    private var interruptedBeats = 0""")

rep("""                case .began:
                    self.isInterrupted = true
                    self.noteSink?("后台音频保活：被中断（系统接管音频）")
                case .ended:
                    self.isInterrupted = false
                    self.restartFailures = 0
                    let played = self.restartPlayback()
                    self.noteSink?("后台音频保活：中断结束，恢复 play=\\(played)")""",
    """                case .began:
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
                    self.noteSink?("后台音频保活：中断结束，恢复 play=\\(played)")""")

rep("""        isInterrupted = false
        restartFailures = 0""",
    """        isInterrupted = false
        interruptedBeats = 0
        restartFailures = 0""")

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
