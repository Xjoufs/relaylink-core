import io
p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 漂移状态字段
anchor = """    private var session = Session()
    private var director = Director(mode: .passive)"""
assert anchor in s
s = s.replace(anchor, """    /// 漂移起点：宿主要在"配件当前位置"基础上判断位移，直接跳到几百公里外会被撤销订阅，
    /// 所以先从这里的起点出发，每拍推进 driftStepMeters。
    @Published var origin = Position(latitude: 0, longitude: 0, altitude: 0)
    private var drifting = false
    private var driftStepMeters: Double = 8_000

    private var session = Session()
    private var director = Director(mode: .passive)""", 1)

# 2) 开始定位时决定是否漂移
old_begin = """        case .beginPositionFeed:
            director.mode = .injecting(target)
            note("开始合成定位流")
            return nil"""
assert old_begin in s
s = s.replace(old_begin, """        case .beginPositionFeed:
            let start = origin.latitude == 0 && origin.longitude == 0 ? target : origin
            let total = Self.meters(from: start, to: target)
            if total > driftStepMeters {
                drifting = true
                director.mode = .injecting(start)
                note("开始合成定位流（起点 \\(String(format: "%.5f,%.5f", start.latitude, start.longitude))，距目标 \\(Int(total)) 米，每拍推进 \\(Int(driftStepMeters)) 米）")
            } else {
                drifting = false
                director.mode = .injecting(target)
                note("开始合成定位流")
            }
            return nil""", 1)

# 3) 推流时推进漂移
old_tick = """    private func emitLocationTick() {
        guard session.phase == .streaming else { return }
        let sentences = director.payload(at: Date(), jitter: &jitter)"""
assert old_tick in s
s = s.replace(old_tick, """    private func emitLocationTick() {
        guard session.phase == .streaming else { return }
        if drifting {
            let remaining = Self.meters(from: currentDrift, to: target)
            if remaining <= driftStepMeters {
                drifting = false
                currentDrift = target
            } else {
                currentDrift = Self.step(from: currentDrift, to: target, meters: driftStepMeters)
            }
            director.mode = .injecting(currentDrift)
        }
        let sentences = director.payload(at: Date(), jitter: &jitter)""", 1)

# 4) 漂移当前位置 + 几何工具
anchor2 = """    /// Effect → 需要单独发出去的会话消息体（不含消息号前缀）。"""
assert anchor2 in s
s = s.replace(anchor2, """    private var currentDrift = Position(latitude: 0, longitude: 0, altitude: 0)

    /// 两点间距离（米），用等距圆柱近似足够判断 15 km 这种量级。
    static func meters(from a: Position, to b: Position) -> Double {
        let dy = (b.latitude - a.latitude) * 111_320.0
        let dx = (b.longitude - a.longitude) * 111_320.0 * cos(a.latitude * .pi / 180)
        return (dx * dx + dy * dy).squareRoot()
    }

    /// 沿大圆方向推进一步，返回新的位置。
    static func step(from a: Position, to b: Position, meters: Double) -> Position {
        let total = meters(from: a, to: b)
        guard total > 1 else { return b }
        let ratio = meters / total
        return Position(latitude: a.latitude + (b.latitude - a.latitude) * ratio,
                        longitude: a.longitude + (b.longitude - a.longitude) * ratio,
                        altitude: a.altitude + (b.altitude - a.altitude) * ratio)
    }

    /// Effect → 需要单独发出去的会话消息体（不含消息号前缀）。""", 1)

# 5) beginPositionFeed 里把 currentDrift 设为起点
s = s.replace("""            if total > driftStepMeters {
                drifting = true
                director.mode = .injecting(start)""", """            if total > driftStepMeters {
                drifting = true
                currentDrift = start
                director.mode = .injecting(start)""", 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("patched")
