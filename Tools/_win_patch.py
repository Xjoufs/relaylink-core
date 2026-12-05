import io
p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

def rep(old, new):
    global s
    assert s.count(old) == 1, old[:60]
    s = s.replace(old, new)

# P1-a：自动重挂期间不要拆掉音频保活（后台里拆了就可能再也起不来）
rep("""        BackgroundAudioKeepAlive.shared.stop()
        if userInitiated { reattachRounds = 0 }""",
    """        // 自动重挂（userInitiated == false）只是换端点，必须把后台保活留着：
        // 后台里把它停掉，app 可能在 1.2 秒的重挂间隙被系统挂起，再也起不来。
        if userInitiated { BackgroundAudioKeepAlive.shared.stop() }
        if userInitiated { reattachRounds = 0 }""")

# P1-d：窗口按死线计时，不用"每秒减一"，否则挂起期间计数落后于墙钟
rep("""    private func startExperimentWindow() {
        experimentTask?.cancel()
        experimentRemaining = experimentWindowSeconds
        let myGeneration = generation
        experimentTask = Task { @MainActor [weak self] in
            while true {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                guard let self, !Task.isCancelled, self.generation == myGeneration, self.running else { return }
                self.experimentRemaining = max(0, self.experimentRemaining - 1)
                if self.experimentRemaining == 0 {
                    self.note("实验窗口 \\(self.experimentWindowSeconds) 秒到点，自动摘除")
                    self.stop(userInitiated: true)
                    return
                }
            }
        }
    }""",
    """    private func startExperimentWindow() {
        // 重挂会再次调用 start()：同一轮实验不能因为重挂就把窗口重置成满额，
        // 否则 5 次重挂最坏能拖到十几分钟，与"绝不过夜"的初衷相反。
        if experimentDeadline == nil {
            experimentDeadline = Date().addingTimeInterval(TimeInterval(experimentWindowSeconds))
        }
        guard let deadline = experimentDeadline else { return }
        experimentTask?.cancel()
        experimentRemaining = max(0, Int(deadline.timeIntervalSinceNow.rounded(.up)))
        let myGeneration = generation
        experimentTask = Task { @MainActor [weak self] in
            while true {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                guard let self, !Task.isCancelled, self.generation == myGeneration, self.running else { return }
                // 按死线算，而不是"每秒减一"：后台被挂起时 sleep 会跳拍，计数会落后于墙钟。
                let left = max(0, Int(deadline.timeIntervalSinceNow.rounded(.up)))
                self.experimentRemaining = left
                if left == 0 {
                    self.note("实验窗口 \\(self.experimentWindowSeconds) 秒到点，自动摘除")
                    self.stop(userInitiated: true)
                    return
                }
            }
        }
    }""")

rep("""    private let experimentWindowSeconds = 150
    private var experimentTask: Task<Void, Never>?""",
    """    private let experimentWindowSeconds = 150
    private var experimentDeadline: Date?
    private var experimentTask: Task<Void, Never>?""")

# stop() 里清死线
rep("""        experimentTask?.cancel()
        experimentTask = nil
        experimentRemaining = 0""",
    """        experimentTask?.cancel()
        experimentTask = nil
        experimentDeadline = nil
        experimentRemaining = 0""")

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
