import io
p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

def rep(old, new, count=1):
    global s
    assert s.count(old) == count, (old[:40], s.count(old))
    s = s.replace(old, new)

rep("""    /// 单次实验窗口：从挂载成功起最多 60 秒，到点自动摘除。
    /// 这不是"省电"选项——是一个 60 秒的硬上限：定位消费者不会在你手机里过夜。""",
    """    /// 单次实验窗口：从挂载成功起最多 150 秒，到点自动摘除。
    /// 这不是"省电"选项——是一个硬上限：定位消费者不会在你手机里过夜。
    /// 150 秒是因为"切到地图点定位"这段人工操作要花几十秒，60 秒会被吃掉大半。""")

rep('        self.note("实验窗口 60 秒到点，自动摘除")',
    '        self.note("实验窗口 \\(self.experimentWindowSeconds) 秒到点，自动摘除")')

rep("        experimentRemaining = 150",
    "        experimentRemaining = experimentWindowSeconds")

rep("""    /// 单次实验窗口：从挂载成功起最多 60 秒，到点自动摘除，绝不把配件留在手机里。""",
    """    /// 记录前后台相位切换：定位流突然断掉时，这是第一嫌疑，必须留时间戳。""")

rep("""    private var experimentTask: Task<Void, Never>?""",
    """    private let experimentWindowSeconds = 150
    private var experimentTask: Task<Void, Never>?""")

rep("BackgroundAudioKeepAlive.shared.stop { [weak self] line in self?.note(line) }",
    "BackgroundAudioKeepAlive.shared.stop()")

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
