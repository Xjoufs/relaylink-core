import io

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) UIKit：UIApplication 不在 SwiftUI 的 re-export 里，必须显式 import
old = "import CoreLocation\nimport SwiftUI"
new = "import CoreLocation\nimport SwiftUI\nimport UIKit"
assert s.count(old) == 1
s = s.replace(old, new)

# 2) 上一版补丁把"补发定位请求"插错了方法（落在 start() 里），先撤掉
bad = """            phase = session.phase.rawValue
        if pendingLocationRequest, session.phase == .ready {
            pendingLocationRequest = false
            note("补发开始定位请求")
            applySession(event: .hostRequestedLocation)
        }
            startTicker()"""
good = """            phase = session.phase.rawValue
            startTicker()
            setScreenAwake(true)"""
assert s.count(bad) == 1
s = s.replace(bad, good)

# 3) 补发放进 applySession（真正处理完一次事件之后）
old = """        phase = session.phase.rawValue
    }

    private func send(_ identifier: UInt16, body: [UInt8]) {"""
new = """        phase = session.phase.rawValue
        if pendingLocationRequest, session.phase == .ready {
            pendingLocationRequest = false
            note("补发开始定位请求")
            applySession(event: .hostRequestedLocation)
        }
    }

    private func send(_ identifier: UInt16, body: [UInt8]) {"""
assert s.count(old) == 1
s = s.replace(old, new)

# 4) 屏幕常亮收敛成单一入口，任何退出路径都能复位
old = """    private var ticker: Task<Void, Never>?"""
new = """    private var ticker: Task<Void, Never>?
    private var screenAwake = false

    /// 前台常亮的唯一入口：UIKit 在进后台时会自行把 isIdleTimerDisabled 复位，
    /// 所以回到前台必须重新置一次（MapScreen 里监听 scenePhase 调用 rearmScreenAwake）。
    func setScreenAwake(_ on: Bool) {
        guard screenAwake != on else { return }
        screenAwake = on
        UIApplication.shared.isIdleTimerDisabled = on
    }

    /// 回到前台时补一次：只在会话仍在跑的时候。
    func rearmScreenAwake() {
        guard running else { return }
        setScreenAwake(true)
    }"""
assert s.count(old) == 1
s = s.replace(old, new)

# start() 里原来直接写 UIApplication 的那两行换成统一入口（上面已替换成功分支）
old = """        startTicker()
        // 会话建立后手机一自动锁屏，进程被挂起，iAP2 链路与定位流一起断。
        // 这是工具类 App 的常规做法：前台时保持屏幕常亮。
        UIApplication.shared.isIdleTimerDisabled = true"""
new = """        startTicker()
        // 会话建立后手机一自动锁屏，进程被挂起，iAP2 链路与定位流一起断。
        setScreenAwake(true)"""
if s.count(old) == 1:
    s = s.replace(old, new)

# stop() 里同样走统一入口
old = """        ticker?.cancel()
        ticker = nil
        UIApplication.shared.isIdleTimerDisabled = false"""
new = """        ticker?.cancel()
        ticker = nil
        setScreenAwake(false)"""
assert s.count(old) == 1
s = s.replace(old, new)

# 早退与失败路径也要复位
old = """            guard generationToken.value == myGeneration else {
                note("挂载过程中被停止，已丢弃这次结果")
                handle.detach()
                return
            }"""
new = """            guard generationToken.value == myGeneration else {
                note("挂载过程中被停止，已丢弃这次结果")
                handle.detach()
                setScreenAwake(false)
                return
            }"""
assert s.count(old) == 1
s = s.replace(old, new)

old = """            note("挂载失败：\\(error)")
            note(VirtualAccessory.methodCensus())
            running = false"""
new = """            note("挂载失败：\\(error)")
            note(VirtualAccessory.methodCensus())
            running = false
            setScreenAwake(false)"""
assert s.count(old) == 1
s = s.replace(old, new)

# 5) note()：每行被写了两遍（append 一次 + [text] 又拼一次），且窗口长度前后不一致
old = """        lines.append(text)
        if lines.count > 200 { lines.removeFirst(lines.count - 200) }"""
new = """        lines.append(text)
        if lines.count > 400 { lines.removeFirst(lines.count - 400) }"""
assert s.count(old) == 1
s = s.replace(old, new)

old = """            let body = ([text] + lines.suffix(400)).joined(separator: "\\n")"""
new = """            let body = lines.joined(separator: "\\n")"""
assert s.count(old) == 1
s = s.replace(old, new)

# 6) 代际守卫：由投递处把当时的代际带进来
old = """        if let guardGeneration, guardGeneration != generation { return }"""
new = """        if let guardGeneration, guardGeneration != generation { return }
        guardGeneration = nil"""
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
