import io
p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

old = """        case SessionMessage.startLocation.rawValue:
            applySession(event: .hostRequestedLocation)
"""
new = """        case SessionMessage.startLocation.rawValue:
            // 宿主发来开始定位后，如果第一拍不立刻给坐标，它会很快发 0xFFFC 撤销订阅
            // （实测 0xFFFA 与 0xFFFC 相隔 2 毫秒）。所以进来先同步补一拍，再补两拍。
            note("0xFFFA 参数 \\(IAP2Payload.parse(message.body).map { $0.identifier })")
            applySession(event: .hostRequestedLocation)
            if session.phase == .streaming { emitLocationTick() }
            let burst = generation
            Task { @MainActor [weak self] in
                for delay in [200, 400] {
                    try? await Task.sleep(nanoseconds: UInt64(delay) * 1_000_000)
                    guard let self, self.generation == burst, self.session.phase == .streaming else { return }
                    self.emitLocationTick()
                }
            }
"""
assert old in s
s = s.replace(old, new, 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("patched")
